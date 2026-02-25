import requests
import logging
from config import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID


class Notifier:
    def __init__(self, bot_token=None, chat_id=None):
        self.bot_token = bot_token or TELEGRAM_BOT_TOKEN
        self.chat_id = chat_id or TELEGRAM_CHAT_ID
        self.base_url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        self.logger = logging.getLogger(__name__)

    def send_message(self, message):
        """Send a plain text message to the Telegram chat."""
        try:
            payload = {
                'chat_id': self.chat_id,
                'text': message
                # No parse_mode — plain text avoids silent failures from
                # special characters in trade data like prices, tickers etc.
            }
            response = requests.post(self.base_url, json=payload, timeout=10)
            response.raise_for_status()
            self.logger.info("Telegram message sent successfully.")
        except requests.exceptions.HTTPError as http_err:
            self.logger.error(f"Telegram HTTP error: {http_err} — Response: {response.text}")
        except requests.exceptions.Timeout:
            self.logger.error("Telegram request timed out.")
        except Exception as err:
            self.logger.error(f"Telegram error: {err}")

    def send_trade_notification(self, message):
        """Send a trade execution notification."""
        self.send_message(f"Trade Notification:\n{message}")

    def send_error_notification(self, error_message):
        """Send an error alert."""
        self.send_message(f"ERROR:\n{error_message}")

    def notify_trade_action(self, action, details):
        """Send a trade action notification."""
        self.send_message(f"Trade Action: {action}\nDetails: {details}")

    def notify_error(self, error_message):
        """Send an error notification."""
        self.send_message(f"Error: {error_message}")

    def notify_system_status(self, status_message):
        """Send a system status update."""
        self.send_message(f"System Status: {status_message}")