import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from database import SERIES, history
from scripts.seed_sample_data import sample_rows


class HistoryTests(unittest.TestCase):
    def test_selected_day_uses_utc_bounds_and_preserves_school_filter(self):
        start = int(datetime(2026, 10, 24, 22, tzinfo=timezone.utc).timestamp())
        end = start + 25 * 3600  # Local daylight-saving day can have 25 hours.
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [('air1', 'temperature', start - 60, 22.5)]
        with patch('database.CONFIG') as config, patch('database.connect', return_value=connection):
            config.read_text.return_value = '{}'
            result = history(school_id=2, start=start, end=end)
        sql, params = cursor.execute.call_args.args
        self.assertIn('recorded_at >= %s AND recorded_at < %s', sql)
        self.assertIn('AND school_id = %s', sql)
        self.assertNotIn('INTERVAL', sql)
        self.assertEqual(params, (150, 150, datetime(2026, 10, 24, 22),
                                  datetime(2026, 10, 25, 23), 2))
        self.assertEqual(result['rangeStart'], start * 1000)
        self.assertEqual(result['rangeEnd'], end * 1000)
        self.assertEqual(result['series'][0]['points'], [[start * 1000, 22.5]])

    def test_invalid_dates_are_rejected_before_database_access(self):
        for start, end in [(1, None), (None, 2), (2, 1), (1, 100000),
                           ('2026-11-23', 2), (-1, 2)]:
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                history(school_id=2, start=start, end=end)

    def test_all_time_uses_earliest_school_reading_and_bounded_buckets(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (86400 * 400, 1700000000)
        cursor.fetchall.return_value = [('air1', 'temperature', 1700000000, 23.5)]
        with patch('database.CONFIG') as config, patch('database.connect', return_value=connection):
            config.read_text.return_value = '{}'
            result = history(hours=None, school_id=2)
        bounds, aggregate = cursor.execute.call_args_list
        self.assertIn('MIN(recorded_at)', bounds.args[0])
        self.assertEqual(bounds.args[1], (2,))
        self.assertNotIn('INTERVAL', aggregate.args[0])
        self.assertIn('AND school_id = %s', aggregate.args[0])
        self.assertEqual(aggregate.args[1], (57600, 57600, 2))
        self.assertLessEqual(result['rangeStart'], 1700000000000)
        self.assertEqual(result['series'][0]['points'], [[1700000000000, 23.5]])
        connection.close.assert_called_once()

    def test_empty_all_time_sample_history(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (None, None)
        cursor.fetchall.return_value = []
        with patch('database.CONFIG') as config, patch('database.connect', return_value=connection):
            config.read_text.return_value = '{}'
            result = history(sample=True, hours=None)
        self.assertIsNone(result['rangeStart'])
        self.assertTrue(all(not series['points'] for series in result['series']))
        self.assertEqual(cursor.execute.call_args.args[1], (1, 1))

    def test_history_groups_known_series_and_converts_seconds_to_milliseconds(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [('air1', 'temperature', 1700000000, 23.5),
                                      ('unknown', 'temperature', 1700000000, 1)]
        with patch('database.CONFIG') as config, patch('database.connect', return_value=connection):
            config.read_text.return_value = '{}'
            result = history(sample=True, hours=24)
        self.assertEqual(len(result['series']), 9)
        self.assertEqual(result['series'][0]['points'], [[1700000000000, 23.5]])
        self.assertEqual(result['series'][1]['points'], [])
        sql, params = cursor.execute.call_args.args
        self.assertIn('FROM sample_readings', sql)
        self.assertEqual(params, (144, 144, 24))
        connection.close.assert_called_once()

    def test_recorded_history_is_filtered_by_school(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = []
        with patch('database.CONFIG') as config, patch('database.connect', return_value=connection):
            config.read_text.return_value = '{}'
            history(school_id=2)
        sql, params = cursor.execute.call_args.args
        self.assertIn('AND school_id = %s', sql)
        self.assertEqual(params[-1], 2)
        with self.assertRaises(ValueError):
            history()

    def test_sample_rows_are_repeatable_and_differences_match(self):
        now = datetime(2026, 11, 17, 12, tzinfo=timezone.utc)
        rows = list(sample_rows(now))
        self.assertEqual(rows, list(sample_rows(now)))
        self.assertEqual(len(rows), 1441 * len(SERIES))
        self.assertEqual(len({r[0] for r in rows}), len(rows))
        values = [row[4] for row in rows[:9]]
        self.assertAlmostEqual(values[6], values[0] - values[2])
        self.assertAlmostEqual(values[7], values[1] - values[3])
        self.assertAlmostEqual(values[8], values[4] - values[5])


if __name__ == '__main__':
    unittest.main()
