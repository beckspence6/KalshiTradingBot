import os
from dotenv import load_dotenv
from pathlib import Path

# Single source of truth — load from telegram_ui/.env
load_dotenv(Path(__file__).parent.parent / 'telegram_ui' / '.env')

# Kalshi API
KALSHI_KEY_ID = os.getenv('KALSHI_KEY_ID')
KALSHI_PRIVATE_KEY_PATH = os.getenv('KALSHI_PRIVATE_KEY_PATH')
KALSHI_API_URL = os.getenv('KALSHI_API_URL', 'https://api.elections.kalshi.com/trade-api/v2')

# Telegram
TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID')

# Trading
BANKROLL = float(os.getenv('BANKROLL', 11.63))
TRADE_INTERVAL_SECONDS = int(os.getenv('TRADE_INTERVAL_SECONDS', 300))
MAX_POSITION_SIZE_PERCENTAGE = float(os.getenv('MAX_POSITION_SIZE_PERCENTAGE', 0.10))
STOP_LOSS_PERCENTAGE = float(os.getenv('STOP_LOSS_PERCENTAGE', 0.05))
NEWS_SENTIMENT_THRESHOLD = float(os.getenv('NEWS_SENTIMENT_THRESHOLD', 0.7))
STAT_ARBITRAGE_THRESHOLD = float(os.getenv('STAT_ARBITRAGE_THRESHOLD', 0.08))
VOLATILITY_THRESHOLD = float(os.getenv('VOLATILITY_THRESHOLD', 0.1))
PAPER_TRADING = os.getenv('PAPER_TRADING', 'false').lower() in ('1', 'true', 'yes')
DAILY_PNL_CAP = float(os.getenv('DAILY_PNL_CAP', 0.0))  # 0.0 disables cap
EMERGENCY_STOP_PATH = os.getenv('EMERGENCY_STOP_PATH', '')
MAX_TRADES_PER_CYCLE = int(os.getenv('MAX_TRADES_PER_CYCLE', 1))
ORDER_STAGE_SIZE = int(os.getenv('ORDER_STAGE_SIZE', 5))

# Static config
RISK_FACTOR = 1.0
VOLATILITY_PENALTY = True
MIN_DATA_POINTS = 10
LOG_FILE_PATH = "trading_bot.log"
LOG_LEVEL = "INFO"
MAX_RETRIES = 3
RETRY_DELAY_SECONDS = 5
ENABLE_NOTIFICATIONS = True
NOTIFICATION_THRESHOLD = 0.05

# Startup validation
if not KALSHI_KEY_ID:
    raise ValueError("KALSHI_KEY_ID is missing from .env")
if not KALSHI_PRIVATE_KEY_PATH:
    raise ValueError("KALSHI_PRIVATE_KEY_PATH is missing from .env")
if not TELEGRAM_BOT_TOKEN:
    raise ValueError("TELEGRAM_BOT_TOKEN is missing from .env")
if not TELEGRAM_CHAT_ID:
    raise ValueError("TELEGRAM_CHAT_ID is missing from .env")