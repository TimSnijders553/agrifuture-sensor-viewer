"""Online mode: the browser reads USB and posts raw serial text to the server."""
import http.client
import json
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import server
from server import BrowserReader, Handler, ThreadingHTTPServer
import test_accounts

AIR = 'Air  #1: 24.5 C 50 %   #2: 23.8 C 55 %   difference: 0.7 C -5 %\n'
WATER = 'Water #1: 20.1 C   #2: 19.8 C   difference: 0.30 C\n'


class BrowserReaderTests(unittest.TestCase):
    def test_reset_feed_split_lines_and_record_for_school(self):
        recorder = MagicMock()
        reader = BrowserReader({'id': 7, 'school_id': 2}, recorder)
        reader.update({'reset': True, 'connected': True, 'port': 'Arduino (2341:0043)', 'baudRate': 115200})
        # Text arrives in arbitrary chunks; lines must be reassembled.
        reader.update({'connected': True, 'text': AIR[:20]})
        reader.update({'connected': True, 'text': AIR[20:] + WATER})
        state = reader.snapshot()
        self.assertTrue(state['connected'])
        self.assertEqual(state['air1'], {'temperature': 24.5, 'humidity': 50.0})
        self.assertEqual(state['waterDifference'], 0.3)
        self.assertEqual(reader.serial_snapshot()['output'], AIR + WATER)
        schools = {call.kwargs['school_id'] for call in recorder.record.call_args_list}
        self.assertEqual(schools, {2})
        self.assertEqual(recorder.record.call_count, 2)

    def test_disconnect_lost_and_timeout(self):
        reader = BrowserReader({'id': 1, 'school_id': 1})
        reader.update({'reset': True, 'connected': True, 'baudRate': 115200})
        reader.update({'connected': False, 'lost': True})
        self.assertFalse(reader.snapshot()['connected'])
        self.assertIn('Connection lost', reader.snapshot()['message'])
        reader.update({'reset': True, 'connected': True, 'baudRate': 115200})
        reader.last_seen = time.monotonic() - server.BROWSER_TIMEOUT_SECONDS - 1
        self.assertFalse(reader.snapshot()['connected'])
        # A late batch from a still-open tab restores the connection.
        reader.update({'connected': True, 'text': AIR})
        self.assertTrue(reader.snapshot()['connected'])

    def test_rejects_bad_input(self):
        reader = BrowserReader({'id': 1, 'school_id': 1})
        with self.assertRaises(ValueError):
            reader.update({'connected': True, 'text': 5})
        with self.assertRaises(ValueError):
            reader.update({'connected': True, 'baudRate': 1234})
        with self.assertRaises(ValueError):
            reader.update({'connected': True, 'text': 'x' * (server.BROWSER_TEXT_LIMIT + 1)})


class OnlineHttpTests(unittest.TestCase):
    # Reuse the isolated account store from the account tests (not their test methods).
    setUp = test_accounts.AccountTests.setUp
    tearDown = test_accounts.AccountTests.tearDown

    def test_http_online_mode(self):
        host = 'sensors.example.org'
        patches = [patch('server.accounts', self.store), patch('server.ONLINE', True),
                   patch('server.PUBLIC_HOSTS', (host,)), patch('accounts.READABLE_PASSWORDS', False),
                   patch('server.COOKIE_FLAGS', 'HttpOnly; SameSite=Strict; Path=/; Secure'),
                   patch('server.browser_readers', server.BrowserReaders())]
        for item in patches:
            item.start()
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()

        def request(path, payload=None, cookie='', extra=None):
            connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port)
            headers = {'Host': host, 'Origin': f'https://{host}', 'X-Requested-With': 'SensorViewer',
                       'Cookie': cookie}
            headers.update(extra or {})
            connection.request('POST' if payload is not None else 'GET', path,
                               json.dumps(payload) if payload is not None else None, headers)
            response = connection.getresponse()
            data = response.read()
            connection.close()
            return response.status, dict(response.getheaders()), data

        try:
            self.assertEqual(request('/api/auth/status', extra={'Host': 'evil.example'})[0], 403)
            self.assertEqual(request('/api/auth/setup', self.admin_payload,
                                     extra={'Origin': f'http://{host}'})[0], 403)
            self.assertEqual(request('/api/auth/setup', self.admin_payload)[0], 200)
            status, headers, _ = request('/api/auth/login', self.admin_payload)
            self.assertEqual(status, 200)
            self.assertIn('Secure', headers['Set-Cookie'])
            admin = headers['Set-Cookie'].split(';')[0]

            status, _, page = request('/', cookie=admin)
            self.assertIn(b'data-serial-mode="browser"', page)

            # No readable passwords online, for new or reset accounts.
            payload = {'username': 'plovdiv', 'password': 'school-pass-123', 'school_id': 3}
            self.assertEqual(request('/api/accounts/create', payload, cookie=admin)[0], 200)
            listing = json.loads(request('/api/accounts', cookie=admin)[2])
            self.assertFalse(listing['passwordsViewable'])
            self.assertTrue(all(account['password'] is None for account in listing['accounts']))
            self.assertEqual(self.db.execute('SELECT COUNT(*) FROM accounts WHERE shared_password IS NOT NULL')
                             .fetchone()[0], 0)

            status, headers, _ = request('/api/auth/login', payload)
            user = headers['Set-Cookie'].split(';')[0]
            self.assertEqual(request('/api/browser-serial', {'connected': True, 'text': AIR})[0], 401)
            # Online, school users may pick another speed (their sketch may use 9600).
            self.assertEqual(request('/api/browser-serial', {'reset': True, 'connected': True,
                                                             'baudRate': 9600}, cookie=user)[0], 200)
            self.assertEqual(request('/api/browser-serial', {'reset': True, 'connected': True, 'port': 'Arduino',
                                                             'baudRate': 115200}, cookie=user)[0], 200)
            self.assertEqual(request('/api/browser-serial', {'connected': True, 'text': AIR + WATER},
                                     cookie=user)[0], 200)
            state = json.loads(request('/api/state', cookie=user)[2])
            self.assertTrue(state['connected'])
            self.assertEqual(state['air2']['humidity'], 55.0)
            # Each account sees only its own board.
            self.assertFalse(json.loads(request('/api/state', cookie=admin)[2])['connected'])

            # Admins can watch a user's raw output; users cannot open the monitor.
            user_id = self.db.execute("SELECT id FROM accounts WHERE username='plovdiv'").fetchone()[0]
            monitor = json.loads(request(f'/api/serial?account_id={user_id}', cookie=admin)[2])
            self.assertEqual(monitor['output'], AIR + WATER)
            self.assertEqual(request('/api/serial', cookie=user)[0], 403)
            self.assertEqual(request('/api/serial/clear', {'account_id': user_id}, cookie=admin)[0], 200)
            self.assertEqual(json.loads(request(f'/api/serial?account_id={user_id}', cookie=admin)[2])['output'], '')

            # Python-side USB endpoints are disabled online.
            self.assertEqual(request('/api/connect', {'port': '/dev/ttyUSB0'}, cookie=user)[0], 400)
            self.assertEqual(request('/api/auto-connect', {}, cookie=user)[0], 400)

            self.assertEqual(request('/api/browser-serial', {'connected': False}, cookie=user)[0], 200)
            self.assertFalse(json.loads(request('/api/state', cookie=user)[2])['connected'])
        finally:
            httpd.shutdown()
            httpd.server_close()
            for item in reversed(patches):
                item.stop()


if __name__ == '__main__':
    unittest.main()
