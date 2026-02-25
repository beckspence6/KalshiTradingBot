import requests
import logging
import time
import base64
import datetime
from pathlib import Path
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.backends import default_backend
from config import KALSHI_KEY_ID, KALSHI_PRIVATE_KEY_PATH, KALSHI_API_URL
from config import PAPER_TRADING

# Optional lightweight persistence for paper trading
try:
    from storage import add_order as storage_add_order, add_fill as storage_add_fill
except Exception:
    storage_add_order = None
    storage_add_fill = None


class KalshiAPI:

    BASE_URL         = "https://api.elections.kalshi.com/trade-api/v2"
    MAX_RETRIES      = 3
    RETRY_DELAY      = 2
    RATE_LIMIT_DELAY = 10

    def __init__(self):
        self.key_id   = KALSHI_KEY_ID
        self.base_url = self.BASE_URL
        self.logger   = logging.getLogger(__name__)

        self._last_request_time = 0
        self._min_request_gap   = 0.35  # ~3 requests/sec max

        key_path = Path(KALSHI_PRIVATE_KEY_PATH)
        if not key_path.is_absolute():
            key_path = Path(__file__).parent / KALSHI_PRIVATE_KEY_PATH

        self.logger.info(f"Loading private key from: {key_path}")

        try:
            with open(key_path, "rb") as f:
                self.private_key = serialization.load_pem_private_key(
                    f.read(),
                    password=None,
                    backend=default_backend()
                )
            self.logger.info("RSA private key loaded successfully.")
        except FileNotFoundError:
            raise FileNotFoundError(
                f"Private key not found at {key_path}."
            )
        except Exception as e:
            raise RuntimeError(f"Failed to load private key: {e}")

        self.session = requests.Session()
        self.session.headers.update({
            "Content-Type": "application/json",
            "Accept":       "application/json"
        })

    def _sign_pss_text(self, text):
        message   = text.encode('utf-8')
        signature = self.private_key.sign(
            message,
            padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()),
                salt_length=padding.PSS.DIGEST_LENGTH
            ),
            hashes.SHA256()
        )
        return base64.b64encode(signature).decode('utf-8')

    def _sign_request(self, method, endpoint):
        current_time  = datetime.datetime.now()
        timestamp_str = str(int(current_time.timestamp() * 1000))
        path_no_query = f"/trade-api/v2{endpoint}".split('?')[0]
        msg_string    = timestamp_str + method.upper() + path_no_query
        sig           = self._sign_pss_text(msg_string)
        return timestamp_str, sig

    def _throttle(self):
        now     = time.time()
        elapsed = now - self._last_request_time
        if elapsed < self._min_request_gap:
            time.sleep(self._min_request_gap - elapsed)
        self._last_request_time = time.time()

    def _handle_request(self, method, endpoint, **kwargs):
        url = f"{self.base_url}{endpoint}"

        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                self._throttle()
                timestamp, signature = self._sign_request(method, endpoint)
                headers = {
                    "KALSHI-ACCESS-KEY":       self.key_id,
                    "KALSHI-ACCESS-TIMESTAMP": timestamp,
                    "KALSHI-ACCESS-SIGNATURE": signature,
                }

                response = self.session.request(
                    method, url, headers=headers,
                    timeout=15, **kwargs
                )

                self.logger.debug(
                    f"{method} {endpoint} -> {response.status_code}"
                )

                if response.status_code in (200, 201):
                    return response.json()

                if response.status_code == 400:
                    try:
                        error_body = response.json()
                        error_msg  = error_body.get(
                            'error',
                            error_body.get('message', str(error_body))
                        )
                    except Exception:
                        error_msg = response.text
                    self.logger.error(
                        f"400 Bad Request on {method} {endpoint}: {error_msg}"
                    )
                    return None

                if response.status_code == 401:
                    self.logger.error(
                        "401 Unauthorized — RSA key invalid or expired."
                    )
                    return None

                if response.status_code == 403:
                    self.logger.error("403 Forbidden.")
                    return None

                if response.status_code == 404:
                    self.logger.error(
                        f"404 Not Found — {endpoint} invalid or expired."
                    )
                    return None

                if response.status_code == 429:
                    retry_after = int(
                        response.headers.get('Retry-After', self.RATE_LIMIT_DELAY)
                    )
                    self.logger.warning(
                        f"429 Rate limited. Waiting {retry_after}s "
                        f"(attempt {attempt}/{self.MAX_RETRIES})..."
                    )
                    time.sleep(retry_after)
                    continue

                if response.status_code >= 500:
                    self.logger.warning(
                        f"{response.status_code} Server error, "
                        f"retrying in {self.RETRY_DELAY * attempt}s..."
                    )
                    time.sleep(self.RETRY_DELAY * attempt)
                    continue

                self.logger.error(
                    f"Unexpected {response.status_code} on "
                    f"{method} {endpoint}: {response.text[:200]}"
                )
                return None

            except requests.exceptions.Timeout:
                self.logger.warning(
                    f"Timeout on {method} {endpoint} "
                    f"(attempt {attempt}/{self.MAX_RETRIES})"
                )
                if attempt < self.MAX_RETRIES:
                    time.sleep(self.RETRY_DELAY * attempt)
                continue

            except requests.exceptions.ConnectionError as e:
                self.logger.warning(
                    f"Connection error: {e} "
                    f"(attempt {attempt}/{self.MAX_RETRIES})"
                )
                if attempt < self.MAX_RETRIES:
                    time.sleep(self.RETRY_DELAY * attempt)
                continue

            except requests.exceptions.RequestException as e:
                self.logger.error(f"Request error: {e}")
                return None

        self.logger.error(
            f"All {self.MAX_RETRIES} attempts failed for {method} {endpoint}"
        )
        return None

    # -------------------------
    # Markets
    # -------------------------

    def fetch_market_data(self, limit=200, cursor=None,
                          event_ticker=None, status="open"):
        endpoint = "/markets"
        params   = {"limit": limit, "status": status}
        if cursor:
            params["cursor"] = cursor
        if event_ticker:
            params["event_ticker"] = event_ticker
        return self._handle_request("GET", endpoint, params=params)

    def get_market_data(self, market_ticker):
        endpoint = f"/markets/{market_ticker}"
        return self._handle_request("GET", endpoint)

    def get_orderbook(self, market_ticker):
        endpoint = f"/markets/{market_ticker}/orderbook"
        return self._handle_request("GET", endpoint)

    def get_trades(self, market_ticker=None, limit=100):
        endpoint = "/markets/trades"
        params   = {"limit": limit}
        if market_ticker:
            params["ticker"] = market_ticker
        return self._handle_request("GET", endpoint, params=params)

    def get_events(self, limit=100, status="open"):
        endpoint = "/events"
        params   = {"limit": limit, "status": status}
        return self._handle_request("GET", endpoint, params=params)

    def get_event(self, event_ticker):
        endpoint = f"/events/{event_ticker}"
        return self._handle_request("GET", endpoint)

    # -------------------------
    # Portfolio
    # -------------------------

    def get_balance(self):
        endpoint = "/portfolio/balance"
        result   = self._handle_request("GET", endpoint)
        if result:
            balance_cents = result.get("balance", 0)
            self.logger.info(f"Account balance: ${balance_cents / 100:.2f}")
        return result

    def get_positions(self):
        endpoint = "/portfolio/positions"
        return self._handle_request("GET", endpoint)

    def get_fills(self, limit=100):
        endpoint = "/portfolio/fills"
        return self._handle_request(
            "GET", endpoint, params={"limit": limit}
        )

    # Helper to fetch fills and normalize their structure for the trader
    def fetch_recent_fills(self, limit=200):
        res = self.get_fills(limit=limit)
        if not res:
            return []
        return res.get('fills', []) if isinstance(res, dict) else []

    def get_orders(self, status=None, limit=100):
        endpoint = "/portfolio/orders"
        params   = {"limit": limit}
        if status:
            params["status"] = status
        return self._handle_request("GET", endpoint, params=params)

    # -------------------------
    # Orders — single leg only
    # -------------------------

    def place_order(self, ticker, action, side, count,
                    order_type="limit", yes_price=None,
                    no_price=None):
        """
        Place a SINGLE LEG order on one market.
        Validates all inputs locally before hitting the API
        to avoid unnecessary 400 errors.
        Never places multi-leg or combo orders.
        """
        # --- Input validation ---
        if not ticker or not isinstance(ticker, str):
            self.logger.error("place_order: ticker is required")
            return None

        if action not in ('buy', 'sell'):
            self.logger.error(f"place_order: invalid action '{action}'")
            return None

        if side not in ('yes', 'no'):
            self.logger.error(f"place_order: invalid side '{side}'")
            return None

        if not isinstance(count, int) or count <= 0:
            self.logger.error(
                f"place_order: count must be a positive integer, got {count}"
            )
            return None

        if order_type == 'limit':
            if side == 'yes':
                if yes_price is None:
                    self.logger.error(
                        "place_order: yes_price required for YES limit order"
                    )
                    return None
                if not isinstance(yes_price, int) or not (1 <= yes_price <= 99):
                    self.logger.error(
                        f"place_order: yes_price must be integer 1-99, "
                        f"got {yes_price}"
                    )
                    return None
            if side == 'no':
                if no_price is None:
                    self.logger.error(
                        "place_order: no_price required for NO limit order"
                    )
                    return None
                if not isinstance(no_price, int) or not (1 <= no_price <= 99):
                    self.logger.error(
                        f"place_order: no_price must be integer 1-99, "
                        f"got {no_price}"
                    )
                    return None

        # --- Build single-leg order payload ---
        # IMPORTANT: Only include one ticker — never pass a list.
        # Passing multiple tickers creates a combo order on Kalshi.
        order_data = {
            "ticker": ticker,   # Single string — never a list
            "action": action,
            "side":   side,
            "count":  count,
            "type":   order_type,
        }

        # Only include the price for the relevant side
        if order_type == 'limit':
            if side == 'yes' and yes_price is not None:
                order_data["yes_price"] = int(yes_price)
            if side == 'no' and no_price is not None:
                order_data["no_price"] = int(no_price)

        self.logger.info(
            f"Placing single-leg order: {action.upper()} {side.upper()} "
            f"{count}x {ticker} @ "
            f"{yes_price if side == 'yes' else no_price}c"
        )

        # Paper trading mode — simulate and persist locally
        if PAPER_TRADING:
            try:
                order_id = f"PAPER-{int(time.time()*1000)}"
                simulated = {
                    'order': {
                        'order_id': order_id,
                        'status': 'filled',
                        'ticker': ticker,
                        'side': side,
                        'count': count,
                        'price': yes_price if side == 'yes' else no_price
                    }
                }
                # Record in storage if available
                if storage_add_order:
                    storage_add_order(order_id, ticker, side, count,
                                      (yes_price if side == 'yes' else no_price)/100.0,
                                      'buy', 'filled')
                if storage_add_fill:
                    storage_add_fill(order_id, ticker, side, count,
                                     (yes_price if side == 'yes' else no_price)/100.0,
                                     'buy')
                self.logger.info(f"Paper trading: simulated order {order_id} filled")
                return simulated
            except Exception as e:
                self.logger.error(f"Paper trading simulation failed: {e}")
                return None

        endpoint = "/portfolio/orders"
        return self._handle_request("POST", endpoint, json=order_data)

    def sell_position(self, ticker, side, count, price_cents):
        """
        Explicitly sell/close an existing position.
        Wrapper around place_order for clarity.
        Price must be 1-99 cents.
        """
        if not (1 <= price_cents <= 99):
            self.logger.error(
                f"sell_position: price_cents {price_cents} out of range 1-99. "
                f"Cannot sell at 0 or 100."
            )
            return None

        return self.place_order(
            ticker=ticker,
            action='sell',
            side=side,
            count=count,
            order_type='limit',
            yes_price=price_cents if side == 'yes' else None,
            no_price=price_cents  if side == 'no'  else None
        )

    def cancel_order(self, order_id):
        """Cancel an open resting order."""
        endpoint = f"/portfolio/orders/{order_id}"
        return self._handle_request("DELETE", endpoint)