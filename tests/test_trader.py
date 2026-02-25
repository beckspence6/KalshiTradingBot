import unittest
from unittest.mock import Mock
import datetime

from src.trader import Trader

class MockAPI:
    def __init__(self):
        self.last_order = None
    def place_order(self, **kwargs):
        # simulate immediate fill
        order_id = f"MOCK-{int(datetime.datetime.now().timestamp()*1000)}"
        return {'order': {'order_id': order_id, 'status': 'filled', 'filled_quantity': kwargs.get('count', 1)}}
    def get_orderbook(self, market_ticker):
        return {'orderbook': {'asks': [], 'bids': []}}
    def get_fills(self, limit=100):
        return {'fills': []}
    def get_orders(self, status=None, limit=100):
        return {'orders': []}

class TestTrader(unittest.TestCase):
    def test_place_single_trade_paper(self):
        mock_api = MockAPI()
        mock_notifier = Mock()
        mock_logger = Mock()
        t = Trader(mock_api, mock_notifier, mock_logger, 1000)
        entry = {
            'ticker': 'TEST_MARKET',
            'signal': True,
            'signal_side': 'yes',
            'signal_price_dollars': 0.1,
            'signal_price_cents': 10,
            'signal_reason': 'unit test'
        }
        success = t._place_single_trade(entry)
        self.assertTrue(success)
        # ensure position tracked
        self.assertTrue(any('TEST_MARKET' in k for k in t.current_positions.keys()))

if __name__ == '__main__':
    unittest.main()
