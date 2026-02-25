import sys
import json
import datetime
from kalshi_api import KalshiAPI
from storage import list_open_positions, get_daily_pnl


def main():
    if len(sys.argv) < 2:
        print(json.dumps({"error": "No command provided"}))
        sys.exit(1)

    command = sys.argv[1]

    try:
        api = KalshiAPI()
    except Exception as e:
        print(json.dumps({"error": f"Failed to initialize Kalshi API: {str(e)}"}))
        sys.exit(1)

    if command == "get_balance":
        try:
            result = api.get_balance()
            if result:
                balance_cents = result.get("balance", 0)
                print(json.dumps({
                    "available":   balance_cents / 100,
                    "totalEquity": balance_cents / 100,
                    "timestamp":   datetime.datetime.now().isoformat()
                }))
            else:
                print(json.dumps({"error": "Failed to fetch balance from Kalshi"}))
        except Exception as e:
            print(json.dumps({"error": str(e)}))

    elif command == "get_positions":
        try:
            result = api.get_positions()
            if result:
                positions = result.get("market_positions", [])
                # Normalize fields so telegram_bot.js gets consistent data
                normalized = []
                for pos in positions:
                    normalized.append({
                        "ticker":                pos.get("ticker", "Unknown"),
                        "position":              pos.get("position", 0),
                        "market_exposure_cents": pos.get("market_exposure_cents", 0),
                        "realized_pnl":          pos.get("realized_pnl", 0),
                        "unrealized_pnl":        pos.get("unrealized_pnl", 0),
                        "total_traded_cents":    pos.get("total_traded_cents", 0),
                    })
                print(json.dumps(normalized))
            else:
                print(json.dumps([]))
        except Exception as e:
            print(json.dumps({"error": str(e)}))

    elif command == "get_performance":
        try:
            fills = api.get_fills(limit=100)
            fill_list = fills.get("fills", []) if fills else []
            total_trades = len(fill_list)

            # Calculate real performance metrics from fill history
            pnls = []
            total_pnl_cents = 0

            for fill in fill_list:
                # Each fill has: action, side, count, yes_price, no_price
                action = fill.get("action", "")
                count  = fill.get("count", 0)
                side   = fill.get("side", "yes")

                if side == "yes":
                    price = fill.get("yes_price", 0)
                else:
                    price = fill.get("no_price", 0)

                # Buys are costs, sells are revenue
                value = count * price
                if action == "buy":
                    pnl = -value  # spent money
                else:
                    pnl = value   # received money

                pnls.append(pnl)
                total_pnl_cents += pnl

            # Stats
            wins        = [p for p in pnls if p > 0]
            losses      = [p for p in pnls if p < 0]
            win_rate    = (len(wins) / total_trades * 100) if total_trades > 0 else 0
            avg_trade   = (total_pnl_cents / total_trades / 100) if total_trades > 0 else 0
            best_trade  = max(pnls) / 100 if pnls else 0
            worst_trade = min(pnls) / 100 if pnls else 0

            print(json.dumps({
                "totalTrades":   total_trades,
                "totalPnL":      round(total_pnl_cents / 100, 2),
                "winRate":       round(win_rate, 1),
                "avgTrade":      round(avg_trade, 2),
                "bestTrade":     round(best_trade, 2),
                "worstTrade":    round(worst_trade, 2),
                "totalWins":     len(wins),
                "totalLosses":   len(losses),
                "timestamp":     datetime.datetime.now().isoformat()
            }))

        except Exception as e:
            print(json.dumps({"error": str(e)}))

    elif command == "get_metrics":
        try:
            positions = list_open_positions()
            todays_pnl = get_daily_pnl()
            print(json.dumps({
                'open_positions': positions,
                'daily_pnl': todays_pnl,
                'timestamp': datetime.datetime.now().isoformat()
            }))
        except Exception as e:
            print(json.dumps({"error": str(e)}))

    else:
        print(json.dumps({"error": f"Unknown command: {command}"}))
        sys.exit(1)


if __name__ == "__main__":
    main()