"""
main.py — Kalshi Trading Bot entry point.
Supports PAPER MODE and LIVE MODE, switchable at runtime via paper_mode.json.
"""

import time
import logging
import datetime
import json
import os
from config import (
    KALSHI_KEY_ID, KALSHI_PRIVATE_KEY_PATH,
    TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID,
    BANKROLL, TRADE_INTERVAL_SECONDS
)
from kalshi_api import KalshiAPI
from trader import Trader
from paper_trader import PaperTrader
from notifier import Notifier
from logger import Logger
from btc_cycle import BTCCycleTrader

SRC_DIR          = os.path.dirname(__file__)
WATCHLIST_FILE   = os.path.join(SRC_DIR, 'watchlist.json')
BTC_STATUS_FILE  = os.path.join(SRC_DIR, 'btc_status.json')
PAPER_MODE_FILE  = os.path.join(SRC_DIR, 'paper_mode.json')
PAPER_STATE_FILE = os.path.join(SRC_DIR, 'paper_state.json')


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
    return Logger()


def is_paper_mode():
    """Read paper mode flag from file — allows hot-switching without restart."""
    try:
        if os.path.exists(PAPER_MODE_FILE):
            with open(PAPER_MODE_FILE) as f:
                return json.load(f).get('paper_mode', False)
    except Exception:
        pass
    return False


def set_paper_mode(enabled: bool):
    with open(PAPER_MODE_FILE, 'w') as f:
        json.dump({'paper_mode': enabled, 'set_at': datetime.datetime.now().isoformat()}, f)


def main():
    logger   = setup_logging()
    notifier = None

    try:
        api      = KalshiAPI()
        notifier = Notifier(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)

        logger.info("Fetching live account balance from Kalshi...")
        balance_data = api.get_balance()
        if balance_data:
            live_bankroll = balance_data.get("balance", 0) / 100
            logger.info(f"Live balance: ${live_bankroll:.2f}")
        else:
            live_bankroll = BANKROLL
            logger.warning(f"Using .env fallback bankroll: ${live_bankroll:.2f}")

        # ── Initialize both traders upfront ───────────────────
        real_trader  = Trader(api, notifier, logger, live_bankroll)
        paper_trader = PaperTrader(api, notifier)

        # ── BTC cycle trader (always runs regardless of mode) ──
        btc_trader = BTCCycleTrader(api, notifier)
        btc_trader.start()

        current_mode = 'paper' if is_paper_mode() else 'live'
        logger.info(f"Bot started in {current_mode.upper()} MODE")

        notifier.send_message(
            f"Kalshi Bot Started\n"
            f"Mode: {'PAPER TRADING' if current_mode=='paper' else 'LIVE TRADING'}\n"
            f"Live Bankroll: ${live_bankroll:.2f}\n"
            f"Paper Bankroll: ${paper_trader.bankroll:.2f}\n"
            f"BTC 15-min cycle trader: ACTIVE\n"
            f"Use /paper and /live in Telegram to switch modes."
        )

        # ── Main loop ─────────────────────────────────────────
        while True:
            now        = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            paper_mode = is_paper_mode()
            active     = paper_trader if paper_mode else real_trader
            mode_tag   = "[PAPER]" if paper_mode else "[LIVE]"

            logger.info(f"{mode_tag} Running strategy at {now}")

            try:
                active.run_trading_strategy()

                # Write watchlist
                with open(WATCHLIST_FILE, 'w') as f:
                    json.dump({
                        'updated_at': now,
                        'mode':       'paper' if paper_mode else 'live',
                        'markets':    active.get_watchlist(),
                    }, f)

                # Write BTC status
                btc_status = btc_trader.get_status()
                with open(BTC_STATUS_FILE, 'w') as f:
                    json.dump({
                        'updated_at':   now,
                        'running':      btc_status['running'],
                        'total_trades': btc_status['total_trades'],
                        'total_spent':  btc_status['total_spent'],
                        'position':     btc_status['position'],
                    }, f)

                # Write paper performance snapshot every cycle
                if paper_mode:
                    perf = paper_trader.get_performance()
                    with open(os.path.join(SRC_DIR, 'paper_perf.json'), 'w') as f:
                        json.dump({'updated_at': now, **perf}, f)

            except Exception as e:
                logger.error(f"Strategy error: {e}")
                if notifier:
                    notifier.send_error_notification(f"{mode_tag} Strategy error:\n{e}")

            logger.info(f"Sleeping {TRADE_INTERVAL_SECONDS}s...")
            time.sleep(TRADE_INTERVAL_SECONDS)

    except KeyboardInterrupt:
        logger.info("Bot stopped manually.")
        if notifier:
            notifier.send_message("Bot stopped manually.")
    except Exception as e:
        logger.error(f"Fatal: {e}")
        if notifier:
            notifier.send_error_notification(f"Fatal error:\n{e}")
        raise


if __name__ == "__main__":
    main()