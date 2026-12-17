import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from database import Recorder
from server import SensorReader


class RecordingTests(unittest.TestCase):
    def setUp(self):
        directory = Path(__file__).resolve().parent / 'data'
        directory.mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=directory)
        self.recorder = Recorder(self.directory.name)
        self.reader = SensorReader(self.recorder)
        self.reader.owner = {'id': 10, 'school_id': 1}

    def tearDown(self):
        self.recorder.close()
        self.directory.cleanup()

    def rows(self):
        return [json.loads(row[0]) for row in self.recorder.queue.execute('SELECT payload FROM pending')]

    def test_all_good_values_have_reception_timestamp(self):
        with patch('server.time.time', return_value=1700000000.123456):
            self.reader._parse_line('Air #1: 24.5 C 50 % #2: 23.8 C 55 % difference: 0.7 C -5 %')
            self.reader._parse_line('Water #1: 20.1 C #2: 19.8 C difference: 0.30 C')
        rows = self.rows()
        self.assertEqual(len(rows), 9)
        self.assertEqual(len({row[0] for row in rows}), 9)
        self.assertTrue(all(row[1] == '2023-11-14 22:13:20.123456' for row in rows))

    def test_partial_failures_preserve_good_measurements_only(self):
        self.reader._parse_line('Air #1: nan C 50 % #2: 23.8 C inf % difference: nan C nan %')
        self.reader._parse_line('Water #1: -127 C #2: 19.8 C difference: -146.8 C')
        self.assertEqual([(r[2], r[3], r[4]) for r in self.rows()],
                         [('air1', 'humidity', 50.0), ('air2', 'temperature', 23.8), ('water2', 'temperature', 19.8)])

    def test_school_and_account_stay_with_queued_readings(self):
        self.reader._parse_line('Water #1: 20 C #2: 19 C difference: 1 C')
        self.reader.owner = {'id': 20, 'school_id': 2}
        self.reader._parse_line('Water #1: 22 C #2: 21 C difference: 1 C')
        self.assertEqual([r[5:] for r in self.rows()], [[1, 10]] * 3 + [[2, 20]] * 3)
        connection = __import__('unittest.mock', fromlist=['MagicMock']).MagicMock()
        with patch('database.connect', return_value=connection):
            self.recorder.flush({})
        rows = connection.cursor.return_value.__enter__.return_value.executemany.call_args.args[1]
        self.assertEqual([r[5:] for r in rows], [[1, 10]] * 3 + [[2, 20]] * 3)

    def test_no_recording_without_account(self):
        self.reader.owner = None
        self.reader._parse_line('Water #1: 20 C #2: 19 C difference: 1 C')
        self.assertEqual(self.rows(), [])

    def test_no_error_or_startup_records(self):
        for line in ['rst:0x10 (RTCWDT_RTC_RESET)',
                     'Air #1: nan C nan % #2: nan C nan % difference: nan C nan %',
                     'Water #1: -127 C #2: -127 C difference: 0 C']:
            self.reader._parse_line(line)
        self.assertEqual(self.rows(), [])

    def test_failed_database_write_survives_restart(self):
        self.reader._parse_line('Water #1: 20 C #2: 19 C difference: 1 C')
        before = self.rows()
        with patch('database.connect', side_effect=OSError('unavailable')):
            with self.assertRaises(OSError):
                self.recorder.flush({})
        self.recorder.close()
        self.recorder = Recorder(self.directory.name)
        self.assertEqual(self.rows(), before)


if __name__ == '__main__':
    unittest.main()
