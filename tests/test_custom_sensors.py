"""Other sensors: any "Name: value unit" line from the board is shown, recorded and graphed."""
import unittest
from unittest.mock import MagicMock, patch

import server
from database import history
from server import BrowserReader, SensorReader, custom_key, parse_custom

AIR = 'Air  #1: 24.5 C 50 %   #2: 23.8 C 55 %   difference: 0.7 C -5 %\n'


class ParseTests(unittest.TestCase):
    def test_accepted_formats(self):
        cases = {
            'TDS: 420 ppm': [('x_TDS', 'TDS', 420.0, 'ppm')],
            'Float switch: 1': [('x_Float_switch', 'Float switch', 1.0, '')],
            'Float: ON': [('x_Float', 'Float', 1.0, '')],
            'Pump: off': [('x_Pump', 'Pump', 0.0, '')],
            'Soil moisture = 35 %': [('x_Soil_moisture', 'Soil moisture', 35.0, '%')],
            'pH: 6.8; EC: 1.2 mS/cm': [('x_pH', 'pH', 6.8, ''), ('x_EC', 'EC', 1.2, 'mS/cm')],
            'Level: 12 cm | Light: 812lux': [('x_Level', 'Level', 12.0, 'cm'), ('x_Light', 'Light', 812.0, 'lux')],
            'Temp1=23.5C, Temp2=-3.5 *C': [('x_Temp1', 'Temp1', 23.5, '°C'), ('x_Temp2', 'Temp2', -3.5, '°C')],
            'EC: 1,25 mS/cm': [('x_EC', 'EC', 1.25, 'mS/cm')],
            'Влажност: 61 %': [('x_Влажност', 'Влажност', 61.0, '%')],
            'TDS: nan ppm': [('x_TDS', 'TDS', None, 'ppm')],
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(parse_custom(line), expected)

    def test_ignored_lines(self):
        for line in ['Hello world', 'WiFi connected: 192.168.1.5', 'Version: 1.2.3', 'Count: 5-6',
                     'Reading sensors...', ': 5', '42: 7', 'Status: ready']:
            with self.subTest(line=line):
                self.assertEqual(parse_custom(line), [])

    def test_keys_fit_the_database(self):
        key = custom_key('A very long sensor name for the greenhouse')
        self.assertTrue(key.startswith('x_'))
        self.assertLessEqual(len(key), 24)


class ReaderTests(unittest.TestCase):
    def test_custom_lines_update_state_and_recording(self):
        recorder = MagicMock()
        reader = BrowserReader({'id': 3, 'school_id': 2}, recorder)
        reader.update({'reset': True, 'connected': True, 'baudRate': 115200})
        reader.update({'connected': True, 'text': 'TDS: 420 ppm\nFloat switch: 1\nSoil moisture = 35 %\n'})
        sensors = reader.snapshot()['sensors']
        self.assertEqual(sensors['x_TDS']['value'], 420.0)
        self.assertEqual(sensors['x_TDS']['unit'], 'ppm')
        self.assertEqual(sensors['x_Float_switch']['name'], 'Float switch')
        recorded = [m for call in recorder.record.call_args_list for m in call.args[1]]
        self.assertIn(('x_TDS', 'ppm', 420.0), recorded)
        self.assertIn(('x_Float_switch', 'value', 1.0), recorded)
        self.assertEqual({call.kwargs['school_id'] for call in recorder.record.call_args_list}, {2})

    def test_legacy_lines_and_boot_text_are_not_custom_sensors(self):
        reader = SensorReader()
        reader.feed(AIR + 'ets Jun  8 2016 00:22:57\nmode:DIO, clock div:1\nload:0x3fff0030,len:1344\n')
        state = reader.snapshot()
        self.assertEqual(state['sensors'], {})
        reader.feed(AIR + 'TDS: 420 ppm\n')
        state = reader.snapshot()
        self.assertEqual(state['air1']['temperature'], 24.5)
        self.assertEqual(list(state['sensors']), ['x_TDS'])
        # A board restart clears old values.
        reader.feed('rst:0x1 (POWERON_RESET),boot:0x13 (SPI_FAST_FLASH_BOOT)\n')
        self.assertEqual(reader.snapshot()['sensors'], {})

    def test_sensor_limit(self):
        reader = SensorReader()
        reader.feed(''.join(f'Sensor {n}: {n}\n' for n in range(server.CUSTOM_SENSOR_LIMIT + 5)))
        self.assertEqual(len(reader.snapshot()['sensors']), server.CUSTOM_SENSOR_LIMIT)


class CustomHistoryTests(unittest.TestCase):
    def test_custom_series_follow_the_fixed_ones(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchall.return_value = [('air1', 'temperature', 1700000000, 23.5),
                                        ('x_TDS', 'ppm', 1700000000, 420.0),
                                        ('x_Float_switch', 'value', 1700000000, 1.0),
                                        ('x_TDS', 'ppm', 1700000060, 430.0)]
        with patch('database.CONFIG') as config, patch('database.connect', return_value=connection):
            config.read_text.return_value = '{}'
            result = history(school_id=2)
        custom = [s for s in result['series'] if s.get('custom')]
        self.assertEqual([(s['name'], s['unit']) for s in custom], [('Float switch', ''), ('TDS', 'ppm')])
        self.assertEqual(custom[1]['points'], [[1700000000000, 420.0], [1700000060000, 430.0]])
        self.assertEqual(result['series'][0]['points'], [[1700000000000, 23.5]])


if __name__ == '__main__':
    unittest.main()
