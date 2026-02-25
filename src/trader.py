import logging
import datetime
from config import (
    STAT_ARBITRAGE_THRESHOLD,
    VOLATILITY_THRESHOLD,
    MAX_POSITION_SIZE_PERCENTAGE,
    STOP_LOSS_PERCENTAGE
)
from news_sentiment import NewsSentiment

# ── Exit configuration ──────────────────────────────────────────
TAKE_PROFIT_PERCENTAGE   = 0.15
MAX_HOLD_HOURS           = 72
MAX_DAYS_TO_EXPIRY       = 90

# ── Safety limits ───────────────────────────────────────────────
MAX_POSITIONS_AT_ONCE    = 3
MAX_TRADES_PER_CYCLE     = 1

# ── News sentiment ──────────────────────────────────────────────
NEWS_SENTIMENT_THRESHOLD  = 0.05
NEWS_CONFIDENCE_THRESHOLD = 0.30
NEWS_BOOST_MULTIPLIER     = 1.5
NEWS_VETO_THRESHOLD       = -0.15

# ── Kelly Criterion ─────────────────────────────────────────────
KELLY_SCALING_FACTOR     = 0.25
KELLY_MIN_EDGE           = 0.02
KELLY_MAX_FRACTION       = 0.20

# ── Trailing stop-loss ──────────────────────────────────────────
TRAILING_STOP_ACTIVATION = 0.08
TRAILING_STOP_DISTANCE   = 0.05

# ── Daily circuit breaker ───────────────────────────────────────
MAX_DAILY_LOSS_PCT       = 0.15
MAX_DAILY_TRADES         = 10

# ── No prefix filters — all markets allowed ─────────────────────
BLOCKED_PREFIXES         = []
ALLOWED_PREFIXES         = []

# ── All possible field names Kalshi uses for prices ─────────────
# Kalshi has changed their API field names multiple times.
# We try every known variant so nothing gets filtered by accident.
YES_BID_FIELDS = [
    'yes_bid_dollars',   # new API (post Feb 2026)
    'yes_bid',           # old API (cents, divide by 100)
    'yes_price',         # some endpoints use this
    'lastPrice',         # market summary endpoint
    'best_bid',          # orderbook endpoint
]
NO_BID_FIELDS = [
    'no_bid_dollars',
    'no_bid',
    'no_price',
    'best_ask',
]


class Trader:
    def __init__(self, api, notifier, logger, bankroll):
        self.api                      = api
        self.notifier                 = notifier
        self.logger                   = logger
        self.bankroll                 = bankroll
        self.current_positions        = {}
        self.trade_count              = 0
        self.watchlist                = []
        self.news                     = NewsSentiment()
        self._trade_placed_this_cycle = False
        self._daily_start_bankroll    = bankroll
        self._daily_trades            = 0
        self._daily_reset_date        = datetime.date.today()
        self._daily_halted            = False
        self._field_debug_done        = False  # log field names once

    # ────────────────────────────────────────────────────────────
    # Main loop
    # ────────────────────────────────────────────────────────────

    def run_trading_strategy(self):
        self._reset_daily_counters_if_needed()
        self._trade_placed_this_cycle = False

        if self._daily_halted:
            self.logger.warning("Daily circuit breaker active — halted.")
            self._check_exits()
            return

        if self._is_daily_loss_exceeded():
            self._daily_halted = True
            msg = (
                f"DAILY CIRCUIT BREAKER TRIGGERED\n"
                f"Loss exceeded {MAX_DAILY_LOSS_PCT:.0%}. Halted until tomorrow."
            )
            self.logger.warning(msg)
            self.notifier.send_error_notification(msg)
            self._check_exits()
            return

        if self._daily_trades >= MAX_DAILY_TRADES:
            self.logger.info(
                f"Daily trade limit ({MAX_DAILY_TRADES}) reached. Monitoring only."
            )
            self._check_exits()
            return

        all_markets = self._fetch_all_markets()
        if not all_markets:
            self.logger.info("No market data fetched.")
            return

        self.logger.info(f"Fetched {len(all_markets)} markets. Analyzing...")

        # Debug: log what fields the first market actually has
        # This runs once so we can see exactly what Kalshi is sending
        if not self._field_debug_done and all_markets:
            sample = all_markets[0]
            self.logger.info(
                f"FIELD DEBUG — sample market keys: {list(sample.keys())}"
            )
            self.logger.info(
                f"FIELD DEBUG — sample market values: "
                f"yes_bid={sample.get('yes_bid')} "
                f"no_bid={sample.get('no_bid')} "
                f"yes_bid_dollars={sample.get('yes_bid_dollars')} "
                f"no_bid_dollars={sample.get('no_bid_dollars')} "
                f"yes_price={sample.get('yes_price')} "
                f"no_price={sample.get('no_price')} "
                f"volume={sample.get('volume')} "
                f"open_interest={sample.get('open_interest')}"
            )
            self._field_debug_done = True

        self.watchlist      = []
        skipped_expiry      = 0
        skipped_no_price    = 0
        analyzed            = 0

        for market in all_markets:
            try:
                ticker = market.get('ticker', '')

                # Only filter on expiry — nothing else blocks a market
                if self._is_too_far_out(market):
                    skipped_expiry += 1
                    continue

                # Extract prices using all known field names
                yes_bid, no_bid = self._extract_prices(market)

                if yes_bid is None or no_bid is None:
                    skipped_no_price += 1
                    continue

                analyzed += 1
                entry = self._analyze_market(market, yes_bid, no_bid)
                if entry:
                    self.watchlist.append(entry)

                    if (
                        entry['signal'] and
                        not self._trade_placed_this_cycle and
                        len(self.current_positions) < MAX_POSITIONS_AT_ONCE
                    ):
                        self._place_single_trade(entry)

            except Exception as e:
                self.logger.error(f"Error on {market.get('ticker')}: {e}")

        self.watchlist.sort(
            key=lambda x: (not x['signal'], -x['closest_to_threshold'])
        )

        self.logger.info(
            f"Cycle: {len(all_markets)} fetched | "
            f"{skipped_expiry} too far out | "
            f"{skipped_no_price} no price data | "
            f"{analyzed} analyzed | "
            f"{len(self.watchlist)} watchlisted | "
            f"{sum(1 for w in self.watchlist if w['signal'])} signals | "
            f"trade placed: {self._trade_placed_this_cycle} | "
            f"{len(self.current_positions)}/{MAX_POSITIONS_AT_ONCE} positions | "
            f"daily trades: {self._daily_trades}/{MAX_DAILY_TRADES}"
        )

        self._check_exits()

    # ────────────────────────────────────────────────────────────
    # Price extraction — tries every known Kalshi field name
    # ────────────────────────────────────────────────────────────

    def _extract_prices(self, market):
        """
        Try every known field name variant for yes_bid and no_bid.
        Returns (yes_bid_dollars, no_bid_dollars) or (None, None).

        Kalshi has used at least 4 different field name conventions
        across API versions. This handles all of them.
        """
        yes_bid = None
        no_bid  = None

        # --- YES bid ---
        # Try dollars fields first (new API)
        for field in ['yes_bid_dollars', 'yes_ask_dollars']:
            val = market.get(field)
            if val is not None:
                try:
                    yes_bid = float(val)
                    if 0 < yes_bid < 1:
                        break
                except (TypeError, ValueError):
                    pass

        # Try cents fields (old API — divide by 100)
        if yes_bid is None or yes_bid <= 0:
            for field in ['yes_bid', 'yes_price', 'yes_ask']:
                val = market.get(field)
                if val is not None:
                    try:
                        v = float(val)
                        if v > 1:          # cents value
                            yes_bid = v / 100.0
                        elif 0 < v < 1:    # already dollars
                            yes_bid = v
                        if yes_bid and yes_bid > 0:
                            break
                    except (TypeError, ValueError):
                        pass

        # --- NO bid ---
        for field in ['no_bid_dollars', 'no_ask_dollars']:
            val = market.get(field)
            if val is not None:
                try:
                    no_bid = float(val)
                    if 0 < no_bid < 1:
                        break
                except (TypeError, ValueError):
                    pass

        if no_bid is None or no_bid <= 0:
            for field in ['no_bid', 'no_price', 'no_ask']:
                val = market.get(field)
                if val is not None:
                    try:
                        v = float(val)
                        if v > 1:
                            no_bid = v / 100.0
                        elif 0 < v < 1:
                            no_bid = v
                        if no_bid and no_bid > 0:
                            break
                    except (TypeError, ValueError):
                        pass

        # --- Last resort: derive no_bid from yes_bid ---
        # On Kalshi, yes + no = 1.00 (approximately)
        # If we have yes but not no, infer no
        if yes_bid and yes_bid > 0 and (no_bid is None or no_bid <= 0):
            no_bid = round(1.0 - yes_bid, 4)
            self.logger.debug(
                f"Inferred no_bid={no_bid:.3f} from yes_bid={yes_bid:.3f} "
                f"for {market.get('ticker')}"
            )

        # Validate both are in reasonable range
        if yes_bid is not None and (yes_bid <= 0 or yes_bid >= 1):
            yes_bid = None
        if no_bid is not None and (no_bid <= 0 or no_bid >= 1):
            no_bid = None

        return yes_bid, no_bid

    # ────────────────────────────────────────────────────────────
    # Daily circuit breaker
    # ────────────────────────────────────────────────────────────

    def _reset_daily_counters_if_needed(self):
        today = datetime.date.today()
        if today != self._daily_reset_date:
            self.logger.info(
                f"New day — resetting counters. Yesterday: {self._daily_trades} trades."
            )
            self._daily_reset_date     = today
            self._daily_trades         = 0
            self._daily_halted         = False
            self._daily_start_bankroll = self.bankroll

    def _is_daily_loss_exceeded(self):
        if self._daily_start_bankroll <= 0:
            return False
        loss_pct = (self._daily_start_bankroll - self.bankroll) / self._daily_start_bankroll
        return loss_pct >= MAX_DAILY_LOSS_PCT

    # ────────────────────────────────────────────────────────────
    # Market fetching
    # ────────────────────────────────────────────────────────────

    def _fetch_all_markets(self):
        all_markets = []
        cursor      = None
        page        = 0

        while page < 20:
            try:
                result = self.api.fetch_market_data(
                    limit=200, cursor=cursor, status='open'
                )
                if not result or 'markets' not in result:
                    break
                batch = result.get('markets', [])
                if not batch:
                    break
                all_markets.extend(batch)
                page  += 1
                cursor = result.get('cursor')
                if not cursor:
                    break
            except Exception as e:
                self.logger.error(f"Error fetching page {page}: {e}")
                break

        return all_markets

    def _is_too_far_out(self, market):
        expiry = (
            market.get('expiration_time') or
            market.get('close_time') or
            market.get('expected_expiration_time')
        )
        if not expiry:
            return False
        try:
            if isinstance(expiry, str):
                expiry_dt = datetime.datetime.fromisoformat(
                    expiry.replace('Z', '+00:00')
                )
                now = datetime.datetime.now(datetime.timezone.utc)
            else:
                expiry_dt = datetime.datetime.fromtimestamp(expiry)
                now       = datetime.datetime.now()
            return (expiry_dt - now).days > MAX_DAYS_TO_EXPIRY
        except Exception:
            return False

    def _parse_price(self, market, field_dollars, field_cents):
        """Legacy helper used by _check_exits for live price lookups."""
        for field, divisor in [(field_dollars, 1.0), (field_cents, 100.0)]:
            val = market.get(field)
            if val is not None:
                try:
                    v = float(val) / divisor
                    if 0 < v < 1:
                        return v
                except (TypeError, ValueError):
                    pass
        return None

    # ────────────────────────────────────────────────────────────
    # Market analysis
    # ────────────────────────────────────────────────────────────

    def _analyze_market(self, market, yes_bid, no_bid):
        ticker = market.get('ticker')
        title  = market.get('title', ticker)

        if not ticker:
            return None

        # Clamp to valid range
        yes_bid   = max(0.01, min(0.99, yes_bid))
        no_bid    = max(0.01, min(0.99, no_bid))

        # Derive ask prices from bids
        # On Kalshi: yes_ask = 1 - no_bid, no_ask = 1 - yes_bid
        yes_ask   = max(yes_bid, round(1.0 - no_bid,  4))
        no_ask    = max(no_bid,  round(1.0 - yes_bid, 4))
        spread    = yes_ask - yes_bid
        mid_price = (yes_bid + yes_ask) / 2.0
        total_bid = yes_bid + no_bid
        arb_gap   = max(0.0, round(1.0 - total_bid, 4))

        # Skip if total bids are clearly corrupt
        if total_bid < 0.10:
            return None

        signal               = False
        signal_side          = None
        signal_price_dollars = None
        signal_price_cents   = None
        signal_reason        = None
        signal_strength      = 0.0

        # ── Strategy 1: Statistical arbitrage ──
        # Triggers when yes+no bids leave a gap below 100c
        if arb_gap > STAT_ARBITRAGE_THRESHOLD:
            signal               = True
            signal_side          = 'yes' if yes_bid <= no_bid else 'no'
            signal_price_dollars = yes_ask if signal_side == 'yes' else no_ask
            signal_price_cents   = max(1, min(99, int(signal_price_dollars * 100)))
            signal_strength      = min(arb_gap / 0.10, 1.0)
            signal_reason        = (
                f"Stat arb gap {arb_gap:.3f} > threshold {STAT_ARBITRAGE_THRESHOLD}"
            )

        # ── Strategy 2: Volatility / extreme pricing ──
        # Triggers on wide spreads at extreme probabilities
        elif spread > VOLATILITY_THRESHOLD:
            if mid_price < 0.15:
                signal               = True
                signal_side          = 'yes'
                signal_price_dollars = yes_ask
                signal_price_cents   = max(1, min(99, int(yes_ask * 100)))
                signal_strength      = min(spread / 0.10, 1.0)
                signal_reason        = (
                    f"Wide spread {spread:.3f}, cheap YES at {mid_price:.2f}"
                )
            elif mid_price > 0.85:
                signal               = True
                signal_side          = 'no'
                signal_price_dollars = no_ask
                signal_price_cents   = max(1, min(99, int(no_ask * 100)))
                signal_strength      = min(spread / 0.10, 1.0)
                signal_reason        = (
                    f"Wide spread {spread:.3f}, expensive YES at {mid_price:.2f}"
                )

        # ── Strategy 3: High-probability late-cycle capture ──
        # Buy contracts already at 85%+ — high win rate, small but consistent gains
        elif mid_price >= 0.85 or mid_price <= 0.15:
            cheap_side  = 'yes' if mid_price <= 0.15 else 'no'
            entry_price = yes_ask if cheap_side == 'yes' else no_ask
            entry_cents = max(1, min(99, int(entry_price * 100)))
            # Only enter if price is reasonable (not paying 99c for a 99% contract)
            if entry_cents <= 92:
                signal               = True
                signal_side          = cheap_side
                signal_price_dollars = entry_price
                signal_price_cents   = entry_cents
                signal_strength      = abs(mid_price - 0.5) * 2
                signal_reason        = (
                    f"High-prob capture: {cheap_side.upper()} "
                    f"at {mid_price:.0%} mid"
                )

        # ── News sentiment layer ──
        news_score      = 0.0
        news_confidence = 0.0
        news_summary    = "Not checked"
        news_vetoed     = False

        if signal:
            try:
                news_score, news_confidence, news_summary = \
                    self.news.get_sentiment_for_market(ticker)

                if (news_confidence >= NEWS_CONFIDENCE_THRESHOLD and
                        news_score <= NEWS_VETO_THRESHOLD):
                    self.logger.info(f"News VETO on {ticker}: {news_summary}")
                    signal        = False
                    signal_reason = f"Vetoed by news: {news_summary}"
                    news_vetoed   = True

                elif (news_confidence >= NEWS_CONFIDENCE_THRESHOLD and
                      news_score >= NEWS_SENTIMENT_THRESHOLD):
                    signal_strength = min(signal_strength * NEWS_BOOST_MULTIPLIER, 1.0)
                    signal_reason  += f" | News boost: {news_summary}"

            except Exception as e:
                self.logger.debug(f"News error for {ticker}: {e}")

        if signal:
            self.logger.info(
                f"Signal: {ticker} BUY {signal_side.upper()} "
                f"@ {signal_price_cents}c — {signal_reason}"
            )

        arb_closeness = min(arb_gap / max(STAT_ARBITRAGE_THRESHOLD, 0.001), 1.0)
        vol_closeness = min(spread  / max(VOLATILITY_THRESHOLD,     0.001), 1.0)

        return {
            'ticker':               ticker,
            'title':                title,
            'yes_bid':              round(yes_bid,        3),
            'yes_ask':              round(yes_ask,        3),
            'no_bid':               round(no_bid,         3),
            'no_ask':               round(no_ask,         3),
            'spread':               round(spread,         3),
            'mid_price':            round(mid_price,      3),
            'arb_gap':              round(arb_gap,        3),
            'volume':               market.get('volume', 0),
            'open_interest':        market.get('open_interest', 0),
            'arb_threshold':        STAT_ARBITRAGE_THRESHOLD,
            'vol_threshold':        VOLATILITY_THRESHOLD,
            'arb_closeness_pct':    round(arb_closeness * 100, 1),
            'vol_closeness_pct':    round(vol_closeness * 100, 1),
            'closest_to_threshold': round(max(arb_closeness, vol_closeness), 3),
            'signal':               signal,
            'signal_side':          signal_side,
            'signal_strength':      round(signal_strength, 3),
            'signal_price_dollars': signal_price_dollars,
            'signal_price_cents':   signal_price_cents,
            'signal_reason':        signal_reason,
            'news_score':           round(news_score,      3),
            'news_confidence':      round(news_confidence, 3),
            'news_summary':         news_summary,
            'news_vetoed':          news_vetoed,
        }

    # ────────────────────────────────────────────────────────────
    # Kelly Criterion position sizing
    # ────────────────────────────────────────────────────────────

    def _kelly_position_size(self, signal_strength, price_dollars):
        if price_dollars <= 0 or price_dollars >= 1.0:
            return 0

        base_win_prob = 0.50 + (signal_strength * 0.20)
        win_prob      = max(0.51, min(0.75, base_win_prob))
        loss_prob     = 1.0 - win_prob
        win_amount    = 1.0 - price_dollars
        loss_amount   = price_dollars

        if win_amount <= 0:
            return 0

        b              = win_amount / loss_amount
        kelly_fraction = (win_prob * b - loss_prob) / b

        if kelly_fraction <= KELLY_MIN_EDGE:
            return 0

        scaled_fraction = kelly_fraction * KELLY_SCALING_FACTOR
        capped_fraction = min(scaled_fraction, KELLY_MAX_FRACTION)
        dollar_amount   = self.bankroll * capped_fraction
        quantity        = int(dollar_amount / price_dollars)

        return max(0, quantity)

    # ────────────────────────────────────────────────────────────
    # Trade placement
    # ────────────────────────────────────────────────────────────

    def _place_single_trade(self, entry):
        ticker        = entry['ticker']
        side          = entry['signal_side']
        price_dollars = entry['signal_price_dollars']
        price_cents   = entry['signal_price_cents']
        reason        = entry['signal_reason']
        strength      = entry.get('signal_strength', 0.5)

        if not price_dollars or price_dollars <= 0:
            return
        if not (1 <= price_cents <= 99):
            self.logger.error(f"Invalid price {price_cents}c for {ticker}.")
            return

        position_key = f"{ticker}_{side}"
        if position_key in self.current_positions:
            return

        quantity = self._kelly_position_size(strength, price_dollars)
        if quantity <= 0:
            flat_max = self.bankroll * MAX_POSITION_SIZE_PERCENTAGE
            quantity = int(flat_max / price_dollars)

        if quantity <= 0:
            self.logger.warning(
                f"Bankroll ${self.bankroll:.2f} too small for "
                f"{ticker} at ${price_dollars:.2f}"
            )
            return

        self.logger.info(
            f"Placing BUY {side.upper()} on {ticker}: "
            f"{quantity} contracts @ {price_cents}c "
            f"(${price_dollars * quantity:.2f}) "
            f"[strength={strength:.2f}]"
        )

        try:
            result = self.api.place_order(
                ticker=ticker,
                action='buy',
                side=side,
                count=quantity,
                order_type='limit',
                yes_price=price_cents if side == 'yes' else None,
                no_price=price_cents  if side == 'no'  else None
            )

            if result:
                order        = result.get('order', {})
                order_id     = order.get('order_id')
                order_status = order.get('status', '')

                if order_id and order_status in ('resting', 'filled', 'partially_filled'):
                    self.trade_count           += 1
                    self._daily_trades         += 1
                    self._trade_placed_this_cycle = True

                    self.current_positions[position_key] = {
                        'ticker':              ticker,
                        'side':                side,
                        'quantity':            quantity,
                        'entry_price_cents':   price_cents,
                        'entry_price_dollars': price_dollars,
                        'order_id':            order_id,
                        'entered_at':          datetime.datetime.now(),
                        'peak_price':          price_dollars,
                        'trailing_active':     False,
                    }

                    self.logger.info(
                        f"Order confirmed: {order_id} [{order_status}]"
                    )
                    self.notifier.send_trade_notification(
                        f"Trade Placed\n"
                        f"Market: {ticker}\n"
                        f"BUY {side.upper()}\n"
                        f"Qty: {quantity} contracts @ {price_cents}c\n"
                        f"Total: ${price_dollars * quantity:.2f}\n"
                        f"Kelly strength: {strength:.0%}\n"
                        f"News: {entry.get('news_summary', 'N/A')}\n"
                        f"Reason: {reason}"
                    )
                else:
                    self.logger.warning(
                        f"Order not accepted — status: '{order_status}'"
                    )

        except Exception as e:
            self.logger.error(f"Trade error on {ticker}: {e}")
            self.notifier.send_error_notification(f"Trade error on {ticker}: {e}")

    # ────────────────────────────────────────────────────────────
    # Exit monitoring
    # ────────────────────────────────────────────────────────────

    def _check_exits(self):
        if not self.current_positions:
            return

        to_close = []

        for key, pos in list(self.current_positions.items()):
            ticker     = pos['ticker']
            side       = pos['side']
            entry_p    = pos['entry_price_dollars']
            entered_at = pos['entered_at']
            peak_p     = pos.get('peak_price', entry_p)

            hours_held = (
                datetime.datetime.now() - entered_at
            ).total_seconds() / 3600

            if hours_held >= MAX_HOLD_HOURS:
                self.logger.info(f"Max hold: {ticker} {hours_held:.1f}h. Closing.")
                to_close.append((key, pos, None, 'max_hold'))
                continue

            market_data = self.api.get_market_data(ticker)
            if not market_data or 'market' not in market_data:
                continue

            market    = market_data['market']

            # Use exhaustive price extraction for live price too
            current_p, _ = self._extract_prices(market)
            if current_p is None:
                # fallback to legacy helper
                current_p = self._parse_price(
                    market,
                    'yes_bid_dollars' if side == 'yes' else 'no_bid_dollars',
                    'yes_bid'         if side == 'yes' else 'no_bid'
                )

            if not current_p or current_p < 0.01:
                continue

            if current_p > peak_p:
                pos['peak_price'] = current_p
                peak_p            = current_p

            gain_pct = (current_p - entry_p) / entry_p
            loss_pct = (entry_p - current_p) / entry_p

            self.logger.debug(
                f"{ticker} {side.upper()}: entry={entry_p:.2f} "
                f"now={current_p:.2f} peak={peak_p:.2f} {gain_pct:+.1%}"
            )

            # Activate trailing stop after enough gain
            if gain_pct >= TRAILING_STOP_ACTIVATION:
                pos['trailing_active'] = True

            # Trailing stop check
            if pos.get('trailing_active'):
                trail_floor = peak_p * (1.0 - TRAILING_STOP_DISTANCE)
                if current_p <= trail_floor:
                    self.logger.info(
                        f"Trailing stop: {ticker} {current_p:.2f} < {trail_floor:.2f}"
                    )
                    to_close.append((key, pos, current_p, 'trailing_stop'))
                    continue

            if gain_pct >= TAKE_PROFIT_PERCENTAGE:
                self.logger.info(f"Take-profit: {ticker} +{gain_pct:.1%}")
                to_close.append((key, pos, current_p, 'take_profit'))
                continue

            if loss_pct >= STOP_LOSS_PERCENTAGE:
                self.logger.warning(f"Stop-loss: {ticker} -{loss_pct:.1%}")
                to_close.append((key, pos, current_p, 'stop_loss'))

        for key, pos, current_p, reason in to_close:
            ticker = pos['ticker']
            side   = pos['side']
            qty    = pos['quantity']

            try:
                if current_p is None or current_p < 0.01:
                    result = self.api.place_order(
                        ticker=ticker, action='sell', side=side,
                        count=qty, order_type='market'
                    )
                else:
                    sell_cents = max(1, min(99, int(current_p * 100)))
                    result     = self.api.sell_position(
                        ticker=ticker, side=side,
                        count=qty, price_cents=sell_cents
                    )

                if result:
                    entry_p = pos['entry_price_dollars']
                    exit_p  = current_p if current_p else entry_p
                    pnl     = (exit_p - entry_p) * qty
                    self.bankroll += pnl
                    del self.current_positions[key]

                    labels = {
                        'take_profit':   'Take-Profit Hit',
                        'trailing_stop': 'Trailing Stop Hit',
                        'stop_loss':     'Stop-Loss Hit',
                        'max_hold':      'Max Hold Time Reached'
                    }
                    self.logger.info(
                        f"Closed: {ticker} {side.upper()} P&L ${pnl:+.2f} ({reason})"
                    )
                    self.notifier.send_trade_notification(
                        f"{labels.get(reason, 'Closed')}\n"
                        f"Market: {ticker}\n"
                        f"Side: {side.upper()}\n"
                        f"Qty: {qty} contracts\n"
                        f"Entry: {int(entry_p * 100)}c  Exit: {int(exit_p * 100)}c\n"
                        f"P&L: ${pnl:+.2f}\n"
                        f"Bankroll: ${self.bankroll:.2f}"
                    )
                else:
                    self.logger.error(f"Failed to close {ticker}. Retrying next cycle.")

            except Exception as e:
                self.logger.error(f"Error closing {key}: {e}")

    def get_watchlist(self):
        return self.watchlist