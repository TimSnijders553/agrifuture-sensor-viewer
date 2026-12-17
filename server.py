#!/usr/bin/env python3
"""Local USB serial bridge for the Arduino sensor viewer."""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import threading
import time
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from database import Recorder, history
from accounts import accounts, AccountError, SESSION_SECONDS

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    serial = None
    list_ports = None


ROOT = Path(__file__).resolve().parent
WEB_ROOT = ROOT / 'web'

# Local mode (default): Python reads USB on this computer.
# Online mode: the browser reads USB with Web Serial and sends the raw text here.
ONLINE = os.environ.get('SENSOR_VIEWER_MODE', 'local').strip().lower() == 'online'
PORT = int(os.environ.get('SENSOR_VIEWER_PORT', '8765'))
LOCAL_HOSTS = (f'127.0.0.1:{PORT}', f'localhost:{PORT}')
PUBLIC_HOSTS = tuple(host.strip().lower() for host in os.environ.get('SENSOR_VIEWER_HOSTS', '').split(',')
                     if host.strip())
# A browser that stops sending (closed tab, sleeping laptop) counts as disconnected.
BROWSER_TIMEOUT_SECONDS = 90
BROWSER_TEXT_LIMIT = 65536


def host_allowed(host: str | None) -> bool:
    return bool(host) and (host in LOCAL_HOSTS or host.lower() in PUBLIC_HOSTS)


def expected_origin(host: str) -> str:
    return ('http://' if host in LOCAL_HOSTS else 'https://') + host.lower()
PAGES = ('index.html', 'login.html', 'accounts.html', 'create-account.html')
ASSETS = ('css/style.css', 'js/app.js', 'js/i18n.js', 'js/auth.js', 'js/graphs.js')


def render_page(name: str) -> bytes:
    """Expand trusted navigation partials before browser scripts initialize."""
    if name not in PAGES:
        raise ValueError('Unknown page')
    html = (WEB_ROOT / name).read_text(encoding='utf-8')
    for partial in ('dashboard-nav.html', 'admin-nav.html'):
        marker = '<!-- include: ' + partial + ' -->'
        if marker in html:
            html = html.replace(marker, (WEB_ROOT / 'partials' / partial).read_text(encoding='utf-8'))
    html = html.replace('{{accounts_current}}', ' aria-current="page"' if name == 'accounts.html' else '')
    html = html.replace('{{create_current}}', ' aria-current="page"' if name == 'create-account.html' else '')
    if ONLINE:
        html = html.replace('<body ', '<body data-serial-mode="browser" ', 1)
        local_note = 'Accounts and readings stay on this computer.'
        html = html.replace(f'data-i18n="{local_note}">{local_note}',
                            'data-i18n="Readings are saved on the school server.">Readings are saved on the school server.')
    return html.encode('utf-8')


# Behind HTTPS the session cookie must never travel over plain HTTP.
COOKIE_FLAGS = 'HttpOnly; SameSite=Strict; Path=/' + ('; Secure' if ONLINE else '')

BAUD_RATE = 115200
BAUD_RATES = (300, 1200, 2400, 4800, 9600, 19200, 38400, 57600, 74880, 115200, 230400, 460800, 921600)
SERIAL_BUFFER_LIMIT = 200_000


def automatic_ports():
    """Recognizable board/USB serial adapters; other serial ports stay manual."""
    if list_ports is None:
        return []
    return [port.device for port in list_ports.comports()
                  if re.search(r'arduino|esp32|esp8266|cp210|ch340|ch341|ch910|ft232|usb.serial|usb jtag',
                               ' '.join(str(getattr(port, field, '') or '')
                                        for field in ('description', 'manufacturer', 'product')), re.I)]

AIR_RE = re.compile(
    r"Air\s+#1:\s*(\S+)\s+C\s+(\S+)\s+%\s+#2:\s*(\S+)\s+C\s+(\S+)\s+%\s+difference:\s*(\S+)\s+C\s+(\S+)\s+%",
    re.IGNORECASE,
)
WATER_RE = re.compile(
    r"Water\s+#1:\s*(\S+)\s+C\s+#2:\s*(\S+)\s+C\s+difference:\s*(\S+)\s+C",
    re.IGNORECASE,
)


# Any other sensor: "Name: value unit" pairs, one per line or separated by ";", "|", tab or ", ".
# Examples: "TDS: 420 ppm", "Float switch: 1", "Soil moisture = 35 %", "pH: 6.8; EC: 1.2 mS/cm".
CUSTOM_PREFIX = 'x_'
CUSTOM_SENSOR_LIMIT = 24
CUSTOM_SPLIT_RE = re.compile(r'\s*(?:;|\||\t|,\s)\s*')
CUSTOM_PAIR_RE = re.compile(
    r'^(?P<name>[^\W\d_][\w .#()/-]{0,29}?)\s*[:=]\s*'
    r'(?P<value>[-+]?\d+(?:[.,]\d+)?|nan|on|off|high|low|true|false)'
    r'(?:\s*(?P<unit>[^\d\s,;|.:+-][^,;|]{0,9}?))?\s*$',
    re.IGNORECASE,
)
SWITCH_WORDS = {'on': 1.0, 'high': 1.0, 'true': 1.0, 'off': 0.0, 'low': 0.0, 'false': 0.0}
CELSIUS = {'c', '°c', '*c', 'degc', 'ºc'}


def custom_key(name: str) -> str:
    """Database key for a sensor name: keeps letters (also Cyrillic) and digits, max 24 characters."""
    slug = re.sub(r'\W+', '_', name.strip()).strip('_')
    return CUSTOM_PREFIX + slug[:24 - len(CUSTOM_PREFIX)] if slug else ''


def parse_custom(line: str) -> list[tuple[str, str, float | None, str]]:
    """Return (key, name, value, unit) for every "Name: value unit" pair in a line."""
    found = []
    for part in CUSTOM_SPLIT_RE.split(line.strip()):
        match = CUSTOM_PAIR_RE.match(part)
        if not match:
            continue
        name = re.sub(r'\s+', ' ', match['name']).strip()
        key = custom_key(name)
        raw = match['value'].lower()
        value = SWITCH_WORDS.get(raw)
        if value is None and raw != 'nan':
            value = number(raw.replace(',', '.'))
        unit = (match['unit'] or '').strip()
        if unit.lower() in CELSIUS:
            unit = '°C'
        if key:
            found.append((key, name, value, unit))
    return found


def number(value: str) -> float | None:
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


class SensorReader:
    def __init__(self, recorder=None) -> None:
        self.recorder = recorder
        self.lock = threading.RLock()
        self.control_lock = threading.RLock()
        self.serial_connection = None
        self.reader_thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.state = self._empty_state()
        self.serial_output = ''
        self.pending_line = ''
        self.owner = None
        self.serial_owner = None

    def feed(self, text: str) -> None:
        """Handle raw serial text from USB (local) or from the browser (online)."""
        if not text:
            return
        self.capture_serial(text)
        lines = []
        with self.lock:
            self.pending_line += text
            while '\n' in self.pending_line:
                line, self.pending_line = self.pending_line.split('\n', 1)
                lines.append(line.strip())
            # Bound incomplete/malformed lines without losing raw monitor output.
            if len(self.pending_line) > 16384:
                self.pending_line = ''
        for line in lines:
            if line:
                if not self._parse_boot_line(line):
                    self._parse_line(line)

    def capture_serial(self, text: str) -> None:
        with self.lock:
            self.serial_output = (self.serial_output + text)[-SERIAL_BUFFER_LIMIT:]

    def serial_snapshot(self, account_id=None) -> dict:
        with self.lock:
            if account_id is not None and (not self.serial_owner or self.serial_owner['id'] != account_id):
                return {'output': '', 'connected': False, 'port': None,
                        'baudRate': BAUD_RATE, 'limit': SERIAL_BUFFER_LIMIT,
                        'message': 'No Arduino connected for this user.'}
            return {'output': self.serial_output, 'connected': self.state['connected'],
                    'port': self.state['port'], 'baudRate': self.state['baudRate'],
                    'limit': SERIAL_BUFFER_LIMIT, 'message': self.state['message']}

    def clear_serial(self) -> None:
        with self.lock:
            self.serial_output = ''

    @staticmethod
    def _empty_state() -> dict:
        return {
            "connected": False,
            "port": None,
            "baudRate": BAUD_RATE,
            "message": "Connect the Arduino to begin.",
            "updatedAt": None,
            "airUpdatedAt": None,
            "waterUpdatedAt": None,
            "air1": {"temperature": None, "humidity": None},
            "air2": {"temperature": None, "humidity": None},
            "water1": {"temperature": None},
            "water2": {"temperature": None},
            "airDifference": {"temperature": None, "humidity": None},
            "waterDifference": None,
            "sensors": {},
        }

    def snapshot(self) -> dict:
        with self.lock:
            state = json.loads(json.dumps(self.state))
        # Lets the page judge reading age with the server's clock, not the visitor's.
        state['serverTime'] = time.time()
        if self.recorder:
            state['recording'] = self.recorder.status()
        return state

    def connect(self, port: str, baud_rate: int = BAUD_RATE, owner=None) -> tuple[bool, str]:
        if type(baud_rate) is not int or baud_rate not in BAUD_RATES:
            return False, 'Choose a supported baud rate.'
        if serial is None:
            return False, "Python serial support is missing. Run the setup file again."
        self.disconnect()
        try:
            connection = serial.Serial(port, baud_rate, timeout=0.2)
        except Exception as exc:  # Serial errors vary across operating systems.
            return False, f"Could not connect: {exc}"

        with self.lock:
            self.owner = dict(owner) if owner else None
            self.serial_owner = dict(owner) if owner else None
            self.serial_output = ''
            self.serial_connection = connection
            self.stop_event.clear()
            self.state = self._empty_state()
            self.state.update(
                connected=True,
                port=port,
                baudRate=baud_rate,
                message="Arduino connected. Sensors offline: no sensor readings yet.",
            )
        self.reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self.reader_thread.start()
        return True, "Arduino connected. Sensors offline: no sensor readings yet."

    def disconnect(self) -> None:
        self.stop_event.set()
        with self.lock:
            connection = self.serial_connection
            self.serial_connection = None
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
        if self.reader_thread and self.reader_thread is not threading.current_thread():
            self.reader_thread.join()
        with self.lock:
            self.owner = None
            self.serial_owner = None
            self.serial_output = ''
            self.state = self._empty_state()
            self.state["connected"] = False
            self.state["port"] = None
            self.state["message"] = "Disconnected. Connect the Arduino to begin."

    def _read_loop(self) -> None:
        with self.lock:
            self.pending_line = ''
        while not self.stop_event.is_set():
            with self.lock:
                connection = self.serial_connection
            if connection is None:
                break
            try:
                chunk = connection.readline(4096).decode("utf-8", errors="replace")
            except Exception:
                with self.lock:
                    self.state["connected"] = False
                    self.state["message"] = "Connection lost. Check the USB cable and reconnect."
                    self.serial_connection = None
                try:
                    connection.close()
                except Exception:
                    pass
                break
            if chunk:
                self.feed(chunk)

    def _parse_boot_line(self, line: str) -> bool:
        """Handle ESP32 start-up text; True means the line was boot output (never sensor data)."""
        if not re.match(r"^(ets\s+|rst:|boot:|configsip:|clk_drv:|mode:|load:|entry\s+)", line, re.IGNORECASE):
            return False
        if re.search(r"rst:0x10\s*\(RTCWDT_RTC_RESET\)", line, re.IGNORECASE):
            message = "Sensors offline. ESP32 startup detected (watchdog reset)."
        else:
            message = "Sensors offline. ESP32 startup detected; no sensor readings yet."
        with self.lock:
            # A board restart makes all readings from the previous run stale.
            empty = self._empty_state()
            for key in ('updatedAt', 'airUpdatedAt', 'waterUpdatedAt', 'air1', 'air2',
                        'water1', 'water2', 'airDifference', 'waterDifference', 'sensors'):
                self.state[key] = empty[key]
            self.state["message"] = message
        return True

    def _record(self, timestamp, measurements):
        with self.lock:
            if self.owner:
                self.recorder.record(timestamp, measurements,
                                     school_id=self.owner['school_id'], account_id=self.owner['id'])

    def _parse_custom(self, line: str) -> None:
        pairs = parse_custom(line)
        if not pairs:
            return
        received_at = time.time()
        measurements = []
        with self.lock:
            sensors = self.state.setdefault('sensors', {})
            for key, name, value, unit in pairs:
                if key not in sensors and len(sensors) >= CUSTOM_SENSOR_LIMIT:
                    continue
                sensors[key] = {'name': name, 'value': value, 'unit': unit, 'updatedAt': received_at}
                measurements.append((key, unit[:16] or 'value', value))
            if measurements:
                self.state['updatedAt'] = received_at
                self.state['message'] = 'Live readings'
        if measurements and self.recorder:
            self._record(received_at, measurements)

    def _parse_line(self, line: str) -> None:
        air_match = AIR_RE.search(line)
        water_match = WATER_RE.search(line)
        if not air_match and not water_match:
            self._parse_custom(line)
        if air_match:
            vals = [number(v) for v in air_match.groups()]
            if vals[0] is None or vals[2] is None:
                vals[4] = None
            if vals[1] is None or vals[3] is None:
                vals[5] = None
            received_at = time.time()
            if self.recorder:
                measurements = [('air1', 'temperature', vals[0]), ('air1', 'humidity', vals[1]),
                                ('air2', 'temperature', vals[2]), ('air2', 'humidity', vals[3])]
                if vals[0] is not None and vals[2] is not None:
                    measurements.append(('air_difference', 'temperature', vals[4]))
                if vals[1] is not None and vals[3] is not None:
                    measurements.append(('air_difference', 'humidity', vals[5]))
                self._record(received_at, measurements)
            with self.lock:
                self.state["air1"] = {"temperature": vals[0], "humidity": vals[1]}
                self.state["air2"] = {"temperature": vals[2], "humidity": vals[3]}
                self.state["airDifference"] = {"temperature": vals[4], "humidity": vals[5]}
                self.state["updatedAt"] = received_at
                self.state["airUpdatedAt"] = self.state["updatedAt"]
                self.state["message"] = "Live readings"
        if water_match:
            vals = [number(v) for v in water_match.groups()]
            vals[:2] = [None if v == -127 else v for v in vals[:2]]
            if vals[0] is None or vals[1] is None:
                vals[2] = None
            received_at = time.time()
            if self.recorder:
                self._record(received_at, [('water1', 'temperature', vals[0]),
                    ('water2', 'temperature', vals[1]), ('water_difference', 'temperature', vals[2])])
            with self.lock:
                self.state["water1"] = {"temperature": vals[0]}
                self.state["water2"] = {"temperature": vals[1]}
                self.state["waterDifference"] = vals[2]
                self.state["updatedAt"] = received_at
                self.state["waterUpdatedAt"] = self.state["updatedAt"]
                self.state["message"] = "Live readings"


reader = SensorReader()


class BrowserReader(SensorReader):
    """One account's board, read by that account's browser with Web Serial."""

    def __init__(self, user: dict, recorder=None) -> None:
        super().__init__(recorder)
        self.owner = dict(user)
        self.serial_owner = dict(user)
        self.last_seen = 0.0

    def _expire(self) -> None:
        with self.lock:
            if self.state['connected'] and time.monotonic() - self.last_seen > BROWSER_TIMEOUT_SECONDS:
                self.state['connected'] = False
                self.state['message'] = 'Connection lost. Check the USB cable and reconnect.'

    def snapshot(self) -> dict:
        self._expire()
        return super().snapshot()

    def serial_snapshot(self, account_id=None) -> dict:
        self._expire()
        return super().serial_snapshot(account_id)

    def update(self, payload: dict) -> None:
        """Apply one batch from the browser: connect/disconnect events and raw text."""
        text = payload.get('text', '')
        if not isinstance(text, str) or len(text) > BROWSER_TEXT_LIMIT:
            raise ValueError('Invalid serial text.')
        baud_rate = payload.get('baudRate', BAUD_RATE)
        if type(baud_rate) is not int or baud_rate not in BAUD_RATES:
            raise ValueError('Invalid baud rate.')
        port = str(payload.get('port') or 'USB')[:100]
        connected = payload.get('connected') is True
        with self.lock:
            self.last_seen = time.monotonic()
            if payload.get('reset') is True:
                self.serial_output = ''
                self.pending_line = ''
                self.state = self._empty_state()
                self.state.update(connected=True, port=port, baudRate=baud_rate,
                                  message='Arduino connected. Sensors offline: no sensor readings yet.')
            elif connected and not self.state['connected']:
                # A late batch after a timeout: the browser is still reading.
                self.state.update(connected=True, port=port, baudRate=baud_rate, message='Live readings')
        if connected and text:
            self.feed(text)
        if not connected:
            with self.lock:
                self.pending_line = ''
                self.state = self._empty_state()
                self.state['message'] = ('Connection lost. Check the USB cable and reconnect.'
                                         if payload.get('lost') is True
                                         else 'Disconnected. Connect the Arduino to begin.')


class BrowserReaders:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.readers: dict[int, BrowserReader] = {}
        self.recorder = None

    def for_user(self, user: dict) -> BrowserReader:
        with self.lock:
            current = self.readers.get(user['id'])
            if current is None:
                current = self.readers[user['id']] = BrowserReader(user, self.recorder)
        with current.lock:
            # School changes apply to the next readings, like a new sign-in locally.
            current.owner = dict(user)
        return current

    def find(self, account_id: int) -> BrowserReader | None:
        with self.lock:
            return self.readers.get(account_id)

    def pause(self, account_id: int) -> None:
        current = self.find(account_id)
        if current:
            with current.lock:
                current.owner = None


browser_readers = BrowserReaders()


def offline_serial_snapshot() -> dict:
    return {'output': '', 'connected': False, 'port': None, 'baudRate': BAUD_RATE,
            'limit': SERIAL_BUFFER_LIMIT, 'message': 'No Arduino connected for this user.'}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_ROOT), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        super().end_headers()

    def _token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie', ''))
            return cookie['session'].value if 'session' in cookie else ''
        except Exception:
            return ''

    def _user(self):
        try:
            return accounts.current(self._token())
        except AccountError:
            raise
        except Exception:
            raise AccountError('Database unavailable. Start MySQL and run database setup if needed.', 503)

    def _redirect(self, location):
        self.send_response(303)
        self.send_header('Location', location)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, format, *args):
        # Keep the launch window quiet and simple for non-technical users.
        pass

    def do_GET(self):
        if not host_allowed(self.headers.get('Host')):
            return self._json({'error': 'Invalid local host.'}, 403)
        try:
            return self._get()
        except AccountError as exc:
            return self._json({'error': str(exc)}, exc.status)
        except Exception:
            return self._json({'error': 'Database unavailable. Start MySQL and run database setup if needed.'}, 503)

    def _get(self):
        path = urlparse(self.path).path
        if path == '/api/auth/status':
            return self._json(accounts.status())
        if path == '/api/auth/usernames':
            return self._json({'accounts': accounts.login_choices()})
        if path == '/api/auth/me':
            return self._json({'user': self._user()})
        if path == '/api/schools':
            if not self._user() and not accounts.status()['setup_required']:
                return self._json({'error': 'Please sign in.'}, 401)
            return self._json({'schools': accounts.schools()})
        if path in ('/', '/index.html', '/accounts.html', '/create-account.html') or path.startswith('/api/'):
            user = self._user()
            if not user:
                if path.startswith('/api/'):
                    return self._json({'error': 'Please sign in.'}, 401)
                return self._redirect('/login.html')
            if path in ('/accounts.html', '/create-account.html', '/api/accounts', '/api/serial') and user['role'] != 'admin':
                return self._json({'error': 'Administrator access required.'}, 403)
        if path == '/api/accounts':
            return self._json({'accounts': accounts.list(actor_id=user['id']),
                               'passwordsViewable': not ONLINE})
        if path == '/api/history':
            query = parse_qs(urlparse(self.path).query)
            hours = query.get('hours', ['24'])[0]
            source = query.get('source', ['recorded'])[0]
            if hours not in ('1', '6', '24', '168', 'all') or source not in ('recorded', 'sample'):
                return self._json({'error': 'Invalid history range or source.'}, 400)
            bounds = {}
            if 'start' in query or 'end' in query:
                try:
                    bounds = {'start': int(query.get('start', [''])[0]),
                              'end': int(query.get('end', [''])[0])}
                except ValueError:
                    return self._json({'error': 'Invalid history date.'}, 400)
            try:
                result = history(sample=source == 'sample', hours=None if hours == 'all' else int(hours),
                                 school_id=user['school_id'], **bounds)
            except ValueError:
                return self._json({'error': 'Invalid history date.'}, 400)
            # The graph's time axis ends at the server's "now", not this computer's clock.
            return self._json({**result, 'serverTime': time.time() * 1000})
        if path == "/api/state":
            if ONLINE:
                return self._json(browser_readers.for_user(user).snapshot())
            return self._json(reader.snapshot())
        if path == '/api/serial':
            query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            choices = accounts.monitor_choices()
            account_id = None
            if 'account_id' in query:
                try:
                    account_id = int(query['account_id'][0])
                except ValueError:
                    raise AccountError('Choose a user.')
                if not any(choice['id'] == account_id for choice in choices):
                    raise AccountError('User not found.', 404)
            if ONLINE:
                target = browser_readers.find(user['id'] if account_id is None else account_id)
                snapshot = target.serial_snapshot() if target else offline_serial_snapshot()
                return self._json({**snapshot, 'accounts': choices})
            return self._json({**reader.serial_snapshot(account_id), 'accounts': choices})
        if path == "/api/ports":
            if ONLINE:
                return self._json({'ports': [], 'error': 'This server reads the Arduino in your browser.'})
            if list_ports is None:
                return self._json({"ports": [], "error": "Python serial support is missing."})
            ports = [{"device": p.device, "name": p.description or p.device} for p in list_ports.comports()]
            return self._json({"ports": ports})
        name = 'index.html' if path == '/' else path.removeprefix('/')
        if name in PAGES:
            body = render_page(name)
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if name not in ASSETS:
            return self._json({'error': 'Not found'}, 404)
        return super().do_GET()

    def do_HEAD(self):
        self.send_response(405)
        self.send_header('Allow', 'GET, POST')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_POST(self):
        # A custom header prevents cross-site form posts to the local server.
        origin = self.headers.get('Origin')
        host = self.headers.get('Host')
        if not host_allowed(host):
            return self._json({'error': 'Invalid local host.'}, 403)
        expected = expected_origin(host)
        if (origin and origin.lower() != expected) or self.headers.get('X-Requested-With') != 'SensorViewer':
            return self._json({'error': 'Reload this page and try again.'}, 403)
        try:
            # Locally all POSTs share one USB board; online every account has its own reader.
            with (contextlib.nullcontext() if ONLINE else reader.control_lock):
                return self._post()
        except AccountError as exc:
            return self._json({'error': str(exc)}, exc.status)
        except (ValueError, TypeError, json.JSONDecodeError):
            return self._json({'error': 'Invalid request.'}, 400)
        except Exception as exc:
            import pymysql
            if isinstance(exc, pymysql.IntegrityError):
                return self._json({'error': 'That username is already in use, or the school does not exist.'}, 409)
            return self._json({'error': 'Database unavailable. Start MySQL and run database setup if needed.'}, 503)

    def _payload(self, limit=16384):
        size = int(self.headers.get('Content-Length', '0'))
        if size < 0 or size > limit:
            raise AccountError('Request is too large.', 413)
        payload = json.loads(self.rfile.read(size) or b'{}')
        if not isinstance(payload, dict):
            raise AccountError('Invalid request.')
        return payload

    def _post(self):
        path = urlparse(self.path).path
        if path == '/api/auth/setup':
            accounts.create(self._payload(), bootstrap=True)
            return self._json({'ok': True})
        if path == '/api/auth/login':
            user, token = accounts.login(self._payload())
            accounts.logout(self._token())
            if not ONLINE:
                with reader.lock:
                    reader.owner = dict(user)
            return self._json({'user': user}, cookie=f'session={token}; {COOKIE_FLAGS}; Max-Age={SESSION_SECONDS}')
        if path == '/api/auth/logout':
            user = self._user()
            if ONLINE:
                if user:
                    browser_readers.pause(user['id'])
            else:
                with reader.lock:
                    if user and reader.owner and reader.owner['id'] == user['id']:
                        reader.owner = None
            accounts.logout(self._token())
            return self._json({'ok': True}, cookie=f'session=; {COOKIE_FLAGS}; Max-Age=0')
        user = self._user()
        if not user:
            return self._json({'error': 'Please sign in.'}, 401)
        if path in ('/api/accounts/create', '/api/accounts/update'):
            if user['role'] != 'admin':
                return self._json({'error': 'Administrator access required.'}, 403)
            payload = self._payload()
            if path.endswith('/create'):
                accounts.create(payload, actor_id=user['id'])
            else:
                accounts.update(payload, actor_id=user['id'])
            return self._json({'ok': True})
        if path == '/api/auth/password':
            raise AccountError('Passwords are managed by an administrator.', 403)
        if path == '/api/browser-serial':
            if not ONLINE:
                return self._json({'error': 'Not found'}, 404)
            payload = self._payload(BROWSER_TEXT_LIMIT * 6 + 1024)
            current = browser_readers.for_user(user)
            # Online every user may pick the speed: school sketches do not all use 115200.
            current.update(payload)
            return self._json({'ok': True})
        if ONLINE and path in ('/api/auto-connect', '/api/connect', '/api/disconnect'):
            return self._json({'error': 'This server reads the Arduino in your browser.'}, 400)
        if path == '/api/auto-connect':
            # All POSTs hold control_lock, so multiple tabs cannot reopen/reset a board.
            if reader.snapshot()['connected']:
                with reader.lock:
                    if reader.owner is None:
                        reader.owner = dict(user)
                return self._json({'ok': True, 'connected': True})
            ports = automatic_ports()
            if len(ports) != 1:
                return self._json({'ok': False, 'connected': False, 'choosePort': len(ports) > 1})
            ok, message = reader.connect(ports[0], BAUD_RATE, owner=user)
            return self._json({'ok': ok, 'connected': ok, 'message': message}, 200 if ok else 400)
        if path == '/api/serial/clear':
            if user['role'] != 'admin':
                return self._json({'error': 'Administrator access required.'}, 403)
            payload = self._payload()
            account_id = payload.get('account_id')
            if ONLINE:
                if account_id is not None and type(account_id) is not int:
                    raise AccountError('No Arduino connected for this user.', 409)
                target = browser_readers.find(user['id'] if account_id is None else account_id)
                if target is None:
                    raise AccountError('No Arduino connected for this user.', 409)
                target.clear_serial()
                return self._json({'ok': True})
            with reader.lock:
                if account_id is not None and (type(account_id) is not int or not reader.serial_owner or reader.serial_owner['id'] != account_id):
                    raise AccountError('No Arduino connected for this user.', 409)
                reader.clear_serial()
            return self._json({'ok': True})
        if path == "/api/disconnect":
            reader.disconnect()
            return self._json({"ok": True})
        if path == "/api/connect":
            try:
                payload = self._payload()
                port = str(payload.get("port", "")).strip()
                baud_rate = payload.get('baudRate', BAUD_RATE)
                if user['role'] != 'admin' and (type(baud_rate) is not int or baud_rate != BAUD_RATE):
                    return self._json({'error': 'Only administrators can change the baud rate.'}, 403)
            except (ValueError, json.JSONDecodeError):
                return self._json({"ok": False, "message": "Choose an Arduino port first."}, 400)
            if not port:
                return self._json({"ok": False, "message": "Choose an Arduino port first."}, 400)
            ok, message = reader.connect(port, baud_rate, owner=user)
            return self._json({"ok": ok, "message": message}, 200 if ok else 400)
        return self._json({"error": "Not found"}, 404)

    def _json(self, payload: dict, status: int = 200, cookie=None):
        body = json.dumps(payload, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    if serial is None and not ONLINE:
        print("Missing setup. Run install.bat (Windows) or install.command (Mac/Linux) first.")
        return
    # Online mode still listens only on this computer; Nginx forwards HTTPS traffic to it.
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    recorder = Recorder()
    reader.recorder = recorder
    browser_readers.recorder = recorder
    recorder.start()
    if ONLINE:
        print(f"Arduino Sensor Viewer (online mode) is listening on 127.0.0.1:{PORT} for: "
              + (', '.join(PUBLIC_HOSTS) or 'no public host names (set SENSOR_VIEWER_HOSTS)'), flush=True)
    else:
        print(f"Arduino Sensor Viewer is ready: http://127.0.0.1:{PORT}")
        print("Keep this window open while using the page. Press Ctrl+C to stop.")
        threading.Timer(0.8, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        reader.disconnect()
        recorder.close()
        server.server_close()


if __name__ == "__main__":
    main()
