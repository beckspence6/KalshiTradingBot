import logging

class Logger:
    def __init__(self, log_file='trading_bot.log'):
        self.logger = logging.getLogger('KalshiTradingBot')
        self.logger.setLevel(logging.DEBUG)

        # Prevent duplicate handlers if Logger is instantiated more than once
        if self.logger.handlers:
            return

        # File handler — captures everything including DEBUG
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(logging.DEBUG)

        # Console handler — shows INFO and above
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)

        formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
        file_handler.setFormatter(formatter)
        console_handler.setFormatter(formatter)

        self.logger.addHandler(file_handler)
        self.logger.addHandler(console_handler)

    def debug(self, message):
        self.logger.debug(message)

    def info(self, message):
        self.logger.info(message)

    def warning(self, message):
        self.logger.warning(message)

    def error(self, message):
        self.logger.error(message)

    def critical(self, message):
        self.logger.critical(message)

    def log_trade(self, trade_info):
        self.logger.info(f'Trade executed: {trade_info}')

    def log_error(self, error_info):
        self.logger.error(f'Error occurred: {error_info}')