import time
import logging
import datetime
import threading

logger = logging.getLogger(__name__)

# ── Configuration ────────────────────────────────────────────────
BTC_TICKER_KEYWORDS  = ['KXBTC', 'BTC-', 'BTCD', 'BITCOIN']
CYCLE_MINUTES        = 15
ENTRY_WINDOW_SECONDS = 90       # Only trade in last 1.5 minutes
SIGNAL_THRESHOLD     = 0.85     # 85c or higher triggers entry
CONTRACTS_TO_BUY     = 1        # Always exactly 1 contract
MAX_COST_CENTS       = 95       # Never pay more than 95c for a contract
CHECK_INTERVAL       = 10       # Check every 10 seconds


class BTCCycleTrader:
    """
    Completely independent BTC 15-minute cycle trader.
    Runs in its own thread alongside the main trading strategy.
    Does NOT count toward MAX_POSITIONS_AT_ONCE or MAX_DAILY_TRADES.

    Logic:
    - Every 15-minute cycle, watch the BTC market
    - In the final 90 seconds of the cycle ONLY:
        - If YES price >= 85c → buy 1 YES contract
        - If NO price >= 85c  → buy 1 NO contract
    - Never trades outside the entry window
    - Never trades the same cycle twice
    """

    def __init__(self, api, notifier):
        self.api              = api
        self.notifier         = notifier
        self.logger           = logging.getLogger(__name__)
        self._running         = False
        self._thread          = None
        self._traded_cycles   = set()   # track which cycles we already traded
        self._total_trades    = 0
        self._total_spent     = 0.0
        self.current_position = None    # active BTC position if any

    def start(self):
        """Start the BTC cycle trader in its own background thread."""
        if self._running:
            self.logger.info("BTC cycle trader already running.")
            return
        self._running = True
        self._thread  = threading.Thread(
            target=self._run_loop,
            name="BTCCycleTrader",
            daemon=True   # dies automatically when main process exits
        )
        self._thread.start()
        self.logger.info(
            "BTC cycle trader started in background thread. "
            f"Entry window: last {ENTRY_WINDOW_SECONDS}s of each {CYCLE_MINUTES}min cycle. "
            f"Threshold: {int(SIGNAL_THRESHOLD * 100)}c"
        )

    def stop(self):
        """Stop the BTC cycle trader."""
        self._running = False
        self.logger.info("BTC cycle trader stopping...")

    def get_status(self):
        """Return status dict for Telegram display."""
        return {
            'running':       self._running,
            'total_trades':  self._total_trades,
            'total_spent':   round(self._total_spent, 2),
            'position':      self.current_position,
        }

    # ────────────────────────────────────────────────────────────
    # Main loop (runs in background thread)
    # ────────────────────────────────────────────────────────────

    def _run_loop(self):
        """
        Main background loop. Checks every CHECK_INTERVAL seconds.
        Only acts in the final ENTRY_WINDOW_SECONDS of each cycle.
        """
        self.logger.info("BTC cycle trader loop started.")

        while self._running:
            try:
                self._check_and_trade()
            except Exception as e:
                self.logger.error(f"BTC cycle trader error: {e}")

            time.sleep(CHECK_INTERVAL)

        self.logger.info("BTC cycle trader loop stopped.")

    def _check_and_trade(self):
        """
        Core logic. Called every CHECK_INTERVAL seconds.
        1. Find the active BTC 15-min market
        2. Calculate time remaining in current cycle
        3. If in entry window and haven't traded this cycle → check prices
        4. If either side >= 85c → buy 1 contract immediately
        """
        # Find the BTC 15-minute market
        btc_market = self._find_btc_market()
        if not btc_market:
            self.logger.debug("No BTC 15-min market found this check.")
            return

        ticker = btc_market.get('ticker', '')

        # Calculate time remaining in this cycle
        seconds_remaining = self._get_seconds_remaining(btc_market)
        if seconds_remaining is None:
            self.logger.debug(f"Could not determine time remaining for {ticker}")
            return

        cycle_id = self._get_cycle_id(btc_market)

        self.logger.debug(
            f"BTC cycle check: {ticker} | "
            f"{seconds_remaining:.0f}s remaining | "
            f"cycle_id={cycle_id} | "
            f"in_window={seconds_remaining <= ENTRY_WINDOW_SECONDS}"
        )

        # Only act in the final ENTRY_WINDOW_SECONDS
        if seconds_remaining > ENTRY_WINDOW_SECONDS:
            return

        # Don't trade the same cycle twice
        if cycle_id in self._traded_cycles:
            return

        # Don't trade if basically expired (< 5 seconds left)
        if seconds_remaining < 5:
            return

        # Fetch current prices
        yes_price, no_price = self._get_prices(btc_market)
        if yes_price is None or no_price is None:
            self.logger.debug(f"Could not get prices for {ticker}")
            return

        self.logger.info(
            f"BTC ENTRY WINDOW: {ticker} | "
            f"{seconds_remaining:.0f}s left | "
            f"YES={int(yes_price * 100)}c NO={int(no_price * 100)}c"
        )

        # Check signal
        if yes_price >= SIGNAL_THRESHOLD:
            self._place_btc_trade(
                ticker=ticker,
                side='yes',
                price_dollars=yes_price,
                seconds_remaining=seconds_remaining,
                cycle_id=cycle_id
            )
        elif no_price >= SIGNAL_THRESHOLD:
            self._place_btc_trade(
                ticker=ticker,
                side='no',
                price_dollars=no_price,
                seconds_remaining=seconds_remaining,
                cycle_id=cycle_id
            )
        else:
            self.logger.debug(
                f"BTC in window but no signal: "
                f"YES={int(yes_price * 100)}c "
                f"NO={int(no_price * 100)}c "
                f"(need {int(SIGNAL_THRESHOLD * 100)}c)"
            )

    # ────────────────────────────────────────────────────────────
    # Market discovery
    # ────────────────────────────────────────────────────────────

    def _find_btc_market(self):
        """
        Find the currently active BTC 15-minute market on Kalshi.
        Looks for markets with BTC-related tickers that expire
        within the next CYCLE_MINUTES minutes.
        """
        try:
            result = self.api.fetch_market_data(limit=200, status='open')
            if not result or 'markets' not in result:
                return None

            markets = result.get('markets', [])
            now     = datetime.datetime.now(datetime.timezone.utc)

            candidates = []
            for market in markets:
                ticker = market.get('ticker', '').upper()

                # Must be a BTC market
                is_btc = any(kw in ticker for kw in BTC_TICKER_KEYWORDS)
                if not is_btc:
                    continue

                # Must expire within the next CYCLE_MINUTES * 2 minutes
                # (catches current cycle and upcoming one)
                expiry = self._parse_expiry(market)
                if expiry is None:
                    continue

                mins_until_expiry = (expiry - now).total_seconds() / 60.0

                # Must be a 15-minute style market — expires within 30 min
                if 0 < mins_until_expiry <= CYCLE_MINUTES * 2:
                    candidates.append((mins_until_expiry, market))

            if not candidates:
                return None

            # Return the soonest-expiring BTC market
            candidates.sort(key=lambda x: x[0])
            return candidates[0][1]

        except Exception as e:
            self.logger.error(f"Error finding BTC market: {e}")
            return None

    def _parse_expiry(self, market):
        """Parse expiry time from market data. Returns UTC datetime or None."""
        expiry = (
            market.get('expiration_time') or
            market.get('close_time') or
            market.get('expected_expiration_time')
        )
        if not expiry:
            return None
        try:
            if isinstance(expiry, str):
                return datetime.datetime.fromisoformat(
                    expiry.replace('Z', '+00:00')
                )
            else:
                return datetime.datetime.fromtimestamp(
                    expiry, tz=datetime.timezone.utc
                )
        except Exception:
            return None

    def _get_seconds_remaining(self, market):
        """Return seconds until this market expires, or None."""
        expiry = self._parse_expiry(market)
        if expiry is None:
            return None
        now = datetime.datetime.now(datetime.timezone.utc)
        return max(0.0, (expiry - now).total_seconds())

    def _get_cycle_id(self, market):
        """
        Unique ID for this specific cycle so we never double-trade.
        Uses the expiry time rounded to nearest minute.
        """
        expiry = self._parse_expiry(market)
        if expiry:
            return expiry.strftime('%Y%m%d%H%M')
        return market.get('ticker', 'unknown')

    # ────────────────────────────────────────────────────────────
    # Price extraction
    # ────────────────────────────────────────────────────────────

    def _get_prices(self, market):
        """
        Extract yes and no prices from market data.
        Tries all known Kalshi field name variants.
        Returns (yes_dollars, no_dollars) or (None, None).
        """
        yes_price = None
        no_price  = None

        # Try dollars fields (new API)
        for field in ['yes_bid_dollars', 'yes_price_dollars']:
            val = market.get(field)
            if val is not None:
                try:
                    v = float(val)
                    if 0 < v < 1:
                        yes_price = v
                        break
                except (TypeError, ValueError):
                    pass

        # Try cents fields (old API)
        if not yes_price:
            for field in ['yes_bid', 'yes_price', 'yes_ask']:
                val = market.get(field)
                if val is not None:
                    try:
                        v = float(val)
                        yes_price = v / 100.0 if v > 1 else v
                        if 0 < yes_price < 1:
                            break
                    except (TypeError, ValueError):
                        pass

        # Try no price
        for field in ['no_bid_dollars', 'no_price_dollars']:
            val = market.get(field)
            if val is not None:
                try:
                    v = float(val)
                    if 0 < v < 1:
                        no_price = v
                        break
                except (TypeError, ValueError):
                    pass

        if not no_price:
            for field in ['no_bid', 'no_price', 'no_ask']:
                val = market.get(field)
                if val is not None:
                    try:
                        v = float(val)
                        no_price = v / 100.0 if v > 1 else v
                        if 0 < no_price < 1:
                            break
                    except (TypeError, ValueError):
                        pass

        # Infer no from yes if needed
        if yes_price and not no_price:
            no_price = round(1.0 - yes_price, 4)

        return yes_price, no_price

    # ────────────────────────────────────────────────────────────
    # Trade execution
    # ────────────────────────────────────────────────────────────

    def _place_btc_trade(self, ticker, side, price_dollars,
                          seconds_remaining, cycle_id):
        """
        Place exactly 1 contract on the BTC market.
        Records the cycle so we never trade it again.
        """
        price_cents = max(1, min(MAX_COST_CENTS, int(price_dollars * 100)))

        self.logger.info(
            f"BTC SIGNAL: {ticker} BUY {side.upper()} "
            f"@ {price_cents}c | {seconds_remaining:.0f}s remaining"
        )

        try:
            result = self.api.place_order(
                ticker=ticker,
                action='buy',
                side=side,
                count=CONTRACTS_TO_BUY,
                order_type='limit',
                yes_price=price_cents if side == 'yes' else None,
                no_price=price_cents  if side == 'no'  else None
            )

            if result:
                order        = result.get('order', {})
                order_id     = order.get('order_id')
                order_status = order.get('status', '')

                if order_id and order_status in (
                    'resting', 'filled', 'partially_filled'
                ):
                    # Mark this cycle as traded
                    self._traded_cycles.add(cycle_id)
                    # Keep set small — only need last 10 cycles
                    if len(self._traded_cycles) > 10:
                        self._traded_cycles.pop()

                    self._total_trades += 1
                    self._total_spent  += price_dollars * CONTRACTS_TO_BUY

                    self.current_position = {
                        'ticker':    ticker,
                        'side':      side,
                        'quantity':  CONTRACTS_TO_BUY,
                        'price':     price_cents,
                        'order_id':  order_id,
                        'cycle_id':  cycle_id,
                        'placed_at': datetime.datetime.now().isoformat()
                    }

                    self.logger.info(
                        f"BTC trade confirmed: {order_id} [{order_status}] "
                        f"| Total BTC trades: {self._total_trades}"
                    )
                    self.notifier.send_trade_notification(
                        f"BTC Cycle Trade\n"
                        f"Market: {ticker}\n"
                        f"BUY {side.upper()} @ {price_cents}c\n"
                        f"Time left in cycle: {seconds_remaining:.0f}s\n"
                        f"Cost: ${price_dollars:.2f}\n"
                        f"Order: {order_id}"
                    )
                else:
                    self.logger.warning(
                        f"BTC order not accepted — status: '{order_status}'"
                    )
            else:
                self.logger.warning(
                    f"BTC order returned no result for {ticker}"
                )

        except Exception as e:
            self.logger.error(f"BTC trade error: {e}")
            self.notifier.send_error_notification(f"BTC cycle trade error: {e}")