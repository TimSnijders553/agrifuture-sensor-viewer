import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from server import BAUD_RATES, SERIAL_BUFFER_LIMIT, SensorReader, automatic_ports


class SerialMonitorTests(unittest.TestCase):
    def test_air_differences_require_valid_contributing_values(self):
        reader = SensorReader()
        reader._parse_line('Air #1: nan C 50 % #2: 23 C 55 % difference: 0.7 C -5 %')
        self.assertEqual(reader.snapshot()['airDifference'], {'temperature': None, 'humidity': -5.0})
        reader._parse_line('Air #1: 24 C nan % #2: 23 C 55 % difference: 1 C -5 %')
        self.assertEqual(reader.snapshot()['airDifference'], {'temperature': 1.0, 'humidity': None})

    def test_startup_invalidates_previous_readings_without_disconnect(self):
        reader = SensorReader()
        reader.state.update(connected=True, port='COM_TEST', baudRate=9600)
        reader._parse_line('Water #1: 20 C #2: 19 C difference: 1 C')
        reader._parse_line('Air #1: 24 C 50 % #2: 23 C 55 % difference: 1 C -5 %')
        reader._parse_boot_line('rst:0x10 (RTCWDT_RTC_RESET)')
        state = reader.snapshot()
        for key in ('updatedAt', 'airUpdatedAt', 'waterUpdatedAt', 'waterDifference'):
            self.assertIsNone(state[key])
        for key in ('air1', 'air2', 'water1', 'water2', 'airDifference'):
            self.assertTrue(all(value is None for value in state[key].values()))
        self.assertEqual((state['connected'], state['port'], state['baudRate']), (True, 'COM_TEST', 9600))

    def test_monitor_output_stays_with_connection_owner(self):
        reader = SensorReader()
        with patch('server.serial'), patch('server.threading.Thread'):
            reader.connect('COM_TEST', owner={'id': 2})
            reader.capture_serial('user two output\n')
            # Recording ownership may change on login; monitor ownership must not.
            reader.owner = {'id': 3}
            self.assertEqual(reader.serial_snapshot(2)['output'], 'user two output\n')
            self.assertTrue(reader.serial_snapshot(2)['connected'])
            self.assertEqual(reader.serial_snapshot(3)['output'], '')
            self.assertFalse(reader.serial_snapshot(3)['connected'])
            reader.state['connected'] = False
            reader.state['message'] = 'Connection lost. Check the USB cable and reconnect.'
            self.assertIn('Connection lost', reader.serial_snapshot(2)['message'])
            reader.disconnect()
            self.assertEqual(reader.serial_snapshot(2)['output'], '')
            self.assertFalse(reader.serial_snapshot(2)['connected'])

    def test_auto_detection_only_includes_recognizable_boards(self):
        with patch('server.list_ports') as ports:
            ports.comports.return_value = [
                SimpleNamespace(device='COM1', description='Bluetooth modem'),
                SimpleNamespace(device='COM2', description='USB-SERIAL CH340'),
                SimpleNamespace(device='COM3', description='USB JTAG/serial debug unit'),
                SimpleNamespace(device='COM4', description='Board', manufacturer='Arduino'),
            ]
            self.assertEqual(automatic_ports(), ['COM2', 'COM3', 'COM4'])
        with patch('server.list_ports', None):
            self.assertEqual(automatic_ports(), [])

    def test_selected_baud_reaches_serial_connection(self):
        with patch('server.serial') as serial_module, patch('server.threading.Thread'):
            for rate in BAUD_RATES:
                reader = SensorReader()
                ok, _ = reader.connect('COM_TEST', rate)
                self.assertTrue(ok)
                serial_module.Serial.assert_called_with('COM_TEST', rate, timeout=0.2)
                self.assertEqual(reader.serial_snapshot()['baudRate'], rate)
                reader.disconnect()
            reader = SensorReader()
            reader.connect('COM_TEST')
            serial_module.Serial.assert_called_with('COM_TEST', 115200, timeout=0.2)
            reader.disconnect()

    def test_invalid_baud_does_not_disconnect_existing_connection(self):
        reader = SensorReader()
        connection = MagicMock()
        reader.serial_connection = connection
        for rate in (0, 12345, '9600', None, True, 9600.0):
            ok, _ = reader.connect('COM_TEST', rate)
            self.assertFalse(ok)
            self.assertIs(reader.serial_connection, connection)
        connection.close.assert_not_called()

    def test_raw_output_preserves_errors_whitespace_and_incomplete_lines(self):
        reader = SensorReader()
        chunks = iter(['rst:0x10 (RTCWDT_RTC_RESET)\r\n', '\r\n',
                       '  Air #1: nan C 50 % #2: 23.8 C 55 % ',
                       'difference: nan C -5 %\r\n', 'partial output'])

        class Connection:
            def readline(self, size):
                try:
                    return next(chunks).encode()
                except StopIteration:
                    reader.stop_event.set()
                    return b''

        reader.serial_connection = Connection()
        reader._read_loop()
        self.assertEqual(reader.serial_snapshot()['output'],
                         'rst:0x10 (RTCWDT_RTC_RESET)\r\n\r\n'
                         '  Air #1: nan C 50 % #2: 23.8 C 55 % difference: nan C -5 %\r\n'
                         'partial output')
        self.assertEqual(reader.snapshot()['air2']['temperature'], 23.8)
        self.assertIsNone(reader.snapshot()['air1']['temperature'])

    def test_buffer_is_bounded_and_clear_does_not_change_readings(self):
        reader = SensorReader()
        reader._parse_line('Water #1: 20 C #2: 19 C difference: 1 C')
        state = reader.snapshot()
        reader.capture_serial('x' * SERIAL_BUFFER_LIMIT + 'latest')
        self.assertEqual(len(reader.serial_snapshot()['output']), SERIAL_BUFFER_LIMIT)
        self.assertTrue(reader.serial_snapshot()['output'].endswith('latest'))
        reader.clear_serial()
        self.assertEqual(reader.serial_snapshot()['output'], '')
        after = reader.snapshot()
        after.pop('serverTime'); state.pop('serverTime')
        self.assertEqual(after, state)


if __name__ == '__main__':
    unittest.main()
