"""Run the real server in online mode with an isolated in-memory account store.

Used by tests/test_online_browser.cjs. Prints the port, then serves until killed.
Recorded readings go to a list instead of MySQL.
"""
import os
import sqlite3
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

os.environ['SENSOR_VIEWER_MODE'] = 'online'
os.environ.setdefault('SENSOR_VIEWER_HOSTS', '')
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

import server  # noqa: E402
from accounts import Accounts  # noqa: E402
from test_accounts import Cursor  # noqa: E402

db = sqlite3.connect(':memory:', check_same_thread=False)
db.executescript('''
    CREATE TABLE schools (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
    INSERT INTO schools VALUES (1,'Sandanski'), (2,'Knezha'), (3,'Sadovo');
    CREATE TABLE accounts (id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE COLLATE NOCASE NOT NULL, school_id INTEGER NOT NULL REFERENCES schools(id),
        role TEXT NOT NULL, password_hash TEXT, shared_password TEXT);
''')
db_lock = threading.RLock()


@contextmanager
def transaction():
    with db_lock:
        try:
            yield Cursor(db)
            db.commit()
        except Exception:
            db.rollback()
            raise


class ListRecorder:
    def __init__(self):
        self.rows = []

    def record(self, timestamp, measurements, school_id=None, account_id=None):
        self.rows.extend((school_id, account_id, *m) for m in measurements if m[2] is not None)

    def status(self):
        return {'message': 'Recording to MySQL.', 'pending': 0, 'rows': len(self.rows)}


with patch('accounts.transaction', transaction):
    store = Accounts()
    store.create({'username': 'admin', 'password': 'admin-password-1', 'school_id': 1}, bootstrap=True)
    admin_id = db.execute("SELECT id FROM accounts WHERE username='admin'").fetchone()[0]
    store.create({'username': 'plovdiv', 'password': 'school-password-1', 'school_id': 3}, actor_id=admin_id)
    server.accounts = store
    recorder = ListRecorder()
    server.browser_readers.recorder = recorder
    httpd = server.ThreadingHTTPServer(('127.0.0.1', int(sys.argv[1])), server.Handler)
    print(httpd.server_port, flush=True)
    httpd.serve_forever()
