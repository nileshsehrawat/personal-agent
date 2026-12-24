import unittest
from datetime import date, time, timedelta

from app.dates import parse_days, parse_time, past_days, resolve_day

WED = date(2026, 12, 30)


class Dates(unittest.TestCase):
    def test_days(self):
        self.assertEqual(parse_days("Mon-Fri"), "mon,tue,wed,thu,fri")
        self.assertEqual(parse_days("fri to mon"), "mon,fri,sat,sun")
        self.assertEqual(parse_days("weekends and wed"), "wed,sat,sun")
        for bad in ("someday", "mon,xyz"):
            with self.assertRaises(ValueError):
                parse_days(bad)

    def test_times(self):
        self.assertEqual([parse_time(t) for t in ("6:30 pm", "12am", "07:05:00", "12 p.m.")], [time(18, 30), time(0), time(7, 5), time(12)])
        for bad in ("25:00", "soon", "7", "13pm"):
            with self.assertRaises(ValueError):
                parse_time(bad)

    def test_one_day(self):
        for word, days in (("today", 0), ("kal", 1), ("parso", 2), ("wed", 0), ("this fri", 2), ("tue", 6), ("next monday", 5), ("next wed", 7),
                           ("2 jan", 3), ("Jan 2nd", 3), ("mon 4 jan", 5), ("this weekend", 3), ("2027-01-02", 3)):
            self.assertEqual(resolve_day(word, WED), WED + timedelta(days=days), word)
        self.assertEqual(resolve_day("day after tomorrow", WED, after=WED + timedelta(days=1)), WED + timedelta(days=2))
        self.assertEqual(resolve_day("tue", WED, after=date(2027, 1, 8)), date(2027, 1, 12))
        for bad in ("whenever", "31 feb"):
            with self.assertRaises(ValueError):
                resolve_day(bad, WED)

    def test_past_days(self):
        self.assertEqual(past_days("today, yesterday", WED), {WED, WED - timedelta(days=1)})
        self.assertEqual(past_days("mon and thu", WED), {date(2026, 12, 28), date(2026, 12, 24)})
        self.assertEqual(past_days(None, WED), set())
