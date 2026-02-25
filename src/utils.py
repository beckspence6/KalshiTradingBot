def validate_api_key(api_key):
    """Validate that an API key exists and is a non-empty string."""
    if not api_key or not isinstance(api_key, str):
        raise ValueError("Invalid API key provided.")

def validate_telegram_token(token):
    """Validate that a Telegram bot token exists and is a non-empty string."""
    if not token or not isinstance(token, str):
        raise ValueError("Invalid Telegram bot token provided.")

def validate_chat_id(chat_id):
    """Validate chat ID — accepts both string and integer since .env loads as string."""
    if chat_id is None:
        raise ValueError("Chat ID cannot be None.")
    try:
        int(chat_id)  # Must be castable to int even if stored as string
    except (ValueError, TypeError):
        raise ValueError(f"Invalid chat ID: {chat_id}. Must be a numeric value.")

def format_trade_message(trade_details):
    """Format a trade details dict or string into a readable message."""
    if isinstance(trade_details, dict):
        lines = [f"  {k}: {v}" for k, v in trade_details.items()]
        return "Trade executed:\n" + "\n".join(lines)
    return f"Trade executed: {trade_details}"

def calculate_risk_amount(bankroll, risk_factor):
    """Calculate the dollar amount to risk given bankroll and risk factor."""
    if bankroll <= 0:
        raise ValueError("Bankroll must be greater than zero.")
    if not (0 < risk_factor <= 1):
        raise ValueError("Risk factor must be between 0 and 1.")
    return bankroll * risk_factor

def calculate_position_size(bankroll, max_position_pct, price_dollars):
    """
    Calculate number of contracts to buy given bankroll, max position
    percentage, and price per contract in dollars.
    """
    if price_dollars <= 0:
        return 0
    max_value = bankroll * max_position_pct
    return int(max_value / price_dollars)

def is_valid_trade_interval(interval):
    """Check that a trade interval is a positive number."""
    return isinstance(interval, (int, float)) and interval > 0

def parse_kalshi_price(market, dollars_field, cents_field):
    """
    Safely extract a price from a Kalshi market object.
    Tries the dollars field first (new API), falls back to cents / 100.
    Returns a float between 0.0 and 1.0, or None if not found.
    """
    val = market.get(dollars_field)
    if val is not None:
        return float(val)
    val = market.get(cents_field)
    if val is not None:
        return float(val) / 100.0
    return None