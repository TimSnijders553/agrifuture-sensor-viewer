"""Create the local database and a restricted application account."""
import argparse
import getpass
import json
import secrets

import pymysql
from database import CONFIG, initialize_schema, connect


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--empty-password', action='store_true', help='Use the default XAMPP root password (empty)')
    args = parser.parse_args()
    config = json.loads(CONFIG.read_text(encoding='utf-8')) if CONFIG.exists() else None
    password = '' if args.empty_password else getpass.getpass('Local MySQL root password (Enter if empty): ')
    app_password = secrets.token_urlsafe(32) if config is None else config['password']
    app_user = 'esp32_recorder' if config is None else config['user']
    connection = pymysql.connect(host='127.0.0.1', port=int(config.get('port', 3306)) if config else 3306,
                                 user='root', password=password, autocommit=True)
    try:
        with connection.cursor() as cursor:
            cursor.execute('CREATE DATABASE IF NOT EXISTS esp32_sensors CHARACTER SET utf8mb4')
            cursor.execute('USE esp32_sensors')
            initialize_schema(cursor)
            if config is None:
                cursor.execute('CREATE USER %s@\'localhost\' IDENTIFIED BY %s', (app_user, app_password))
            for table in ('readings', 'sample_readings', 'schools', 'accounts'):
                cursor.execute(f'GRANT SELECT, INSERT, UPDATE ON esp32_sensors.{table} TO %s@\'localhost\'', (app_user,))
        if config is None:
            CONFIG.parent.mkdir(exist_ok=True)
            CONFIG.write_text(json.dumps({'user': app_user, 'password': app_password, 'port': 3306}, indent=2), encoding='utf-8')
    finally:
        connection.close()
    with connect(json.loads(CONFIG.read_text(encoding='utf-8'))) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SELECT id FROM readings LIMIT 1')
    print('Database esp32_sensors ready: readings, schools, and accounts. Application connection verified.')


if __name__ == '__main__':
    main()
