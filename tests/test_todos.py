"""Needs an empty throwaway Postgres: TEST_DATABASE_URL=postgresql://... python -m unittest discover -s tests -t ."""
import os
import unittest
from datetime import timedelta
from unittest.mock import patch

TEST_DB = os.getenv("TEST_DATABASE_URL")
if TEST_DB:
    from app import scheduler
    from app.config import now_local
    from app.db_service import get_connection, init_db
    from app.services import schedule_service as ss, todo_service as ts, user_service


@unittest.skipUnless(TEST_DB, "TEST_DATABASE_URL not set")
class Todos(unittest.TestCase):
    chat = 9000

    @classmethod
    def setUpClass(cls):
        from app import db_service
        if db_service.DATABASE_URL != TEST_DB:
            raise RuntimeError("Refusing to run: the app loaded another database. Use: python -m unittest discover -s tests -t .")
        init_db()

    def setUp(self):
        Todos.chat += 1
        self.u = user_service.get_or_create_user(Todos.chat, "t")
        for s in ss.list_schedules(self.u):
            ss.delete_schedule(self.u, s["id"])
        self.now = now_local()

    def tearDown(self):
        for t in ts.find_todos(self.u, status="all"):
            ts.delete_todo(self.u, t["id"])
        if scheduler._timer:
            scheduler._timer.cancel()

    def at(self, minutes):
        d = self.now + timedelta(minutes=minutes)
        return {"due_date": str(d.date()), "due_time": d.strftime("%H:%M")}

    def due(self):
        return [t["id"] for t in ts.due_for_reminder() if t["user_id"] == self.u]

    def test_reminder_timing(self):
        exact = ts.add_todo(self.u, "exact", remind_before=0, **self.at(20))
        plain = ts.add_todo(self.u, "plain", **self.at(90))
        lead = ts.add_todo(self.u, "lead", kind="event", **self.at(90))
        close = ts.add_todo(self.u, "close", kind="event", **self.at(10))
        self.assertEqual((exact["remind_before"], plain["remind_before"], lead["remind_before"], close["remind_before"]), (0, 0, 30, 0))
        self.assertEqual(self.due(), [])
        now = ts.add_todo(self.u, "now", remind_before=0, **self.at(0))
        self.assertEqual(self.due(), [now["id"]])

    def test_repeat_add_returns_same_todo(self):
        a = ts.add_todo(self.u, "Call mom", **self.at(60))
        self.assertEqual(ts.add_todo(self.u, "call mom", **self.at(60))["id"], a["id"])
        self.assertNotEqual(ts.add_todo(self.u, "Call mom")["id"], a["id"])

    def test_moving_keeps_exact_reminder(self):
        t = ts.add_todo(self.u, "x", remind_before=0, **self.at(60))
        self.assertEqual(ts.update_todo(self.u, t["id"], **self.at(120))["remind_before"], 0)

    def test_snooze_reminds_at_new_time(self):
        t = ts.add_todo(self.u, "x", **self.at(0))
        ts.claim_reminder(t["id"])
        s = ts.snooze_todo(self.u, t["id"], hours=1)
        self.assertEqual((s["remind_before"], s["reminded_at"]), (0, None))

    def test_past_event_is_over_not_overdue(self):
        ts.add_todo(self.u, "meeting", kind="event", **self.at(-60))
        task = ts.add_todo(self.u, "task", **self.at(-60))
        nxt = ts.add_todo(self.u, "demo", kind="event", **self.at(60))
        self.assertEqual({t["id"] for t in ts.find_todos(self.u)}, {task["id"], nxt["id"]})
        self.assertEqual([t["id"] for t in ts.actionable_todos(self.u)], [task["id"]])

    def test_done_has_no_overdue_label(self):
        t = ts.add_todo(self.u, "old", due_date=str(self.now.date() - timedelta(days=180)))
        self.assertIn("overdue", ts.due_label(t))
        self.assertIsNone(ts.due_label(ts.complete_todo(self.u, t["id"])))

    def test_tags_notes_undo(self):
        t = ts.add_todo(self.u, "Fix `get_user_by_id`", tags=["#Bug", "bug", "API"], notes="line 1")
        self.assertEqual(t["tags"], ["bug", "api"])
        self.assertEqual(len(ts.find_todos(self.u, tag="BUG")), 1)
        self.assertEqual(ts.update_todo(self.u, t["id"], append_note="line 2")["notes"], "line 1\nline 2")
        ts.delete_todo(self.u, t["id"])
        ts.undo_last(self.u)
        back = ts.get_todo(self.u, t["id"])
        self.assertEqual((back["tags"], back["notes"]), (["bug", "api"], "line 1\nline 2"))

    def test_timer_armed_only_for_near_items(self):
        def armed(minutes):
            with patch.object(ts, "next_reminder_at", return_value=now_local() + timedelta(minutes=minutes)), \
                 patch.object(ss, "next_schedule_at", return_value=None):
                scheduler.arm()
            return scheduler._timer

        self.assertIsNone(armed(120))
        self.assertLessEqual(armed(5).interval, 301)

    def test_next_reminder_at(self):
        t = ts.add_todo(self.u, "soon", remind_before=0, **self.at(1))
        self.assertLessEqual(ts.next_reminder_at(), now_local() + timedelta(minutes=1))
        ts.complete_todo(self.u, t["id"])

    def test_reminder_message(self):
        sent = []
        ts.add_todo(self.u, "Feed Dollar", remind_before=0, **self.at(0))
        ts.add_todo(self.u, "Standup", kind="event", remind_before=0, **self.at(0))
        with patch.object(scheduler, "send_message", lambda c, t, reply_markup=None: sent.append((t, reply_markup)) or True):
            scheduler.send_due_reminders()
            scheduler.send_due_reminders()
        got = {t.split("\n")[0]: m for t, m in sent}
        self.assertEqual(len(sent), 2)
        self.assertEqual([b["text"] for b in got["*Feed Dollar*"]["inline_keyboard"][0]], ["Done", "+1h", "Tomorrow"])
        self.assertIsNotNone(got["*Standup*"])

    def test_nudge_opens_the_reminder_and_goes_with_the_title(self):
        t = ts.add_todo(self.u, "Feed Dollar", nudge="Dollar is hungry.", **self.at(0))
        self.assertTrue(scheduler._reminder_text(t).startswith("Dollar is hungry.\n\n*Feed Dollar* · "))
        self.assertEqual(ts.update_todo(self.u, t["id"], priority="high")["nudge"], "Dollar is hungry.")
        self.assertIsNone(ts.update_todo(self.u, t["id"], title="Walk Dollar")["nudge"])

    def test_failed_send_is_retried(self):
        t = ts.add_todo(self.u, "x", remind_before=0, **self.at(0))
        with patch.object(scheduler, "send_message", return_value=False):
            self.assertEqual(scheduler.send_due_reminders(), 0)
        self.assertEqual(self.due(), [t["id"]])
        with patch.object(scheduler, "send_message", return_value=True):
            self.assertEqual((scheduler.send_due_reminders(), scheduler.send_due_reminders()), (1, 0))

    def test_repeating_chore_sends_buttons_without_ai(self):
        past = self.now - timedelta(minutes=1)
        s = ss.add_schedule(self.u, "Dollar", past.strftime("%H:%M"), "Bowl time.", todo_title="Feed Dollar")
        old = ts.add_todo(self.u, "feed dollar", due_date=str(self.now.date() - timedelta(days=1)))
        conn = get_connection()
        conn.cursor().execute("UPDATE schedules SET last_run_on = NULL WHERE id = %s", (s["id"],))
        conn.commit(); conn.close()
        sent = []
        with patch.object(scheduler, "send_message", lambda c, t, reply_markup=None: sent.append((t, reply_markup)) or True), \
             patch.object(scheduler, "run_agent", side_effect=AssertionError("no AI call expected")):
            scheduler.run_due_schedules()
            scheduler.send_due_reminders()
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0][0].startswith("Bowl time."))
        self.assertEqual(sent[0][1]["inline_keyboard"][0][0]["callback_data"], f"t:d:{old['id']}")
        self.assertEqual(len(ts.find_todos(self.u)), 1)

    def test_reminder_reuses_the_untimed_todo(self):
        gym = ts.add_todo(self.u, "Hit the gym", due_date=str(self.now.date()))
        ts.add_todo(self.u, "Finish TOC lectures", due_date=str(self.now.date()))
        t = ts.add_todo(self.u, "Go to the gym", due_date=str(self.now.date()), due_time="23:59")
        self.assertEqual((t["id"], str(t["due_time"]), t["remind_before"]), (gym["id"], "23:59:00", 0))
        self.assertNotEqual(ts.add_todo(self.u, "Pay gym fees", due_date=str(self.now.date()), due_time="23:58")["id"], gym["id"])
        self.assertEqual(len(ts.find_todos(self.u)), 3)

    def test_past_time_is_not_saved(self):
        from app.agent.executor import execute_tool
        self.assertFalse(execute_tool("add_todo", {"title": "x", **self.at(-60)}, user_id=self.u)["success"])
        self.assertTrue(execute_tool("add_todo", {"title": "x", **self.at(1)}, user_id=self.u)["success"])

    def test_checklist_taps(self):
        from app import main
        today = str(self.now.date())
        a, b = (ts.add_todo(self.u, x, due_date=today)["id"] for x in ("TOC lectures", "Gym"))
        later = ts.add_todo(self.u, "Next week", due_date=str(self.now.date() + timedelta(days=9)))["id"]
        shown = [main._checklist(self.u, [a, b, later])]

        def tap(data):
            with patch.object(main, "answer_callback") as toast, \
                 patch.object(main, "edit_buttons", lambda c, m, markup: shown.append(markup)):
                main.process_callback({"id": "1", "data": data, "message": {
                    "chat": {"id": Todos.chat}, "message_id": 1, "reply_markup": shown[-1]}})
            return toast.call_args[0][1], [r[0]["text"] for r in shown[-1]["inline_keyboard"]]

        rest = "Move the rest to tomorrow"
        self.assertEqual(tap(f"c:x:{a}"), ("Done: TOC lectures", ["✓ TOC lectures", "○ Gym", "○ Next week", rest]))
        self.assertEqual(tap(f"c:x:{a}")[1][0], "○ TOC lectures")
        tap(f"c:x:{a}")
        self.assertEqual(tap("c:m:0"), ("Moved 1 to tomorrow", ["✓ TOC lectures", "○ Gym", "○ Next week"]))
        self.assertEqual(ts.get_todo(self.u, b)["due_date"], self.now.date() + timedelta(days=1))
        self.assertEqual(ts.get_todo(self.u, later)["due_date"], self.now.date() + timedelta(days=9))

    def test_listed_todos_are_found_in_replies(self):
        from app.main import LISTED_TODO
        reply = "Two left:\n- #12 Review PR #318 (today)\n* **#7 Gym**\n1. #9 TOC\n#5 Call mom\nSee #44 too"
        self.assertEqual(LISTED_TODO.findall(reply), ["12", "7", "9", "5"])

    def test_evening_check_only_when_something_is_open(self):
        def run():
            s = ss.add_schedule(self.u, "Evening", (self.now - timedelta(minutes=1)).strftime("%H:%M"), "Still open.", checklist=True)
            conn = get_connection()
            conn.cursor().execute("UPDATE schedules SET last_run_on = NULL WHERE id = %s", (s["id"],))
            conn.commit(); conn.close()
            with patch.object(scheduler, "send_message", return_value=True) as send, \
                 patch.object(scheduler, "run_agent", side_effect=AssertionError("no AI call expected")):
                scheduler.run_due_schedules()
            return send.call_count
        self.assertEqual(run(), 0)
        ts.add_todo(self.u, "TOC", due_date=str(self.now.date()))
        self.assertEqual(run(), 1)


if __name__ == "__main__":
    unittest.main()
