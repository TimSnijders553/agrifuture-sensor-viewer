"""Add repeatable synthetic history to a separate sample table. No real readings change."""
import json
import math
import uuid
from datetime import datetime, timedelta, timezone
from database import CONFIG, SERIES, connect


def sample_rows(now=None):
    end = (now or datetime.now(timezone.utc)).replace(second=0, microsecond=0, tzinfo=None)
    for minute in range(1441):
        stamp = end - timedelta(minutes=1440 - minute)
        wave = math.sin(minute / 100)
        values = [23 + wave, 52 + 5 * wave, 22.4 + .8 * wave, 55 + 4 * wave,
                  20 + .5 * wave, 19.7 + .4 * wave]
        values += [values[0] - values[2], values[1] - values[3], values[4] - values[5]]
        for (sensor, metric), value in zip(SERIES, values):
            key = str(uuid.uuid5(uuid.NAMESPACE_URL, f'sample/{stamp}/{sensor}/{metric}'))
            yield key, stamp, sensor, metric, value


def main():
    connection = connect(json.loads(CONFIG.read_text(encoding='utf-8')))
    try:
        with connection.cursor() as cursor:
            cursor.executemany('INSERT INTO sample_readings (id, recorded_at, sensor, measurement, value) '
                               'VALUES (%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE id=VALUES(id)', list(sample_rows()))
        connection.commit()
    finally:
        connection.close()
    print('Added 24 hours of sample history. Choose Sample data in the graphs section.')


if __name__ == '__main__':
    main()
