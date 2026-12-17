"""Add three days of Arduino-style mock history to School 1 only.

Mock rows have no account_id; deterministic UUIDs make overlapping reruns safe.
Each UTC day simulates a fresh sketch start with a repeatable random seed.
"""
import json
import random
import uuid
from datetime import datetime, timedelta, timezone

from database import CONFIG, SERIES, connect

NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, 'arduino-viewer/school-1/mock-lesson-6b/v1')


def mock_rows(end):
    start = end - timedelta(days=3)
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day < end:
        rng = random.Random(day.isoformat())
        values = [22.5, 55.0, 23.0, 57.0, 20.0, 20.5]
        bounds = [(18, 30), (35, 80), (18, 30), (35, 80), (15, 28), (15, 28)]
        steps = [10, 30, 10, 30, 5, 5]
        for seconds in range(0, 86400, 2):
            stamp = day + timedelta(seconds=seconds)
            # Match the sketch's random-call order: t1, t2, h1, h2, w1, w2.
            for index in (0, 2, 1, 3, 4, 5):
                low, high = bounds[index]
                values[index] = min(high, max(low, values[index] + rng.randint(-steps[index], steps[index]) / 100))
            if stamp < start:
                continue
            if stamp >= end:
                break
            # Match Serial.print precision, including separately rounded differences.
            printed = [float(f'{v:.{precision}f}') for v, precision in zip(values, (1, 0, 1, 0, 1, 1))]
            printed += [float(f'{values[0] - values[2]:.1f}'),
                        float(f'{values[1] - values[3]:.0f}'),
                        float(f'{values[4] - values[5]:.2f}')]
            for (sensor, metric), value in zip(SERIES, printed):
                identifier = str(uuid.uuid5(NAMESPACE, f'{stamp.isoformat()}/{sensor}/{metric}'))
                yield identifier, stamp.replace(tzinfo=None), sensor, metric, value, 1, None
        day += timedelta(days=1)


def main():
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    connection = connect(json.loads(CONFIG.read_text(encoding='utf-8')))
    count = 0
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT id FROM schools WHERE id=1')
            if not cursor.fetchone():
                raise RuntimeError('School 1 does not exist. Run database setup first.')
            cursor.execute('SELECT school_id, COUNT(*) FROM readings WHERE school_id<>1 OR school_id IS NULL GROUP BY school_id')
            other_schools = cursor.fetchall()
            batch = []
            for row in mock_rows(end):
                batch.append(row)
                if len(batch) == 1800:
                    count += insert_batch(cursor, batch)
                    batch.clear()
            if batch:
                count += insert_batch(cursor, batch)
            cursor.execute('SELECT school_id, COUNT(*) FROM readings WHERE school_id<>1 OR school_id IS NULL GROUP BY school_id')
            if cursor.fetchall() != other_schools:
                raise RuntimeError('Other school counts changed during seeding; rolling back.')
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    print(f'Added {count:,} mock measurements for School 1 only.')
    print(f'UTC period: {end - timedelta(days=3)} to {end} (end exclusive).')
    print('Sign into School 1, choose Recorded data and 7 days, then Refresh graphs.')


def insert_batch(cursor, rows):
    return cursor.executemany(
        'INSERT INTO readings (id, recorded_at, sensor, measurement, value, school_id, account_id) '
        'VALUES (%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE id=VALUES(id)', rows)


if __name__ == '__main__':
    main()
