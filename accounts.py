"""Local database accounts, password hashing, and expiring browser sessions."""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from contextlib import contextmanager

from database import CONFIG, connect

SESSION_SECONDS = 8 * 60 * 60
# Readable copies of passwords are a local convenience only; never kept on an online server.
READABLE_PASSWORDS = os.environ.get('SENSOR_VIEWER_MODE', 'local').strip().lower() != 'online'


class AccountError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def hash_password(password):
    if not isinstance(password, str) or not 10 <= len(password) <= 128:
        raise AccountError('Use a password between 10 and 128 characters.')
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return f'scrypt${salt}${digest}'


def check_password(password, encoded):
    if not encoded or not isinstance(password, str) or len(password) > 128:
        return False
    try:
        method, salt, expected = encoded.split('$')
        if method != 'scrypt':
            return False
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


@contextmanager
def transaction():
    try:
        connection = connect(json.loads(CONFIG.read_text(encoding='utf-8')))
    except ModuleNotFoundError:
        raise AccountError('Database support is missing. Run install.bat (Windows) or install.command (Mac/Linux), then restart the viewer.', 503) from None
    try:
        with connection.cursor() as cursor:
            yield cursor
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


FIELDS = 'a.id, a.username, a.school_id, s.name, a.role, a.password_hash'


def account(row):
    return dict(zip(('id', 'username', 'school_id', 'school', 'role'), row[:5]))


def validate(payload):
    username = payload.get('username', '')
    if not isinstance(username, str) or not username.strip() or len(username.strip()) > 100:
        raise AccountError('Enter a username of 1 to 100 characters.')
    school_id = payload.get('school_id')
    if type(school_id) is not int or school_id <= 0:
        raise AccountError('Choose a school.')
    role = payload.get('role', 'user')
    if role not in ('admin', 'user'):
        raise AccountError('Choose admin or user.')
    return username.strip(), school_id, role


class Accounts:
    def __init__(self):
        self.sessions = {}
        self.lock = threading.RLock()
        self.failures = []
        # Spend the same password hashing work on unknown usernames.
        self.dummy_hash = hash_password(secrets.token_urlsafe(24))

    def status(self):
        with transaction() as cursor:
            cursor.execute("SELECT COUNT(*) FROM accounts WHERE role='admin'")
            return {'setup_required': cursor.fetchone()[0] == 0}

    def schools(self):
        with transaction() as cursor:
            cursor.execute('SELECT id, name FROM schools ORDER BY CASE WHEN id=4 THEN 0 ELSE 1 END, id')
            return [dict(zip(('id', 'name'), row)) for row in cursor.fetchall()]

    def login_choices(self):
        """Shared user-account names for the sign-in picker; no credentials."""
        with transaction() as cursor:
            cursor.execute("SELECT a.username, s.name FROM accounts a "
                           "JOIN schools s ON s.id=a.school_id "
                           "WHERE a.role='user' AND a.password_hash IS NOT NULL ORDER BY a.username")
            return [dict(zip(('username', 'school'), row)) for row in cursor.fetchall()]

    def monitor_choices(self):
        """Account labels only; the HTTP route enforces administrator access."""
        with transaction() as cursor:
            cursor.execute('SELECT a.id, a.username, s.name FROM accounts a '
                           'JOIN schools s ON s.id=a.school_id ORDER BY a.username')
            return [dict(zip(('id', 'username', 'school'), row)) for row in cursor.fetchall()]

    def current(self, token):
        with self.lock:
            now = time.monotonic()
            self.sessions = {key: value for key, value in self.sessions.items() if value[2] > now}
            session = self.sessions.get(token)
        if not session:
            return None
        with transaction() as cursor:
            cursor.execute(f'SELECT {FIELDS} FROM accounts a JOIN schools s ON s.id=a.school_id WHERE a.id=%s', (session[0],))
            row = cursor.fetchone()
        if row and row[5] == session[1]:
            return account(row)
        self.logout(token)
        return None

    def logout(self, token):
        with self.lock:
            self.sessions.pop(token, None)

    def login(self, payload):
        username = payload.get('username', '')
        if not isinstance(username, str) or len(username) > 100:
            raise AccountError('Username or password is incorrect.', 401)
        with self.lock:
            now = time.monotonic()
            self.failures = [t for t in self.failures if t > now - 60]
            if len(self.failures) >= 10:
                raise AccountError('Too many login attempts. Wait one minute and try again.', 429)
        with transaction() as cursor:
            cursor.execute(f'SELECT {FIELDS} FROM accounts a JOIN schools s ON s.id=a.school_id WHERE a.username=%s', (username.strip(),))
            row = cursor.fetchone()
        valid = check_password(payload.get('password'), row[5] if row and row[5] else self.dummy_hash)
        if not row or not row[5] or not valid:
            with self.lock:
                self.failures.append(time.monotonic())
            raise AccountError('Username or password is incorrect.', 401)
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions = {key: value for key, value in self.sessions.items() if value[2] > time.monotonic()}
            self.sessions[token] = (row[0], row[5], time.monotonic() + SESSION_SECONDS)
        return account(row), token

    def create(self, payload, bootstrap=False, actor_id=None):
        username, school_id, role = validate(payload)
        password_hash = hash_password(payload.get('password'))
        with transaction() as cursor:
            # Serializes bootstrap and account edits, including last-admin checks.
            cursor.execute('SELECT id, role FROM accounts ORDER BY id FOR UPDATE')
            rows = cursor.fetchall()
            if not bootstrap and dict(rows).get(actor_id) != 'admin':
                raise AccountError('Administrator access required.', 403)
            if bootstrap and any(row[1] == 'admin' for row in rows):
                raise AccountError('An administrator already exists. Please sign in.', 409)
            cursor.execute('SELECT id FROM schools WHERE id=%s', (school_id,))
            if not cursor.fetchone():
                raise AccountError('Choose an existing school.')
            cursor.execute('INSERT INTO accounts (username, school_id, role, password_hash, shared_password) VALUES (%s,%s,%s,%s,%s)',
                           (username, school_id, 'admin' if bootstrap else role, password_hash,
                            payload['password'] if READABLE_PASSWORDS else None))

    def list(self, actor_id=None):
        with transaction() as cursor:
            cursor.execute('SELECT role FROM accounts WHERE id=%s', (actor_id,))
            actor = cursor.fetchone()
            if not actor or actor[0] != 'admin':
                raise AccountError('Administrator access required.', 403)
            cursor.execute(f'SELECT {FIELDS}, a.shared_password FROM accounts a JOIN schools s ON s.id=a.school_id ORDER BY a.username')
            return [{**account(row), 'password': row[6] if READABLE_PASSWORDS else None}
                    for row in cursor.fetchall()]

    def update(self, payload, actor_id=None):
        username, school_id, role = validate(payload)
        identifier = payload.get('id')
        if type(identifier) is not int:
            raise AccountError('Choose an account.')
        password = payload.get('password')
        password_hash = hash_password(password) if password else None
        with transaction() as cursor:
            cursor.execute('SELECT id, role FROM accounts ORDER BY id FOR UPDATE')
            rows = dict(cursor.fetchall())
            if rows.get(actor_id) != 'admin':
                raise AccountError('Administrator access required.', 403)
            if identifier not in rows:
                raise AccountError('Account not found.', 404)
            if rows[identifier] == 'admin' and role != 'admin' and list(rows.values()).count('admin') == 1:
                raise AccountError('Keep at least one administrator account.')
            cursor.execute('SELECT id FROM schools WHERE id=%s', (school_id,))
            if not cursor.fetchone():
                raise AccountError('Choose an existing school.')
            if not READABLE_PASSWORDS:
                cursor.execute('UPDATE accounts SET shared_password=NULL WHERE id=%s', (identifier,))
            cursor.execute('UPDATE accounts SET username=%s, school_id=%s, role=%s, password_hash=COALESCE(%s,password_hash), shared_password=COALESCE(%s,shared_password) WHERE id=%s',
                           (username, school_id, role, password_hash,
                            password if password_hash and READABLE_PASSWORDS else None, identifier))

accounts = Accounts()
