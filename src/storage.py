import sqlite3
import threading
import datetime
from pathlib import Path

DB_PATH = Path(__file__).parent / 'trading_data.db'

_lock = threading.Lock()

def _get_conn():
    conn = sqlite3.connect(str(DB_PATH), detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with _lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute('''
            CREATE TABLE IF NOT EXISTS positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                side TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                entry_price REAL NOT NULL,
                entry_time TIMESTAMP NOT NULL,
                order_id TEXT,
                status TEXT DEFAULT 'open'
            )
        ''')
        cur.execute('''
            CREATE TABLE IF NOT EXISTS fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT,
                ticker TEXT,
                side TEXT,
                count INTEGER,
                price REAL,
                action TEXT,
                timestamp TIMESTAMP
            )
        ''')
        cur.execute('''
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT,
                ticker TEXT,
                side TEXT,
                count INTEGER,
                price REAL,
                action TEXT,
                status TEXT,
                created_at TIMESTAMP
            )
        ''')
        cur.execute('''
            CREATE TABLE IF NOT EXISTS pnl_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date DATE,
                pnl REAL
            )
        ''')
        conn.commit()
        conn.close()

# Positions
def add_position(ticker, side, quantity, entry_price, order_id=None, entry_time=None):
    entry_time = entry_time or datetime.datetime.now()
    with _lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute(
            'INSERT INTO positions (ticker, side, quantity, entry_price, entry_time, order_id, status) VALUES (?, ?, ?, ?, ?, ?, ?)',
            (ticker, side, quantity, entry_price, entry_time, order_id, 'open')
        )
        conn.commit()
        conn.close()

def close_position_by_order(order_id):
    with _lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute('UPDATE positions SET status = ? WHERE order_id = ?', ('closed', order_id))
        conn.commit()
        conn.close()

def list_open_positions():
    with _lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute('SELECT * FROM positions WHERE status = ?', ('open',))
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows

# Orders and fills
def add_order(order_id, ticker, side, count, price, action, status='resting'):
    with _lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute('INSERT INTO orders (order_id, ticker, side, count, price, action, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (order_id, ticker, side, count, price, action, status, datetime.datetime.now()))
        conn.commit()
        conn.close()

def update_order_status(order_id, status):
    with _lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute('UPDATE orders SET status = ? WHERE order_id = ?', (status, order_id))
        conn.commit()
        conn.close()

def add_fill(order_id, ticker, side, count, price, action):
    with _lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute('INSERT INTO fills (order_id, ticker, side, count, price, action, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (order_id, ticker, side, count, price, action, datetime.datetime.now()))
        conn.commit()
        conn.close()

# PnL
def record_daily_pnl(date, pnl):
    with _lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute('INSERT INTO pnl_history (date, pnl) VALUES (?, ?)', (date, pnl))
        conn.commit()
        conn.close()

def get_daily_pnl(date=None):
    date = date or datetime.date.today()
    with _lock:
        conn = _get_conn()
        cur = conn.cursor()
        cur.execute('SELECT SUM(pnl) as total FROM pnl_history WHERE date = ?', (date,))
        row = cur.fetchone()
        conn.close()
        return row['total'] or 0.0

# Reconciliation helpers
def wipe_db():
    # Dangerous helper for tests
    with _lock:
        if DB_PATH.exists():
            DB_PATH.unlink()
        init_db()

# Initialize DB on import
init_db()
