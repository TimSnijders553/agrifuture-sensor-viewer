"""Local MySQL storage with a durable, retryable queue of valid measurements."""
import json
import math
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / 'data' / 'database.json'
SCHEMA = """CREATE TABLE IF NOT EXISTS readings (
    id CHAR(36) PRIMARY KEY,
    recorded_at DATETIME(6) NOT NULL COMMENT 'UTC reception time',
    sensor VARCHAR(24) NOT NULL,
    measurement VARCHAR(16) NOT NULL,
    value DOUBLE NOT NULL,
    INDEX sensor_history (sensor, measurement, recorded_at),
    INDEX recorded_history (recorded_at)
) ENGINE=InnoDB"""

ACCOUNT_SCHEMAS = (
    """CREATE TABLE IF NOT EXISTS schools (
        id INT UNSIGNED PRIMARY KEY,
        name VARCHAR(100) NOT NULL
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS accounts (
        id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
        username VARCHAR(100) NOT NULL UNIQUE,
        school_id INT UNSIGNED NOT NULL,
        role ENUM('admin', 'user') NOT NULL DEFAULT 'user',
        password_hash VARCHAR(255) NULL,
        CONSTRAINT account_school FOREIGN KEY (school_id) REFERENCES schools(id)
    ) ENGINE=InnoDB""",
)


def initialize_schema(cursor):
    """Apply additive schema changes without replacing readings or school names."""
    cursor.execute(SCHEMA)
    cursor.execute(SCHEMA.replace('readings (', 'sample_readings (', 1))
    for column, definition in (('school_id', 'INT UNSIGNED NULL'), ('account_id', 'BIGINT UNSIGNED NULL')):
        cursor.execute(f"SHOW COLUMNS FROM readings LIKE '{column}'")
        if not cursor.fetchone():
            cursor.execute(f'ALTER TABLE readings ADD COLUMN {column} {definition}')
    cursor.execute("SHOW INDEX FROM readings WHERE Key_name='school_history'")
    if not cursor.fetchone():
        cursor.execute('ALTER TABLE readings ADD INDEX school_history (school_id, recorded_at)')
    cursor.execute("SHOW INDEX FROM readings WHERE Key_name='school_graph_history'")
    if not cursor.fetchone():
        cursor.execute('ALTER TABLE readings ADD INDEX school_graph_history '
                       '(school_id, recorded_at, sensor, measurement, value)')
    for statement in ACCOUNT_SCHEMAS:
        cursor.execute(statement)
    cursor.execute("SHOW COLUMNS FROM accounts LIKE 'password_hash'")
    if not cursor.fetchone():
        cursor.execute('ALTER TABLE accounts ADD COLUMN password_hash VARCHAR(255) NULL')
    cursor.execute("SHOW COLUMNS FROM accounts LIKE 'shared_password'")
    if not cursor.fetchone():
        cursor.execute('ALTER TABLE accounts ADD COLUMN shared_password VARCHAR(128) NULL')
    cursor.executemany(
        'INSERT INTO schools (id, name) VALUES (%s, %s) '
        'ON DUPLICATE KEY UPDATE id=VALUES(id)',
        [(4, 'Admin school'), (1, 'Sandanski'), (2, 'Knezha'), (3, 'Sadovo')],
    )
    # School 3 moved from Plovdiv to Sadovo; rename it only if nobody renamed it since.
    cursor.execute("UPDATE schools SET name='Sadovo' WHERE id=3 AND name='Plovdiv'")


def connect(config):
    import pymysql
    return pymysql.connect(host='127.0.0.1', port=int(config.get('port', 3306)),
                           user=config['user'], password=config['password'],
                           database='esp32_sensors', charset='utf8mb4',
                           connect_timeout=3, read_timeout=config.get('read_timeout', 5), write_timeout=5,
                           autocommit=False)


CUSTOM_PREFIX = 'x_'  # Sensors sent as "Name: value unit" lines (see server.parse_custom).
CUSTOM_SERIES_LIMIT = 40

SERIES = [('air1', 'temperature'), ('air1', 'humidity'),
          ('air2', 'temperature'), ('air2', 'humidity'),
          ('water1', 'temperature'), ('water2', 'temperature'),
          ('air_difference', 'temperature'), ('air_difference', 'humidity'),
          ('water_difference', 'temperature')]


def history(sample=False, hours=24, school_id=None, start=None, end=None):
    """Return up to 600 time buckets per series, with UTC timestamps."""
    if hours is not None and (type(hours) is not int or hours not in (1, 6, 24, 168)):
        raise ValueError('Invalid history range.')
    if not sample and (type(school_id) is not int or school_id <= 0):
        raise ValueError('A school is required for recorded history.')
    selected_day = start is not None or end is not None
    if selected_day:
        if (type(start) is not int or type(end) is not int
                or not 0 <= start < end <= 253402300799
                or not 0 < end - start <= 90000):
            raise ValueError('Invalid history date.')
        start_date = datetime.fromtimestamp(start, timezone.utc).replace(tzinfo=None)
        end_date = datetime.fromtimestamp(end, timezone.utc).replace(tzinfo=None)
    config = json.loads(CONFIG.read_text(encoding='utf-8'))
    # Multi-day, two-second history can exceed the short live-recording timeout.
    config['read_timeout'] = 60
    connection = connect(config)
    table = 'sample_readings' if sample else 'readings'
    bucket = max(1, math.ceil(hours * 3600 / 600)) if hours is not None else 1
    range_start = None
    if selected_day:
        bucket = max(1, math.ceil((end - start) / 600))
        range_start = start * 1000
    try:
        with connection.cursor() as cursor:
            if hours is None and not selected_day:
                cursor.execute(
                    f'SELECT TIMESTAMPDIFF(MICROSECOND, MIN(recorded_at), UTC_TIMESTAMP()) / 1000000, '
                    f'TIMESTAMPDIFF(MICROSECOND, "1970-01-01", MIN(recorded_at)) / 1000000 '
                    f'FROM {table} WHERE recorded_at <= UTC_TIMESTAMP() '
                    + ('' if sample else 'AND school_id = %s'),
                    () if sample else (school_id,))
                age, first_stamp = cursor.fetchone()
                if first_stamp is not None:
                    bucket = max(1, math.ceil(float(age) / 600))
                    range_start = math.floor(float(first_stamp) / bucket) * bucket * 1000
            cursor.execute(
                f'SELECT sensor, measurement, '
                f'FLOOR(TIMESTAMPDIFF(MICROSECOND, "1970-01-01", recorded_at) / 1000000 / %s) * %s AS stamp, '
                f'AVG(value) FROM {table} '
                'WHERE recorded_at <= UTC_TIMESTAMP() '
                + ('AND recorded_at >= %s AND recorded_at < %s ' if selected_day else
                   '' if hours is None else 'AND recorded_at >= UTC_TIMESTAMP() - INTERVAL %s HOUR ')
                + ('' if sample else 'AND school_id = %s ') +
                'GROUP BY sensor, measurement, stamp ORDER BY stamp', (bucket, bucket) +
                ((start_date, end_date) if selected_day else () if hours is None else (hours,)) +
                (() if sample else (school_id,)))
            rows = cursor.fetchall()
    finally:
        connection.close()
    series = [{'sensor': sensor, 'measurement': metric, 'points': []} for sensor, metric in SERIES]
    lookup = {(s['sensor'], s['measurement']): s['points'] for s in series}
    custom = []
    for sensor, metric, stamp, value in rows:
        if (sensor, metric) not in lookup and sensor.startswith(CUSTOM_PREFIX) and len(custom) < CUSTOM_SERIES_LIMIT:
            # Sensors other than the fixed air/water ones: one graph per sensor and unit.
            entry = {'sensor': sensor, 'measurement': metric, 'custom': True,
                     'name': sensor[len(CUSTOM_PREFIX):].replace('_', ' '),
                     'unit': '' if metric == 'value' else metric, 'points': []}
            custom.append(entry)
            lookup[sensor, metric] = entry['points']
        if (sensor, metric) in lookup and math.isfinite(value):
            lookup[sensor, metric].append([max(float(stamp) * 1000, range_start or 0), float(value)])
    series += sorted(custom, key=lambda entry: (entry['name'].lower(), entry['measurement']))
    return {'source': 'sample' if sample else 'recorded', 'series': series,
            'bucketSeconds': bucket, 'rangeStart': range_start,
            'rangeEnd': end * 1000 if selected_day else None}


class Recorder:
    def __init__(self, directory=None):
        directory = Path(directory) if directory else ROOT / 'data'
        directory.mkdir(exist_ok=True, parents=True)
        self.lock = threading.RLock()
        self.queue = sqlite3.connect(directory / 'pending.sqlite3', check_same_thread=False)
        self.queue.execute('PRAGMA synchronous=FULL')
        self.queue.execute('CREATE TABLE IF NOT EXISTS pending (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        self.queue.commit()
        self.message = 'Database not configured. Valid readings are saved locally for retry.'
        self.stop = threading.Event()
        self.thread = None

    def record(self, timestamp, measurements, school_id=None, account_id=None):
        if any(type(value) is not int or value <= 0 for value in (school_id, account_id)):
            return
        recorded = datetime.fromtimestamp(timestamp, timezone.utc).replace(tzinfo=None).isoformat(' ', timespec='microseconds')
        rows = [(str(uuid.uuid4()), recorded, sensor, metric, value, school_id, account_id)
                for sensor, metric, value in measurements
                if value is not None and math.isfinite(value)]
        with self.lock:
            self.queue.executemany('INSERT INTO pending VALUES (?, ?)',
                                   [(row[0], json.dumps(row)) for row in rows])
            self.queue.commit()

    def status(self):
        with self.lock:
            pending = self.queue.execute('SELECT COUNT(*) FROM pending').fetchone()[0]
            return {'message': self.message, 'pending': pending}

    def flush(self, config):
        with self.lock:
            batch = self.queue.execute('SELECT id, payload FROM pending ORDER BY rowid LIMIT 500').fetchall()
        connection = connect(config)
        try:
            with connection.cursor() as cursor:
                if batch:
                    # Stable IDs make retries safe even if a commit acknowledgement is lost.
                    cursor.executemany('INSERT INTO readings (id, recorded_at, sensor, measurement, value, school_id, account_id) '
                                       'VALUES (%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE id=VALUES(id)',
                                       [json.loads(payload) if len(json.loads(payload)) == 7 else json.loads(payload) + [None, None] for _, payload in batch])
            connection.commit()
        finally:
            connection.close()
        with self.lock:
            self.queue.executemany('DELETE FROM pending WHERE id=?', [(key,) for key, _ in batch])
            self.queue.commit()
            self.message = 'Database connected. Valid readings are being recorded.'
        return len(batch)

    def _run(self):
        while not self.stop.is_set():
            try:
                config = json.loads(CONFIG.read_text(encoding='utf-8'))
                count = self.flush(config)
            except Exception:
                with self.lock:
                    self.message = 'Database unavailable. Valid readings are saved locally for retry.'
                count = 0
            self.stop.wait(0.1 if count == 500 else 2)

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join()
        with self.lock:
            self.queue.close()
