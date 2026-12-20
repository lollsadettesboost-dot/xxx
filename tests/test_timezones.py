import datetime
import unittest

from utils.timezones import normalize_zone, timezone_for


class TimezoneTests(unittest.TestCase):
    def test_legacy_timezone_forms(self):
        self.assertEqual(normalize_zone('europe/rome'), 'Europe/Rome')
        self.assertEqual(normalize_zone('utc'), 'UTC')
        self.assertEqual(normalize_zone('+0530'), '+05:30')
        self.assertEqual(normalize_zone('-00:00'), '+00:00')
        self.assertEqual(datetime.datetime(2026, 7, 1, tzinfo=timezone_for('europe/rome')).utcoffset(), datetime.timedelta(hours=2))
        self.assertEqual(datetime.datetime(2026, 1, 1, tzinfo=timezone_for('-23:59')).utcoffset(), -datetime.timedelta(hours=23, minutes=59))

    def test_invalid_offset_is_rejected(self):
        for value in ('+24:00', '+01:99', '+1:00'):
            with self.subTest(value=value), self.assertRaises((ValueError, KeyError)):
                normalize_zone(value)
