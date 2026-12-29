"""The todos as a calendar for the iPhone, and what a finished todo and a one-off reminder must not turn into."""
import logging
from datetime import date, datetime, timedelta
from unittest.mock import patch

import icalendar
import recurring_ical_events

from tests.base import DbTest, buttons


class Out(DbTest):
    def setUp(self):
        super().setUp()
        from fastapi import FastAPI  # noqa: F401
        from fastapi.testclient import TestClient
        from app import calendar_out, main
        from app.services import schedule_service, todo_service
        self.out, self.ts, self.ss = calendar_out, todo_service, schedule_service
        self.enterContext(patch.object(calendar_out, "PUBLIC_URL", "https://bot.example"))
        self.client = TestClient(main.app)  # without 'with', so no background work starts

    def path(self, new=False):
        return self.out.page_url(self.u, new).removeprefix("https://bot.example")

    def events(self):
        answer = self.client.get(self.path() + ".ics")
        self.assertTrue(answer.headers["content-type"].startswith("text/calendar"))
        return {str(e["SUMMARY"]): e for e in icalendar.Calendar.from_ical(answer.content).walk("VEVENT")}

    def test_todos_become_events(self):
        self.ts.add_todo(self.u, "Timed", due_date="2026-12-30", due_time="19:00", notes="password in a log")
        self.ts.add_todo(self.u, "Whole day", due_date="2026-12-31", priority="high", area="Work")
        self.ts.add_todo(self.u, "Someday")
        self.ts.add_todo(self.u, "Review, part 2; final", due_date="2026-12-30", due_time="11:00", minutes=90, kind="event")
        self.ts.complete_todo(self.u, self.ts.add_todo(self.u, "Shipped", due_date="2026-12-28")["id"])
        dropped = self.ts.add_todo(self.u, "Dropped", due_date="2026-12-28")["id"]
        self.ts.update_todo(self.u, dropped, status="cancelled")
        found = self.events()
        self.assertEqual(set(found), {"Timed", "Whole day", "Review, part 2; final", "✓ Shipped"})
        self.assertEqual(found["Timed"]["DTSTART"].dt.isoformat(), "2026-12-30T19:00:00+05:30")
        self.assertEqual(found["Whole day"]["DTSTART"].dt, date(2026, 12, 31))
        review = found["Review, part 2; final"]
        self.assertEqual(review["DTEND"].dt - review["DTSTART"].dt, timedelta(minutes=90))
        self.assertNotIn("password", str(found))
        self.assertNotIn(b"password", self.client.get(self.path() + ".ics").content)

    def test_an_event_stays_after_it_is_over(self):
        self.ts.add_todo(self.u, "Interview", due_date="2026-12-28", due_time="09:00", kind="event")
        self.forward(days=2)
        self.assertIn("Interview", self.events())

    def test_chores_repeat(self):
        self.ss.add_schedule(self.u, "Feed", "13:00", "Bowl.", todo_title="Feed Dollar")
        self.ss.add_schedule(self.u, "Bins", "20:00", "Bins.", days="mon,thu", todo_title="Bins")
        self.ss.add_schedule(self.u, "Brief", "20:00", "A message, not a chore")
        paused = self.ss.add_schedule(self.u, "Paused", "20:00", "x", todo_title="Paused")
        self.ss.update_schedule(self.u, paused["id"], enabled=False)
        self.assertEqual(set(self.events()), {"Feed Dollar", "Bins"})
        week = recurring_ical_events.of(icalendar.Calendar.from_ical(self.out.build(self.u))).between(date(2026, 12, 28), date(2027, 1, 4))
        self.assertEqual(sorted(f"{e['SUMMARY']} {e['DTSTART'].dt:%a %H:%M}" for e in week if e["SUMMARY"] == "Bins"), ["Bins Mon 20:00", "Bins Thu 20:00"])
        self.assertEqual(sum(e["SUMMARY"] == "Feed Dollar" for e in week), 7)

    def test_only_the_token_opens_it(self):
        old = self.path()
        self.assertGreaterEqual(len(old.rsplit("/", 1)[1]), 43)
        self.assertEqual(self.path(), old)
        self.assertEqual(self.client.head(old + ".ics").status_code, 200)
        page = self.client.get(old)
        self.assertIn(f'href="webcal://bot.example{old}.ics"', page.text)
        self.assertEqual(page.headers["referrer-policy"], "no-referrer")
        new = self.path(new=True)
        for path in (old, old + ".ics", "/calendar/x", "/calendar/None", "/calendar/.ics"):
            self.assertEqual(self.client.get(path).status_code, 404, path)
        self.assertEqual(self.client.get(new + ".ics").status_code, 200)

    def test_the_token_stays_out_of_the_log(self):
        self.out.keep_out_of_logs()
        logger = logging.getLogger("uvicorn.access")
        with self.assertLogs(logger, "INFO") as logs:
            for path in ("/calendar/SECRET.ics", "/cron/tick"):
                logger.info('%s - "%s %s HTTP/%s" %d', "1.2.3.4", "GET", path, "1.1", 200)
        self.assertNotIn("SECRET", str(logs.output))
        self.assertIn("/cron/tick", logs.output[1])

    def test_the_command_gives_the_button_and_says_if_it_worked(self):
        sent = self.say("/calendar")
        self.assertEqual(sent["reply_markup"]["inline_keyboard"][0][0]["url"], self.out.page_url(self.u))
        self.client.get(self.path() + ".ics")
        self.assertIn("last fetched them Mon 28 Dec 08:00", self.say("/calendar")["text"])
        old = self.path()
        self.say("/calendar reset")
        self.assertNotEqual(self.path(), old)

    # --- what the user ran into -----------------------------------------------------

    def test_a_finished_todo_is_shown_to_the_model_as_finished(self):
        todo = self.ts.add_todo(self.u, "RA additions", due_date="2026-12-28", due_time="09:00", notes="scheduled for tomorrow")["id"]
        self.tap(f"t:d:{todo}")
        self.say("with the ra additions i also completed the groupings", "Nice.")
        context = self.prompts[0][1]["content"]
        self.assertIn(f"### JUST FINISHED (done, in the log)\n- #{todo} RA additions, Mon 08:00", context)
        self.forward(days=2)
        self.say("hi", "Hey.")
        self.assertNotIn("JUST FINISHED", self.prompts[0][1]["content"])

    def test_what_was_just_finished_is_not_added_again(self):
        todo = self.ts.add_todo(self.u, "RA additions")["id"]
        self.ts.complete_todo(self.u, todo)
        both = [("add_todo", {"title": "RA additions"}), ("add_todo", {"title": "Notification groupings"})]
        self.say("with the ra additions i also completed the groupings", both, "Logged.")
        self.assertIn("already done", self.prompts[1][-2]["content"])
        self.assertEqual([t["title"] for t in self.ts.find_todos(self.u)], ["Notification groupings"])
        from app import checkin
        from app.services import chat_history_service
        chat_history_service.add_chat_message(self.u, "assistant", checkin.message(self.u, "day", self.now))
        self.say("done with ra, now laundry", [("save_plan", {"items": [{"title": "RA additions"}, {"title": "Laundry"}]})], "Laundry it is.")
        self.assertEqual({t["title"] for t in self.ts.find_todos(self.u)}, {"Notification groupings", "Laundry"})
        self.say("add ra additions again", [("add_todo", {"title": "RA additions"})], "Back on.")
        self.assertIn("RA additions", {t["title"] for t in self.ts.find_todos(self.u)})

    def test_a_one_off_never_becomes_a_daily_message(self):
        args = {"name": "Bot test reminder", "time_of_day": "11:57", "instruction": "Reminder: test the bot"}
        for text, saved in (("remind me at 11:57 to test the bot", 0), ("remind me about everything at 9", 0), ("roz 11:57 pe yaad dilana", 1),
                            ("every day at 11:57 tell me to test", 2), ("on mondays at 9 send me my plan", 3), ("mon and thu at 9 send me my plan", 4)):
            self.say(text, [("add_schedule", args)], "Ok.")
            self.assertEqual(len(self.ss.list_schedules(self.u)), saved, text)
            self.say("thanks, that's great to know", "Sure.")  # so the message before says nothing about repeating

    def test_a_scheduled_message_can_be_stopped_with_a_tap(self):
        from app import delivery
        s = self.ss.add_schedule(self.u, "Water", "08:30", "Drink water")
        self.forward(minutes=30)
        with self.model("Drink something."):
            delivery.tick()
        stop = f"s:p:{s['id']}"
        self.assertIn(("Stop sending this", stop), buttons(self.sent[-1]["reply_markup"]))
        toast, left = self.tap(stop, self.sent[-1])
        self.assertIn("Stopped", toast)
        self.assertEqual(left, [])
        self.tap(stop, self.sent[-1])
        self.assertFalse(self.ss.list_schedules(self.u)[0]["enabled"])
        self.tap("s:p:9999")

    def test_the_old_test_reminder_is_removed_once(self):
        from app import db_service
        keep = self.ss.add_schedule(self.u, "Water", "09:00", "x")["id"]
        self.ss.add_schedule(self.u, "Bot test reminder", "11:57", "Reminder: test the bot")
        with db_service.tx() as cur:
            cur.execute("DELETE FROM app_migrations WHERE name = 'drop_test_reminder_v1'")
        db_service.init_db()
        self.assertEqual([s["id"] for s in self.ss.list_schedules(self.u)], [keep])
