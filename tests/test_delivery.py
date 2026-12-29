import threading
from datetime import datetime, timedelta
from unittest.mock import patch

from tests.base import DbTest, NOW, buttons, rate_limited


class Schedules(DbTest):
    def setUp(self):
        super().setUp()
        from app import delivery
        from app.services import schedule_service, todo_service
        self.ss, self.ts, self.delivery = schedule_service, todo_service, delivery

    def next(self):
        return self.ss.list_schedules(self.u)[0]["next_run_at"]

    def test_runs_once_a_day_and_records_the_next(self):
        self.ss.add_schedule(self.u, "Brief", "09:00", "Send it")
        self.delivery.tick()
        self.assertEqual(self.sent, [])
        self.forward(hours=1)
        with self.model("Morning. Quiet day."):
            self.delivery.tick()
            self.delivery.tick()
        self.assertEqual([m["text"] for m in self.sent], ["Morning. Quiet day."])
        self.assertEqual(self.next(), datetime(2026, 12, 29, 9))

    def test_no_ai_falls_back_to_the_plain_list(self):
        self.ts.add_todo(self.u, "Pay rent", due_date="2026-12-28")
        self.ss.add_schedule(self.u, "Brief", "09:00", "Send it", todo_buttons=True)
        self.forward(hours=1)
        with self.model(rate_limited()):
            self.delivery.tick()
        self.assertIn("Pay rent", self.sent[0]["text"])
        self.assertNotIn("limit", self.sent[0]["text"])

    def test_a_brief_has_buttons_for_what_it_lists(self):
        ids = [self.ts.add_todo(self.u, title, due_date=day)["id"] for title, day in (("Today", "2026-12-28"), ("Next", "2027-01-05"), ("Done", None))]
        self.ts.complete_todo(self.u, ids[2])
        self.ss.add_schedule(self.u, "Review", "09:00", "Send it", todo_buttons=True)
        self.forward(hours=1)
        for said, expected in ((f"- #{ids[1]} Next\n- #{ids[2]} Done", [ids[1]]), ("Just the one today.", [ids[0]]), (rate_limited(), [ids[0]])):
            with self.model(said):
                self.delivery.tick()
            message = self.sent[-1]
            self.assertEqual([d for _, d in buttons(message["reply_markup"]) if d != "c:m:0" and d[:2] != "s:"], [f"c:d:{i}" for i in expected])
            for i in expected:
                self.assertIn(f"#{i}<", message["text"])
            self.forward(days=1)

    def test_failed_send_is_retried(self):
        self.ts.add_todo(self.u, "Pay rent", due_date="2026-12-28")
        self.ss.add_schedule(self.u, "Evening", "09:00", "Still open.", checklist=True)
        self.forward(hours=1)
        self.telegram_up = False
        self.delivery.tick()
        self.telegram_up = True
        self.forward(minutes=6)
        self.delivery.tick()
        self.assertEqual(len(self.sent), 1)

    def test_very_late_is_skipped_until_next_time(self):
        self.ss.add_schedule(self.u, "Brief", "09:00", "Send it")
        self.forward(hours=5)
        self.delivery.tick()
        self.assertEqual((self.sent, self.next()), ([], datetime(2026, 12, 29, 9)))

    def test_editing_the_time_the_same_evening(self):
        self.now = NOW.replace(hour=20)
        s = self.ss.add_schedule(self.u, "x", "09:00", "y")
        self.assertEqual(s["next_run_at"], datetime(2026, 12, 29, 9))
        self.assertEqual(self.ss.update_schedule(self.u, s["id"], time_of_day="21:00")["next_run_at"], datetime(2026, 12, 28, 21))

    def test_just_before_midnight(self):
        self.ss.add_schedule(self.u, "x", "23:58", "Still open.", checklist=True)
        self.ts.add_todo(self.u, "a", priority="urgent")
        self.now = datetime(2026, 12, 29, 0, 2)
        self.delivery.tick()
        self.assertEqual((len(self.sent), self.next()), (1, datetime(2026, 12, 29, 23, 58)))

    def test_checklist_is_silent_when_nothing_is_open(self):
        self.ss.add_schedule(self.u, "Evening", "09:00", "Still open.", checklist=True)
        self.forward(hours=1)
        self.delivery.tick()
        self.assertEqual((self.sent, self.next()), ([], datetime(2026, 12, 29, 9)))

    def test_repeating_chore_moves_yesterdays_along(self):
        self.ss.add_schedule(self.u, "Dog", "09:00", "Bowl time.", todo_title="Feed the dog")
        for _ in range(2):
            self.forward(hours=1) if self.now == NOW else self.forward(days=1)
            self.delivery.tick()
        self.assertEqual([m["text"].split("\n")[0] for m in self.sent], ["Bowl time."] * 2)
        self.assertEqual(len(self.ts.find_todos(self.u)), 1)

    def test_a_chore_does_not_wait_for_a_brief(self):
        self.ss.add_schedule(self.u, "Meds", "09:00", "Meds.", todo_title="Take meds")
        self.forward(hours=1)
        done = threading.Event()
        with self.delivery._tick_lock:  # as if a brief is being written
            t = threading.Thread(target=lambda: (self.delivery.tick(), done.set()))
            t.start()
            for _ in range(100):
                if self.sent:
                    break
                done.wait(0.05)
            self.assertEqual((len(self.sent), done.is_set()), (1, False))
        t.join()

    def test_a_late_chore_is_still_sent(self):
        self.ss.add_schedule(self.u, "Meds", "09:00", "Meds.", todo_title="Take meds")
        self.forward(minutes=67)
        self.delivery.tick()
        self.assertEqual(len(self.sent), 1)
        self.ss.add_schedule(self.u, "Lock", "23:58", "Doors.", todo_title="Lock up")
        self.now = datetime(2026, 12, 29, 0, 1)
        self.delivery.tick()
        self.assertEqual((len(self.sent), str(self.ts.find_todos(self.u, text="lock")[0]["due_date"])), (2, "2026-12-28"))

    def test_a_retry_needs_no_new_ai_call(self):
        self.ss.add_schedule(self.u, "Brief", "09:00", "Send it")
        self.forward(hours=1)
        self.telegram_up = False
        with self.model("Morning."):
            self.delivery.tick()
            self.telegram_up = True
            self.forward(minutes=6)
            self.delivery.tick()
        self.assertEqual([m["text"] for m in self.sent], ["Morning."])

    def test_what_the_old_version_saved_is_picked_up(self):
        from app.db_service import tx
        from app.services import maintenance
        t = self.ts.add_todo(self.u, "x", **self.at(60))
        self.ss.add_schedule(self.u, "y", "09:00", "z")
        with tx() as cur:
            cur.execute("UPDATE todos SET remind_at = NULL")
            cur.execute("UPDATE schedules SET next_run_at = NULL")
        maintenance.fill_missing()
        self.assertEqual((self.ts.get_todo(self.u, t["id"])["remind_at"], self.next()), (NOW + timedelta(hours=1),) * 2)

    def test_reopened_after_its_time_is_not_late(self):
        t = self.ts.add_todo(self.u, "x", **self.at(60))
        self.ts.complete_todo(self.u, t["id"])
        self.forward(hours=3)
        self.ts.reopen_todo(self.u, t["id"])
        self.delivery.tick()
        self.assertEqual(self.sent, [])

    def test_a_blocked_bot_is_not_retried(self):
        from types import SimpleNamespace as NS
        from app import telegram_service
        self.ts.add_todo(self.u, "x", **self.at(0))
        with patch.object(telegram_service, "_post", return_value=NS(status_code=403, ok=False)) as post:
            self.delivery.tick()
            self.forward(minutes=5)
            self.delivery.tick()
        self.assertEqual(post.call_count, 1)

    def test_a_wrong_token_keeps_the_reminder(self):
        from types import SimpleNamespace as NS
        from app import telegram_service
        t = self.ts.add_todo(self.u, "x", **self.at(0))
        with patch.object(telegram_service, "_post", return_value=NS(status_code=404, ok=False)):
            self.delivery.tick()
        self.assertIsNone(self.ts.get_todo(self.u, t["id"])["reminded_at"])
        self.forward(minutes=5)
        self.delivery.tick()
        self.assertEqual(len(self.sent), 1)

    def test_regular_rounds_are_spaced(self):
        with patch.object(self.delivery, "_last_round", None), patch.object(self.delivery, "send_due_reminders", return_value=0) as send:
            self.delivery.tick(regular=True)
            self.forward(minutes=5)
            self.delivery.tick(regular=True)
            self.assertEqual(send.call_count, 1)
            self.forward(minutes=5)
            self.delivery.tick(regular=True)
            self.assertEqual(send.call_count, 2)


class Timer(DbTest):
    def test_arms_for_near_and_overdue_items(self):
        from app import delivery
        from app.services import todo_service

        def delay():
            self.real_arm()
            timer = delivery._timer
            if timer:
                timer.cancel()
            return timer and round(timer.interval)
        self.assertIsNone(delay())
        far = todo_service.add_todo(self.u, "far", **self.at(120))
        self.assertIsNone(delay())
        todo_service.update_todo(self.u, far["id"], **self.at(5))
        self.assertIn(delay(), (300, 301))
        self.forward(minutes=6)
        self.assertEqual(delay(), 60)
        with patch.object(delivery, "next_due_at", side_effect=RuntimeError):
            self.assertEqual(delay(), 60)


class Inbox(DbTest):
    def setUp(self):
        super().setUp()
        from app import inbox
        self.inbox, self.handled = inbox, []
        self.enterContext(patch("app.handlers.digest_chat"))
        self.enterContext(patch.dict(inbox._handle, {"message": lambda p: self.handled.append(p["text"])}))

    def put(self, update_id, text):
        self.inbox.store(update_id, "message", {"chat_id": self.chat, "text": text})

    def test_in_order_and_once(self):
        self.put(2, "second")
        self.put(1, "first")
        self.put(2, "second")
        self.assertEqual(self.inbox.work_through("message"), 2)
        self.put(1, "first")
        self.inbox.work_through("message")
        self.assertEqual(self.handled, ["first", "second"])

    def test_two_workers_never_share_one(self):
        for n in range(20):
            self.put(n, str(n))
        threads = [threading.Thread(target=self.inbox.work_through, args=("message",)) for _ in range(3)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(self.handled, key=int), [str(n) for n in range(20)])

    def test_stopping_leaves_the_rest_stored(self):
        self.put(1, "a")
        self.put(2, "b")
        with patch.dict(self.inbox._handle, {"message": lambda p: (self.handled.append(p["text"]), self.inbox.finish_up())}):
            self.inbox.work_through("message")
        self.inbox._stopping.clear()
        self.assertEqual(self.handled, ["a"])
        self.assertEqual(self.inbox.work_through("message"), 1)

    def test_a_database_blip_is_not_an_interruption(self):
        finish, calls = self.inbox._finish, []

        def flaky(update_id):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError
            finish(update_id)
        self.put(1, "a")
        with patch.object(self.inbox, "_finish", flaky):
            self.inbox.work_through("message")
        self.forward(minutes=6)
        self.inbox.recover()
        self.assertEqual(self.sent, [])

    def test_failure_does_not_block_the_next(self):
        def handle(p):
            if p["text"] == "bad":
                raise RuntimeError
            self.handled.append(p["text"])
        with patch.dict(self.inbox._handle, {"message": handle}):
            self.put(1, "bad")
            self.put(2, "good")
            self.inbox.work_through("message")
        self.assertEqual(self.handled, ["good"])

    def test_interrupted_by_a_restart(self):
        self.put(1, "add milk")
        self.put(2, "waiting")
        self.inbox._take("message")
        self.inbox.recover()
        self.assertEqual(self.sent, [])  # may still be running
        self.forward(minutes=6)
        with patch.object(self.inbox, "_in_progress", {1}):
            self.inbox.recover()  # slow, but not interrupted
        self.telegram_up = False
        self.inbox.recover()
        self.telegram_up = True
        self.assertEqual(self.sent, [])
        self.forward(minutes=6)
        self.inbox.recover()
        self.inbox.recover()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("add milk", self.sent[0]["text"])
        self.inbox.work_through("message")
        self.assertEqual(self.handled, ["waiting"])

    def answer(self, *script):
        """Handles one real message with a faked model."""
        from app import handlers
        self.inbox.store(1, "message", {"chat_id": self.chat, "text": "add milk", "username": "t"})
        with self.model(*script), patch.dict(self.inbox._handle, {"message": self.inbox._on_message}):
            self.inbox.work_through("message")
        return handlers

    def row(self):
        from app.db_service import tx
        with tx() as cur:
            cur.execute("SELECT * FROM inbox WHERE update_id = 1")
            return cur.fetchone()

    def test_an_answer_telegram_missed_is_sent_later_with_its_buttons(self):
        from app.services import todo_service
        self.telegram_up = False
        self.answer([("add_todo", {"title": "Milk"})], "On it:\n- #1 Milk")
        self.assertIsNone(self.row()["done_at"])
        self.telegram_up = True
        self.inbox.recover()
        self.assertEqual(self.sent, [])  # another process may be sending it
        for _ in range(2):
            self.forward(minutes=6)
            self.inbox.recover()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("On it:", self.sent[0]["text"])
        self.assertEqual(buttons(self.sent[0]["reply_markup"])[0][1], "c:d:1")
        self.assertEqual((len(todo_service.find_todos(self.u)), self.row()["reply"], self.row()["payload"]), (1, None, None))

    def test_only_the_missing_part_of_an_answer_is_sent_again(self):
        from app import handlers
        replies = [{"text": "one", "reply_markup": None}, {"text": "two", "reply_markup": None}]
        self.inbox.store(1, "message", {"chat_id": self.chat, "text": "x"})
        with patch.object(handlers, "_answer", return_value=replies), patch.object(handlers, "send_message", side_effect=[True, False]), \
             patch.dict(self.inbox._handle, {"message": self.inbox._on_message}):
            self.inbox.work_through("message")
        self.forward(minutes=6)
        self.inbox.recover()
        self.assertEqual([m["text"] for m in self.sent], ["two"])

    def test_killed_before_it_was_marked_as_sent(self):
        class Killed(BaseException):
            pass
        with patch.object(self.inbox, "_close", side_effect=Killed), self.assertRaises(Killed):
            self.answer("Milk noted.")
        self.inbox._in_progress.clear()  # a new process
        self.forward(minutes=6)
        self.inbox.recover()
        self.assertEqual([m["text"] for m in self.sent], ["Milk noted."] * 2)
        self.assertIsNotNone(self.row()["done_at"])

    def test_the_database_was_away_when_it_was_done(self):
        with patch.object(self.inbox, "_finish", side_effect=RuntimeError), patch.object(self.inbox.time, "sleep"):
            self.answer("Milk noted.")
        self.assertIsNone(self.row()["done_at"])
        self.inbox.recover()
        self.assertIsNotNone(self.row()["done_at"])
        self.assertEqual([m["text"] for m in self.sent], ["Milk noted."])

    def test_an_old_answer_is_not_sent(self):
        self.telegram_up = False
        self.answer("You're free today.")
        self.telegram_up = True
        self.forward(hours=3)
        self.inbox.recover()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("couldn't finish answering", self.sent[0]["text"])

    def test_a_summary_holds_up_nobody_and_runs_alone(self):
        started, release, running, most = threading.Event(), threading.Event(), [], []

        def digest(user_id):
            running.append(1)
            most.append(len(running))
            started.set()
            release.wait(10)
            running.pop()
        second = threading.Event()
        with patch("app.handlers.digest_chat", digest), \
             patch.dict(self.inbox._handle, {"message": lambda p: second.set() if p["text"] == "b" else None}):
            stop = threading.Event()
            threads = self.inbox.start(stop)
            try:
                self.put(1, "a")
                self.assertTrue(started.wait(10))
                self.put(2, "b")
                self.assertTrue(second.wait(10))  # while the first summary is still being written
            finally:
                stop.set()
                self.inbox.finish_up()
                release.set()
                [t.join(10) for t in threads]
                self.inbox._stopping.clear()
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(max(most), 1)

    def test_an_interrupted_tap_runs_again(self):
        taps = []
        self.inbox.store(5, "tap", {"id": "1"})
        self.inbox._take("tap")
        self.forward(minutes=6)
        self.inbox.recover()
        with patch.dict(self.inbox._handle, {"tap": taps.append}):
            self.inbox.work_through("tap")
        self.assertEqual(len(taps), 1)


class KeepAlive(DbTest):
    def test_awake_by_day_and_only_as_needed_at_night(self):
        from app import keepalive
        from app.services import schedule_service, todo_service
        night = datetime(2026, 12, 29, 1, 0)
        self.assertTrue(keepalive.is_needed(datetime(2026, 12, 28, 8, 0)))
        self.assertFalse(keepalive.is_needed(night))
        with patch.object(schedule_service, "next_due_at", return_value=datetime(2026, 12, 29, 8, 30)):
            self.assertFalse(keepalive.is_needed(night))
        with patch.object(schedule_service, "next_due_at", return_value=datetime(2026, 12, 29, 7, 30)):
            self.assertTrue(keepalive.is_needed(night))
        todo_service.add_todo(self.u, "run", due_date="2026-12-29", due_time="06:30")
        self.assertTrue(keepalive.is_needed(night))

    def test_one_failing_step_does_not_stop_the_others(self):
        from app import keepalive
        with patch.object(keepalive.inbox, "recover", side_effect=RuntimeError), \
             patch.object(keepalive.delivery, "tick") as tick, patch.object(keepalive, "_ping") as ping:
            keepalive.beat()
        self.assertEqual((tick.call_count, ping.call_count), (1, 1))


class Maintenance(DbTest):
    def test_old_rows_go_recent_ones_stay(self):
        from app.db_service import tx
        from app.services import maintenance, todo_service
        todo_service.add_todo(self.u, "x")
        self.forward(days=6)
        todo_service.add_todo(self.u, "y")
        self.forward(days=2)
        maintenance.cleanup()
        with tx() as cur:
            cur.execute("SELECT count(*) AS n FROM todo_events")
            self.assertEqual(cur.fetchone()["n"], 1)
        self.assertEqual(len(todo_service.find_todos(self.u)), 2)
        self.assertEqual(self.now - NOW, timedelta(days=8))
