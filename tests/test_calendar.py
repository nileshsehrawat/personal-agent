"""The iCloud calendar: reading the file, the download rules, and what the rest of the app does with the events."""
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import patch

from tests.base import DbTest, buttons

LINK = "webcal://p123-caldav.icloud.com/published/2/SECRETPART"
FIRST, LAST = date(2026, 12, 27), date(2027, 2, 26)
ZONE = """BEGIN:VTIMEZONE
TZID:Asia/Kolkata
BEGIN:STANDARD
DTSTART:19451015T000000
TZNAME:IST
TZOFFSETFROM:+0630
TZOFFSETTO:+0530
END:STANDARD
END:VTIMEZONE"""


def ics(*events):
    body = "\n".join(f"BEGIN:VEVENT\nUID:{n}\nDTSTAMP:20261220T000000Z\n{e}\nEND:VEVENT" for n, e in enumerate(events))
    text = f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//Apple Inc.//iCloud//EN\nX-WR-CALNAME:Home\n{ZONE}\n{body}\nEND:VCALENDAR\n"
    return text.replace("\n\n", "\n").replace("\n", "\r\n").encode()


def timed(title, day, start, end, extra=""):
    return f"SUMMARY:{title}\nDTSTART;TZID=Asia/Kolkata:{day}T{start}00\nDTEND;TZID=Asia/Kolkata:{day}T{end}00" + (f"\n{extra}" if extra else "")


def answer(body=b"", code=200, location=None):
    class Answer(NS):
        def __enter__(self): return self
        def __exit__(self, *_): pass
    return Answer(status_code=code, is_redirect=bool(location), headers={"location": location},
                  iter_content=lambda size: (body[i:i + size] for i in range(0, len(body), size)))


class Reading(unittest.TestCase):
    def read(self, *events):
        from app import calendar_feed
        return calendar_feed.read(ics(*events), FIRST, LAST)

    def test_times_become_local(self):
        found = self.read(timed("Dentist", "20261230", "1500", "1600", "LOCATION:12 Main Road\\, Delhi"),
                          "SUMMARY:Call\nDTSTART:20261230T033000Z\nDTEND:20261230T040000Z",
                          "SUMMARY:Floating\nDTSTART:20261231T100000\nDTEND:20261231T110000",
                          "SUMMARY:New York\nDTSTART;TZID=America/New_York:20270104T090000\nDTEND;TZID=America/New_York:20270104T100000")
        self.assertEqual([(e.title, e.starts_at, e.ends_at) for e in found], [
            ("Call", datetime(2026, 12, 30, 9), datetime(2026, 12, 30, 9, 30)),
            ("Dentist", datetime(2026, 12, 30, 15), datetime(2026, 12, 30, 16)),
            ("Floating", datetime(2026, 12, 31, 10), datetime(2026, 12, 31, 11)),
            ("New York", datetime(2027, 1, 4, 19, 30), datetime(2027, 1, 4, 20, 30))])
        self.assertEqual(found[1].location, "12 Main Road, Delhi")
        self.assertTrue(all(e.busy for e in found))

    def test_all_day_events_take_no_time(self):
        birthday, trip = self.read("SUMMARY:Birthday\nDTSTART;VALUE=DATE:20261229", "SUMMARY:Goa\nDTSTART;VALUE=DATE:20270101\nDTEND;VALUE=DATE:20270104")
        self.assertEqual((birthday.starts_at, birthday.ends_at), (datetime(2026, 12, 29), datetime(2026, 12, 30)))
        self.assertEqual((trip.starts_at, trip.ends_at), (datetime(2027, 1, 1), datetime(2027, 1, 4)))
        self.assertFalse(birthday.busy or trip.busy)

    def test_repeats_with_a_skipped_and_a_moved_one(self):
        body = ics().replace(b"END:VCALENDAR", b"\r\n".join([
            b"BEGIN:VEVENT", b"UID:s", b"DTSTAMP:20261220T000000Z", timed("Standup", "20261201", "1100", "1130").replace("\n", "\r\n").encode(),
            b"RRULE:FREQ=WEEKLY;BYDAY=TU;UNTIL=20270112T235959Z", b"EXDATE;TZID=Asia/Kolkata:20261229T110000", b"END:VEVENT",
            b"BEGIN:VEVENT", b"UID:s", b"DTSTAMP:20261220T000000Z", b"RECURRENCE-ID;TZID=Asia/Kolkata:20270105T110000",
            timed("Standup", "20270106", "1200", "1230").replace("\n", "\r\n").encode(), b"END:VEVENT", b"END:VCALENDAR"]))
        from app import calendar_feed
        self.assertEqual([e.starts_at for e in calendar_feed.read(body, FIRST, LAST)], [datetime(2027, 1, 6, 12), datetime(2027, 1, 12, 11)])

    def test_cancelled_is_left_out_and_free_is_not_busy(self):
        found = self.read(timed("Off", "20261230", "1500", "1600", "STATUS:CANCELLED"), timed("FYI", "20261230", "1500", "1600", "TRANSP:TRANSPARENT"))
        self.assertEqual([(e.title, e.busy) for e in found], [("FYI", False)])

    def test_odd_events_do_no_harm(self):
        found = self.read(timed("Every second", "20261227", "0000", "0001", "RRULE:FREQ=SECONDLY"), "SUMMARY:No start",
                          timed("x" * 500 + "\\nline two", "20261230", "1500", "1600"), "DTSTART:20261231T100000Z",
                          timed("Daily", "20200101", "0900", "0910", "RRULE:FREQ=DAILY"))
        titles = {e.title for e in found}
        self.assertNotIn("Every second", titles)
        self.assertIn("Untitled", titles)
        self.assertEqual(sum(e.title == "Daily" for e in found), 62)
        self.assertTrue(all(len(t) <= 120 and "\n" not in t for t in titles))


class Download(unittest.TestCase):
    def get(self, *answers, link=LINK):
        from app import calendar_feed
        with patch.object(calendar_feed.requests, "get", side_effect=answers) as self.asked:
            return calendar_feed.download(link)

    def refused(self, *answers, **extra):
        from app import calendar_feed
        with self.assertRaises(calendar_feed.BadFeed) as caught:
            self.get(*answers, **extra)
        self.assertNotIn("SECRETPART", str(caught.exception))
        return self.asked.call_count

    def test_a_webcal_link_is_fetched_over_https(self):
        self.assertEqual(self.get(answer(ics())), ics())
        self.assertEqual(self.asked.call_args[0][0], "https://p123-caldav.icloud.com/published/2/SECRETPART")

    def test_only_icloud_is_ever_called(self):
        for link in ("http://p1.icloud.com/x", "https://example.com/x", "https://icloud.com.evil.com/x", "https://evilicloud.com/x", "file:///etc/passwd",
                     "https://a@p1.icloud.com/x", "https://p1.icloud.com:8000/x", "https://127.0.0.1/x", "nonsense"):
            self.assertEqual(self.refused(link=link), 0, link)
        self.assertEqual(self.refused(answer(code=302, location="http://169.254.169.254/x")), 1)
        self.assertEqual(self.get(answer(code=302, location="https://p7-caldav.icloud.com/y"), answer(ics())), ics())
        self.refused(*[answer(code=302, location="/again")] * 9)

    def test_errors_and_partial_files_are_refused(self):
        from app import calendar_feed
        self.refused(answer(code=404))
        self.refused(answer(ics()[:-20]))
        self.refused(answer(b"<html>sign in</html>"))
        with patch.object(calendar_feed, "MAX_BYTES", 10):
            self.refused(answer(ics()))


class Connected(DbTest):
    def setUp(self):
        super().setUp()
        from app import calendar_feed
        from app.services import calendar_service, plan_service, routine_service, todo_service
        self.feed, self.cs, self.ps, self.ts = calendar_feed, calendar_service, plan_service, todo_service
        routine_service.set_routine(self.u, "Office", "work", "weekdays", "09:00", "17:30")
        self.enterContext(patch.object(calendar_feed, "ALLOWED_CHAT_IDS", {self.chat}))
        self.enterContext(patch.object(calendar_feed, "CALENDAR_ICS_URLS", [LINK]))
        calendar_feed._unsaid.clear()

    def sync(self, *events, body=None):
        body = ics(*events) if body is None else body
        with patch.object(self.feed.requests, "get", side_effect=body if isinstance(body, Exception) else lambda *a, **k: answer(body)):
            self.feed.sync()

    def titles(self):
        return [e["title"] for e in self.cs.find(self.u, FIRST, LAST)]

    def test_each_round_replaces_the_last(self):
        self.sync(timed("A", "20261230", "1500", "1600"), timed("B", "20261231", "1500", "1600"))
        self.sync(timed("B", "20261231", "1500", "1600"))
        self.assertEqual(self.titles(), ["B"])
        self.assertTrue(self.feed.status.startswith("ok 2026-12-28"))
        self.sync()
        self.assertEqual(self.titles(), [])

    def test_a_failed_round_keeps_the_events_and_the_secret(self):
        self.sync(timed("A", "20261230", "1500", "1600"))
        with self.assertLogs("app.calendar_feed", "ERROR") as logs:
            self.sync(body=ConnectionError(f"could not reach {LINK}"))
            self.sync(body=b"<html>")
            self.sync(body=b"BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nEND:VCALENDAR")
        self.assertNotIn("SECRETPART", "\n".join(logs.output) + self.feed.status)
        self.assertEqual(self.titles(), ["A"])
        self.assertTrue(self.feed.status.startswith("failing"))

    def test_a_removed_link_removes_its_events(self):
        self.sync(timed("A", "20261230", "1500", "1600"))
        with patch.object(self.feed, "CALENDAR_ICS_URLS", []):
            self.sync()
        self.assertEqual((self.titles(), self.feed.status, self.cs.is_connected(self.u)), ([], "off", False))

    def test_two_users_connect_nothing(self):
        with patch.object(self.feed, "ALLOWED_CHAT_IDS", {self.chat, 5}):
            self.sync(timed("A", "20261230", "1500", "1600"))
        self.assertEqual(self.titles(), [])

    def test_the_same_event_in_two_calendars_counts_once(self):
        with patch.object(self.feed, "CALENDAR_ICS_URLS", [LINK, LINK + "2"]):
            self.sync(timed("A", "20261230", "1500", "1600"))
        self.assertEqual(self.titles(), ["A"])

    def free(self, day):
        return self.ps.day_public(self.ps.load_days(self.u, day, 1, self.now)[0])["free"]

    def test_appointments_take_free_time(self):
        self.assertEqual(self.free(date(2026, 12, 30)), "07:00-09:00, 17:30-22:30")
        self.sync(timed("Dinner", "20261230", "1900", "2030"), timed("FYI", "20261230", "1730", "1830", "TRANSP:TRANSPARENT"),
                  "SUMMARY:Birthday\nDTSTART;VALUE=DATE:20261230",
                  "SUMMARY:Night train\nDTSTART;TZID=Asia/Kolkata:20270101T220000\nDTEND;TZID=Asia/Kolkata:20270103T080000")
        self.assertEqual(self.free(date(2026, 12, 30)), "07:00-09:00, 17:30-19:00, 20:30-22:30")
        self.assertEqual(self.free(date(2027, 1, 2)), "nothing")
        self.assertEqual(self.free(date(2027, 1, 3)), "08:00-22:30")

    def plan_gym(self):
        from app.services import habit_service
        habit = habit_service.create_habit(self.u, "Gym")
        from app.db_service import tx
        with tx() as cur:
            cur.execute("UPDATE habits SET per_week = 1, goal_from = '2026-12-28' WHERE id = %s", (habit,))
            cur.execute("""INSERT INTO todos (user_id, title, due_date, due_time, minutes, habit_id) VALUES (%s, 'Gym', '2026-12-30', '18:00', 60, %s)""", (self.u, habit))

    def test_a_new_appointment_on_a_session_offers_another_time_once(self):
        self.plan_gym()
        self.sync(timed("Lunch", "20261230", "1300", "1400"))
        self.assertEqual(self.sent, [])
        dinner = timed("Dinner", "20261230", "1800", "1930")
        self.telegram_up = False
        self.sync(dinner)
        self.telegram_up = True
        self.sync(dinner)
        self.sync(dinner)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("<b>Gym</b> Wed 18:00 no longer fits", self.sent[0]["text"])
        move = buttons(self.sent[0]["reply_markup"])[0][1]
        self.assertTrue(move.startswith("p:m:"))
        self.tap(move, self.sent[0])
        self.sync(dinner)
        self.assertEqual(len(self.sent), 1)
        gym = self.ts.find_todos(self.u)[0]
        self.assertFalse(self.ps.sessions_hit(self.u, [NS(starts_at=datetime(2026, 12, 30, 18), ends_at=datetime(2026, 12, 30, 19, 30))]), gym)

    def test_the_questions_name_appointments(self):
        from app import checkin
        self.ts.add_todo(self.u, "Dentist", due_date="2026-12-28", due_time="15:00", kind="event")
        self.sync(timed("Breakfast", "20261228", "0600", "0700"), timed("The dentist", "20261228", "1500", "1600"), timed("Team_sync", "20261228", "1100", "1130"),
                  "SUMMARY:Birthday\nDTSTART;VALUE=DATE:20261228", timed("Review", "20270105", "1100", "1130"))
        text = checkin.message(self.u, "day", self.now)
        self.assertEqual(text.split("Already planned:\n")[1].replace("\ue001", "_"), "- 11:00 Team_sync\n- 15:00 Dentist\n- Birthday")
        self.assertIn("- Tue 11:00 Review", checkin.message(self.u, "week", datetime(2027, 1, 3, 19)))

    def test_an_old_calendar_is_said_to_be_old(self):
        from app import checkin
        self.sync(timed("A", "20261229", "1500", "1600"))
        self.assertIsNone(self.cs.problem(self.u))
        self.forward(hours=25)
        self.assertIn("since Mon 28 Dec 08:00", checkin.message(self.u, "day", self.now))

    def test_a_link_that_never_worked_is_mentioned(self):
        with self.assertLogs("app.calendar_feed", "ERROR"):
            self.sync(body=b"<html>")
        self.forward(hours=25)
        self.assertIn("Check its link", self.say("/calendar")["text"])

    def test_the_model_sees_it_only_when_connected(self):
        self.say("hi", "Hey.")
        self.assertNotIn("### CALENDAR", self.prompts[0][1]["content"])
        self.sync(timed("Dentist", "20261230", "1500", "1600", "LOCATION:Delhi"), timed("Far", "20270120", "1500", "1600"))
        self.say("what about 20 jan?", [("look_up_calendar", {"first_day": "20 jan"})], "Far, at three.")
        context = self.prompts[0][1]["content"]
        self.assertIn("- Wed 30 Dec 15:00-16:00 Dentist (Delhi)", context)
        self.assertNotIn("Far", context)
        self.assertIn("Wed 20 Jan 15:00-16:00 Far", self.prompts[1][-1]["content"])

    def test_a_clash_with_the_calendar_is_reported(self):
        from app.agent.tools import add_todo_tool
        self.sync(timed("Dentist", "20261230", "1500", "1600"))
        at = {"due_date": "2026-12-30", "due_time": "15:30", "kind": "event"}
        self.assertIn("overlaps Dentist in your calendar, 15:00-16:00", str(add_todo_tool(self.u, title="Meet Raj", **at)["also_true"]))
        self.assertNotIn("calendar", str(add_todo_tool(self.u, title="Dentist", **{**at, "due_time": "15:00"})))

    def test_commands(self):
        self.assertIn("isn't connected", self.say("/calendar")["text"])
        self.sync(timed("Lunch", "20261228", "1300", "1400"), timed("Dentist", "20261230", "1500", "1600"),
                  "SUMMARY:Goa\nDTSTART;VALUE=DATE:20270101\nDTEND;VALUE=DATE:20270104")
        today, week, both = (self.say(c)["text"] for c in ("/today", "/week", "/calendar"))
        self.assertIn("13:00-14:00 Lunch", today)
        self.assertNotIn("Dentist", today)
        self.assertIn("Wed 30 Dec 15:00-16:00 Dentist", week)
        self.assertIn("Fri 01 Jan to Sun 03 Jan, all day Goa", both)
