"""Account behavior and HTTP permission checks against an isolated test store."""
import http.client
import json
import sqlite3
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from accounts import Accounts, AccountError, check_password, hash_password
from server import Handler, ThreadingHTTPServer


class Cursor:
    def __init__(self, connection):
        self.cursor = connection.cursor()

    def execute(self, sql, values=()):
        self.cursor.execute(sql.replace('%s', '?').replace(' FOR UPDATE', ''), values)

    def fetchone(self):
        return self.cursor.fetchone()

    def fetchall(self):
        return self.cursor.fetchall()


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:', check_same_thread=False)
        self.db.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE schools (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
            INSERT INTO schools VALUES (1,'1'), (2,'2'), (3,'3');
            CREATE TABLE accounts (id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE COLLATE NOCASE NOT NULL, school_id INTEGER NOT NULL REFERENCES schools(id),
                role TEXT NOT NULL, password_hash TEXT, shared_password TEXT);
        ''')

        @contextmanager
        def transaction():
            try:
                yield Cursor(self.db)
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise

        self.patch = patch('accounts.transaction', transaction)
        self.patch.start()
        self.store = Accounts()
        self.admin_payload = {'username': 'owner', 'password': 'test-password-123', 'school_id': 1}

    def tearDown(self):
        self.patch.stop()
        self.db.close()

    def bootstrap(self):
        self.store.create(self.admin_payload, bootstrap=True)
        return self.store.login(self.admin_payload)

    def test_bootstrap_is_one_time_and_forces_admin(self):
        self.assertTrue(self.store.status()['setup_required'])
        user, _ = self.bootstrap()
        self.assertEqual((user['role'], user['school']), ('admin', '1'))
        self.assertFalse(self.store.status()['setup_required'])
        with self.assertRaises(AccountError):
            self.store.create({**self.admin_payload, 'username': 'another'}, bootstrap=True)

    def test_login_choices_only_contain_shared_user_names_and_schools(self):
        self.assertEqual(self.store.login_choices(), [])
        admin, _ = self.bootstrap()
        self.store.create({**self.admin_payload, 'username': 'school-two', 'school_id': 2}, actor_id=admin['id'])
        self.assertEqual(self.store.login_choices(), [{'username': 'school-two', 'school': '2'}])
        self.db.execute("UPDATE accounts SET password_hash=NULL WHERE username='school-two'")
        self.db.commit()
        self.assertEqual(self.store.login_choices(), [])

    def test_password_hash_is_salted_and_wrong_password_fails(self):
        hashed = hash_password('test-password-123')
        self.assertNotEqual(hashed, hash_password('test-password-123'))
        self.assertNotIn('test-password-123', hashed)
        self.assertTrue(check_password('test-password-123', hashed))
        self.assertFalse(check_password('incorrect', hashed))
        self.assertFalse(check_password('test-password-123', None))
        with self.assertRaises(AccountError):
            hash_password('short')

    def test_create_edit_school_and_default_role(self):
        admin, _ = self.bootstrap()
        self.store.create({**self.admin_payload, 'username': 'student', 'school_id': 2}, actor_id=admin['id'])
        student, token = self.store.login({**self.admin_payload, 'username': 'student'})
        self.assertEqual(student['role'], 'user')
        self.store.update({**student, 'school_id': 3, 'username': 'renamed'}, actor_id=admin['id'])
        self.assertEqual(self.store.current(token)['school'], '3')
        self.assertEqual(self.store.current(token)['username'], 'renamed')
        self.assertNotIn('password_hash', self.store.list(actor_id=admin['id'])[0])

    def test_last_admin_and_invalid_values_are_rejected(self):
        admin, _ = self.bootstrap()
        with self.assertRaises(AccountError):
            self.store.update({**admin, 'role': 'user'}, actor_id=admin['id'])
        for changes in ({'role': 'superuser'}, {'school_id': 99}, {'username': '   '}):
            with self.assertRaises(AccountError):
                self.store.create({**self.admin_payload, 'username': 'new', **changes}, actor_id=admin['id'])
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create(self.admin_payload, actor_id=admin['id'])
        with self.assertRaises(AccountError):
            self.store.create({**self.admin_payload, 'username': 'unauthorized'}, actor_id=99)

    def test_password_reset_revokes_sessions_and_logout_expires(self):
        admin, token = self.bootstrap()
        self.store.update({**admin, 'password': 'replacement-password'}, actor_id=admin['id'])
        self.assertIsNone(self.store.current(token))
        with self.assertRaises(AccountError):
            self.store.login(self.admin_payload)
        _, token = self.store.login({**self.admin_payload, 'password': 'replacement-password'})
        self.store.logout(token)
        self.assertIsNone(self.store.current(token))
        _, token = self.store.login({**self.admin_payload, 'password': 'replacement-password'})
        with patch('accounts.time.monotonic', return_value=10**12):
            self.assertIsNone(self.store.current(token))

    def test_only_admins_can_view_and_reset_shared_passwords(self):
        admin, _ = self.bootstrap()
        self.store.create({**self.admin_payload, 'username': 'student'}, actor_id=admin['id'])
        student, token = self.store.login({**self.admin_payload, 'username': 'student'})
        with self.assertRaises(AccountError):
            self.store.list(actor_id=student['id'])
        with self.assertRaises(AccountError):
            self.store.list()
        with self.assertRaises(AccountError):
            self.store.update({**student, 'password': 'not-allowed-password'}, actor_id=student['id'])
        self.assertNotIn('password', self.store.current(token))
        self.assertNotIn('password', student)
        rows = self.store.list(actor_id=admin['id'])
        self.assertTrue(all(row['password'] == self.admin_payload['password'] for row in rows))
        self.store.update({**student, 'password': 'replacement-password'}, actor_id=admin['id'])
        self.assertIsNone(self.store.current(token))
        updated = next(row for row in self.store.list(actor_id=admin['id']) if row['id'] == student['id'])
        self.assertEqual(updated['password'], 'replacement-password')
        self.store.update({**updated, 'password': '', 'school_id': 2}, actor_id=admin['id'])
        updated = next(row for row in self.store.list(actor_id=admin['id']) if row['id'] == student['id'])
        self.assertEqual(updated['password'], 'replacement-password')
        self.assertEqual(updated['school_id'], 2)
        self.store.login({'username': 'student', 'password': 'replacement-password'})

    def test_legacy_password_is_unknown_until_admin_resets_it(self):
        admin, token = self.bootstrap()
        self.db.execute('UPDATE accounts SET shared_password=NULL')
        self.db.commit()
        self.assertIsNone(self.store.list(actor_id=admin['id'])[0]['password'])
        self.assertIsNotNone(self.store.current(token))
        self.store.update({**admin, 'password': 'replacement-password'}, actor_id=admin['id'])
        self.assertEqual(self.store.list(actor_id=admin['id'])[0]['password'], 'replacement-password')

    def test_unknown_username_and_bad_password_throttle(self):
        self.bootstrap()
        for i in range(10):
            with self.assertRaises(AccountError) as error:
                self.store.login({'username': 'missing', 'password': 'wrong'})
            self.assertEqual(error.exception.status, 401)
        with self.assertRaises(AccountError) as error:
            self.store.login(self.admin_payload)
        self.assertEqual(error.exception.status, 429)

    def test_successful_logins_do_not_exhaust_failure_limit(self):
        self.bootstrap()
        for _ in range(12):
            user, token = self.store.login(self.admin_payload)
            self.assertEqual(user['username'], 'owner')
            self.store.logout(token)
        self.assertEqual(self.store.failures, [])

    def test_http_login_permissions_csrf_and_logout(self):
        # Port zero avoids interfering with a viewer already running on 8765.
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        def request(path, payload=None, cookie='', extra=None, method=None):
            connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port)
            headers = {'Host': '127.0.0.1:8765', 'X-Requested-With': 'SensorViewer', 'Cookie': cookie}
            headers.update(extra or {})
            connection.request(method or ('POST' if payload is not None else 'GET'), path,
                               json.dumps(payload) if payload is not None else None, headers)
            response = connection.getresponse()
            data = response.read()
            result = response.status, dict(response.getheaders()), data
            connection.close()
            return result
        try:
            with patch('server.accounts', self.store):
                self.assertEqual(request('/')[0:1], (303,))
                self.assertEqual(request('/api/state')[0], 401)
                self.assertEqual(request('/api/auth/setup', self.admin_payload, extra={'Origin': 'https://example.com'})[0], 403)
                self.assertEqual(request('/api/auth/setup', self.admin_payload)[0], 200)
                self.assertEqual(request('/api/auth/setup', self.admin_payload)[0], 409)
                status, headers, body = request('/api/auth/login', self.admin_payload)
                self.assertEqual(status, 200)
                self.assertNotIn('password_hash', body.decode())
                self.assertIn('HttpOnly', headers['Set-Cookie'])
                cookie = headers['Set-Cookie'].split(';')[0]
                status, _, page = request('/', cookie=cookie)
                self.assertEqual(status, 200)
                self.assertIn(b'id="signed-in-user"', page)
                self.assertNotIn(b'<!-- include:', page)
                for name, active in (('accounts.html', '/accounts.html'),
                                     ('create-account.html', '/create-account.html')):
                    status, _, page = request('/' + name, cookie=cookie)
                    self.assertEqual(status, 200)
                    self.assertIn(('href="' + active + '" aria-current="page"').encode(), page)
                    self.assertEqual(page.count(b'aria-current="page"'), 1)
                    self.assertNotIn(b'{{', page)
                for asset in ('/css/style.css', '/js/app.js', '/js/auth.js', '/js/graphs.js', '/js/i18n.js'):
                    status, _, body = request(asset)
                    self.assertEqual(status, 200)
                    self.assertTrue(body)
                for private_path in ('/partials/admin-nav.html', '/server.py', '/data/database.json',
                                     '/js/../partials/dashboard-nav.html'):
                    self.assertEqual(request(private_path, cookie=cookie)[0], 404)
                status, _, body = request('/api/accounts', cookie=cookie)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)['accounts'][0]['password'], self.admin_payload['password'])
                self.assertNotIn('password_hash', body.decode())
                self.assertEqual(request('/api/auth/password', {'password': 'replacement-password'}, cookie)[0], 403)
                self.assertEqual(request('/api/serial', cookie=cookie)[0], 200)
                monitor = json.loads(request('/api/serial?account_id=1', cookie=cookie)[2])
                self.assertEqual(monitor['accounts'], [{'id': 1, 'username': 'owner', 'school': '1'}])
                self.assertNotIn('password', json.dumps(monitor))
                self.assertFalse(monitor['connected'])
                self.assertEqual(monitor['output'], '')
                self.assertEqual(request('/api/serial?account_id=missing', cookie=cookie)[0], 400)
                self.assertEqual(request('/api/serial?account_id=999', cookie=cookie)[0], 404)
                self.assertEqual(request('/api/serial/clear', {'account_id': 999}, cookie)[0], 409)
                self.assertEqual(request('/api/serial/clear', {}, cookie)[0], 200)
                self.assertEqual(request('/api/accounts/create', {**self.admin_payload, 'username': 'student'}, cookie)[0], 200)
                status, _, body = request('/api/auth/usernames')
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), {'accounts': [{'username': 'student', 'school': '1'}]})
                _, student_headers, _ = request('/api/auth/login', {**self.admin_payload, 'username': 'student'})
                student_cookie = student_headers['Set-Cookie'].split(';')[0]
                self.assertEqual(request('/api/auth/password', {'current_password': self.admin_payload['password'], 'password': 'replacement-password'}, student_cookie)[0], 403)
                self.assertNotIn('password', json.loads(request('/api/auth/me', cookie=student_cookie)[2])['user'])
                self.assertNotIn(b'id="change-password"', request('/', cookie=student_cookie)[2])
                new_account = {**self.admin_payload, 'username': 'blocked', 'role': 'admin'}
                self.assertEqual(request('/api/accounts/create', new_account)[0], 401)
                self.assertEqual(request('/api/accounts/create', new_account, student_cookie)[0], 403)
                self.assertEqual(request('/api/auth/setup', new_account, student_cookie)[0], 409)
                self.assertEqual(request('/api/accounts', cookie=student_cookie)[0], 403)
                self.assertEqual(request('/api/accounts/update', {'id': 1}, student_cookie)[0], 403)
                self.assertEqual(request('/api/state', cookie=student_cookie)[0], 200)
                self.assertEqual(request('/api/serial', cookie=student_cookie)[0], 403)
                self.assertEqual(request('/api/serial?account_id=1', cookie=student_cookie)[0], 403)
                self.assertEqual(request('/api/serial/clear', {}, student_cookie)[0], 403)
                with patch('server.automatic_ports', return_value=['COM_AUTO']), patch('server.reader.connect', return_value=(True, 'Connected')) as auto_connect, patch('server.reader.snapshot', return_value={'connected': False}):
                    self.assertEqual(request('/api/auto-connect', {}, student_cookie)[0], 200)
                    self.assertEqual(auto_connect.call_args.args, ('COM_AUTO', 115200))
                    self.assertEqual(auto_connect.call_args.kwargs['owner']['school_id'], 1)
                    self.assertEqual(auto_connect.call_args.kwargs['owner']['username'], 'student')
                with patch('server.reader.connect') as auto_connect:
                    with patch('server.reader.snapshot', return_value={'connected': True}):
                        self.assertEqual(request('/api/auto-connect', {}, student_cookie)[0], 200)
                    with patch('server.reader.snapshot', return_value={'connected': False}), patch('server.automatic_ports', return_value=['COM_A', 'COM_B']):
                        result = request('/api/auto-connect', {}, student_cookie)
                        self.assertTrue(json.loads(result[2])['choosePort'])
                    with patch('server.reader.snapshot', return_value={'connected': False}), patch('server.automatic_ports', return_value=[]):
                        self.assertEqual(request('/api/auto-connect', {}, student_cookie)[0], 200)
                    auto_connect.assert_not_called()
                with patch('server.reader.connect', return_value=(True, 'Connected')) as connect:
                    self.assertEqual(request('/api/connect', {'port': 'COM_TEST', 'baudRate': 9600}, student_cookie)[0], 403)
                    connect.assert_not_called()
                    self.assertEqual(request('/api/connect', {'port': 'COM_TEST'}, student_cookie)[0], 200)
                    self.assertEqual(connect.call_args.args, ('COM_TEST', 115200))
                    self.assertEqual(connect.call_args.kwargs['owner']['school_id'], 1)
                    self.assertEqual(request('/api/connect', {'port': 'COM_TEST', 'baudRate': 9600}, cookie)[0], 200)
                    self.assertEqual(connect.call_args.args, ('COM_TEST', 9600))
                    self.assertEqual(connect.call_args.kwargs['owner']['role'], 'admin')
                bridge = __import__('server').reader
                self.store.create({**self.admin_payload, 'username': 'other-school', 'school_id': 2}, actor_id=1)
                from unittest.mock import Mock
                recorder = Mock()
                with patch.object(bridge, 'recorder', recorder), patch.object(bridge, 'owner', None):
                    with patch.object(bridge, 'connect') as reconnect:
                        _, other_headers, _ = request('/api/auth/login', {**self.admin_payload, 'username': 'other-school'})
                        other_cookie = other_headers['Set-Cookie'].split(';')[0]
                        bridge._parse_line('Water #1: 20.1 C #2: 19.8 C difference: 0.30 C')
                        self.assertEqual(recorder.record.call_args.kwargs['school_id'], 2)
                        self.assertEqual(request('/api/serial', cookie=cookie)[0], 200)
                        with patch.object(bridge, 'snapshot', return_value={'connected': True}):
                            self.assertTrue(json.loads(request('/api/state', cookie=student_cookie)[2])['connected'])
                            self.assertEqual(request('/api/auto-connect', {}, student_cookie)[0], 200)
                        self.assertEqual(bridge.owner['school_id'], 2)
                        request('/api/auth/login', {**self.admin_payload, 'username': 'student'})
                        bridge._parse_line('Water #1: 21.1 C #2: 19.8 C difference: 1.30 C')
                        self.assertEqual(recorder.record.call_args.kwargs['school_id'], 1)
                        reconnect.assert_not_called()
                        request('/api/auth/logout', {}, other_cookie)
                        self.assertEqual(bridge.owner['school_id'], 1)
                        request('/api/auth/logout', {}, student_cookie)
                        recorder.reset_mock()
                        bridge._parse_line('Water #1: 22.1 C #2: 19.8 C difference: 2.30 C')
                        recorder.record.assert_not_called()
                _, student_headers, _ = request('/api/auth/login', {**self.admin_payload, 'username': 'student'})
                student_cookie = student_headers['Set-Cookie'].split(';')[0]
                self.assertEqual(request('/accounts.html', cookie=student_cookie)[0], 403)
                self.assertEqual(request('/create-account.html', cookie=student_cookie)[0], 403)
                self.assertEqual(request('/create-account.html', cookie=cookie)[0], 200)
                self.assertEqual(request('/create-account.html')[0], 303)
                self.assertEqual(request('/api/auth/logout', {}, cookie)[0], 200)
                self.assertEqual(request('/api/accounts', cookie=cookie)[0], 401)
                self.assertEqual(request('/data/database.json')[0], 404)
                self.assertEqual(request('/data/database.json', method='HEAD')[0], 405)
                self.assertEqual(request('/api/auth/status', extra={'Host': 'example.com'})[0], 403)
                self.assertEqual(request('/login.html')[0], 200)
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
