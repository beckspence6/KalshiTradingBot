import json
import argparse
import datetime
from src.kalshi_api import KalshiAPI
from src.trader import Trader
from src.logger import Logger
from src.notifier import Notifier

"""
Simple backtest runner. Accepts a JSON file with an array of market snapshots.
Each snapshot should be a dict similar to the Kalshi API `market` object.
This runner instantiates the Trader in paper mode and simulates one pass
per snapshot.

Usage:
    python3 scripts/backtest.py --file historical_snapshots.json
"""

parser = argparse.ArgumentParser()
parser.add_argument('--file', required=True)
parser.add_argument('--bankroll', type=float, default=1000.0)
args = parser.parse_args()

with open(args.file) as f:
    data = json.load(f)

# Minimal mocks: use KalshiAPI but force PAPER_TRADING through env before running.
api = KalshiAPI()
notifier = Notifier(None, None)
logger = Logger(log_file='backtest.log')
trader = Trader(api, notifier, logger, args.bankroll)

# Backtest engine: simulate market playback across multiple ticks
results = {
    'trades': [],
    'pnl': 0.0
}

for i, snap in enumerate(data):
    print(f"Backtest step {i+1}/{len(data)}")
    try:
        entry = trader._analyze_market(snap)
        if entry and entry.get('signal'):
            print(f"  Signal: {entry['ticker']} {entry['signal_side']} @ {entry['signal_price_cents']}c")
            # Simulate instantaneous fill if market mid_price <= target price
            mid = entry.get('mid_price') or ((entry.get('yes_bid', 0) + entry.get('no_bid', 0)) / 2.0)
            target = entry.get('signal_price_dollars')
            if mid is not None and target is not None and ((entry['signal_side'] == 'yes' and mid <= target) or (entry['signal_side'] == 'no' and mid >= target)):
                # Fill occurs
                qty = int((args.bankroll * 0.01) / target) or 1
                pnl = 0.0
                # naive immediate exit next tick simulation (if next snapshot moves)
                next_mid = None
                if i + 1 < len(data):
                    next_snap = trader._analyze_market(data[i+1])
                    next_mid = next_snap.get('mid_price') if next_snap else None
                if next_mid is not None:
                    if entry['signal_side'] == 'yes':
                        pnl = (next_mid - target) * qty
                    else:
                        pnl = (target - next_mid) * qty
                results['trades'].append({'ticker': entry['ticker'], 'qty': qty, 'entry': target, 'exit': next_mid, 'pnl': pnl})
                results['pnl'] += pnl
                print(f"    Simulated fill qty={qty}, pnl={pnl:.2f}")
            else:
                print("    No simulated fill (price didn't reach target this tick)")
    except Exception as e:
        print(f"  Error on step {i}: {e}")

print('Backtest complete')
print('Summary:')
print(f"  Trades: {len(results['trades'])}")
print(f"  Total PnL: ${results['pnl']:.2f}")
