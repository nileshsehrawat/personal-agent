"""The questions that open the day and the week, and what happens with the answers."""
from datetime import datetime, timedelta

from tests.base import DbTest, buttons

SUNDAY = datetime(2027, 1, 3, 19, 0)


class CheckIn(DbTest):
    def setUp(self):
        super().setUp()
        from app import delivery
        from app.services import plan_service, schedule_service, todo_service
        self.delivery, self.ps, self.ss, self.ts = delivery, plan_service, schedule_service, todo_service

    def add(self, ask):
        self.ss.add_schedule(self.u, **next(s for s in self.ss.DEFAULT_SCHEDULES if s.get("ask") == ask))

    def test_the_morning_asks_and_brings_up_nothing_old(self):
        self.ts.add_todo(self.u, "Old thing", due_date="2026-12-26")
        self.ts.add_todo(self.u, "Someday")
        self.ts.complete_todo(self.u, self.ts.add_todo(self.u, "Finished")["id"])
        self.add("day")
        self.forward(hours=1)
        self.delivery.tick()  # no AI: a call would fail here
        self.delivery.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0]["text"].endswith("?"), self.sent[0]["text"])

    def test_the_morning_shows_what_was_planned_for_today(self):
        self.ts.add_todo(self.u, "Standup_x", due_date="2026-12-28", due_time="11:00", kind="event")
        self.ts.add_todo(self.u, "Pay rent", due_date="2026-12-28")
        self.ts.add_todo(self.u, "Tomorrow's", due_date="2026-12-29")
        self.add("day")
        self.forward(hours=1)
        self.delivery.tick()
        text = self.sent[0]["text"]
        self.assertIn("- 11:00 Standup", text)
        self.assertIn("- Pay rent", text)
        self.assertNotIn("Tomorrow", text)

    def test_sunday_asks_about_the_coming_week(self):
        self.now = SUNDAY - timedelta(minutes=5)
        for title, day in (("Overdue", "2026-12-30"), ("Dentist", "2027-01-06"), ("Far away", "2027-01-11")):
            self.ts.add_todo(self.u, title, due_date=day)
        self.add("week")
        self.now = SUNDAY
        self.delivery.tick()
        text = self.sent[0]["text"]
        self.assertIn("next week", text.lower())
        self.assertIn("- Wed Dentist", text)
        self.assertNotIn("Overdue", text)
        self.assertNotIn("Far away", text)

    def test_the_agent_sees_the_question_with_the_answer(self):
        self.add("day")
        self.forward(hours=1)
        self.delivery.tick()
        self.say("dsa and laundry", "On it.")
        self.assertIn({"role": "assistant", "content": self.sent[0]["text"]}, self.prompts[0])

    def ask(self, kind, now):
        self.now = now - timedelta(minutes=1)
        self.add(kind)
        self.now = now
        self.delivery.tick()

    def due(self):
        return {t["title"]: " ".join(filter(None, (f"{t['due_date']:%a %d}", t["due_time"] and f"{t['due_time']:%H:%M}")))
                for t in self.ts.find_todos(self.u) if t["due_date"]}

    def test_an_answer_is_saved_in_one_call_and_listed_with_buttons(self):
        toc = self.ts.add_todo(self.u, "Complete TOC lectures", due_date="2026-12-26", due_time="08:00")["id"]
        self.ts.add_todo(self.u, "Do laundry")
        self.ask("day", datetime(2026, 12, 28, 9))
        sent = self.say("toc, laundry and call Raj at 7", [("save_plan", {"items": [
            {"title": "TOC", "todo_id": f"#{toc}"}, {"title": "Finish 1 laundry"}, {"title": "Call Raj", "time": "07:00", "day": "today"}]})], "TOC first.")
        self.assertIn("get done today", next(m["content"] for m in self.prompts[0] if "You asked the user" in m["content"]))
        self.assertEqual(self.due(), {"Complete TOC lectures": "Mon 28", "Do laundry": "Mon 28", "Call Raj": "Mon 28 19:00"})
        self.assertTrue(sent["text"].startswith("TOC first."))
        self.assertEqual({d for _, d in buttons(sent["reply_markup"])}, {f"c:d:{toc}", f"c:d:{toc + 1}", f"c:d:{toc + 2}", "c:m:0"})
        self.say("undo", [("undo_last_change", {})], "Undone.")
        self.assertEqual(self.due(), {"Complete TOC lectures": "Sat 26 08:00"})

    def test_a_week_is_spread_out(self):
        from app.services import routine_service
        routine_service.set_routine(self.u, "Office", "work", "weekdays", "09:00", "17:30")
        self.ask("week", SUNDAY)
        sent = self.say("dsa 3 times, dentist wed 5pm, laundry, resume, deploy, a talk", [("save_plan", {"minutes_a_day": 90, "items": [
            {"title": "DSA", "times": 3}, {"title": "Dentist", "day": "wed", "time": "17:00", "kind": "event"},
            {"title": "Laundry"}, {"title": "Resume", "minutes": 90}, {"title": "Deploy", "area": "Work"}, {"title": "Prepare talk"}]})], "Busy one.")
        due = self.due()
        self.assertEqual((len(due), due["Dentist"]), (5, "Wed 06 17:00"))
        days = [due[t] for t in ("Laundry", "Resume", "Deploy", "Prepare talk")]
        self.assertEqual(len(set(days)), 4, due)
        self.assertNotIn(due["Deploy"][:3], ("Sat", "Sun"))
        self.assertTrue(all("04" <= d[-2:] <= "10" for d in days), due)
        self.assertIn("Add to my todos", str(sent["reply_markup"]))  # the sessions wait for a tap
        self.assertIn("Laundry", self.sent[-2]["text"])

    def test_one_unclear_item_does_not_lose_the_others(self):
        self.ask("day", datetime(2026, 12, 28, 9))
        self.say("rent, and the call at 8am", [("save_plan", {"items": [{"title": "Pay rent"}, {"title": "Call", "time": "08:00"}, {"title": "Trip", "day": "someday"}]})], "Hm.")
        self.assertEqual(self.due(), {"Pay rent": "Mon 28"})
        self.assertIn("already passed", self.prompts[-1][-1]["content"])
        self.assertIn("Unclear day", self.prompts[-1][-1]["content"])

    def test_the_model_sees_the_fields_of_an_item(self):
        from app.agent.registry import registry
        spec = registry.specs(["save_plan"])[0]["function"]["parameters"]
        self.assertLessEqual({"title", "day", "time", "times"}, set(spec["properties"]["items"]["items"]["properties"]))
        self.assertNotIn("$", str(registry.specs(registry.names())))

    def test_only_an_answer_can_be_a_plan(self):
        self.say("hi", [("save_plan", {"items": [{"title": "x"}]})], "Hey.")
        self.assertEqual(self.ts.find_todos(self.u), [])
        self.ask("day", datetime(2026, 12, 28, 9))
        for n in range(2):
            self.say(f"chat {n}", "Yes.")
        self.say("add milk", "Ok.")
        self.assertNotIn("You asked the user", str(self.prompts[0]))

    def test_a_failed_question_is_asked_again(self):
        self.add("day")
        self.forward(hours=1)
        self.telegram_up = False
        self.delivery.tick()
        self.telegram_up = True
        self.forward(minutes=6)
        self.delivery.tick()
        self.assertEqual(len(self.sent), 1)

    def test_this_week_said_on_sunday_evening_is_the_coming_one(self):
        from app.agent.prompts import get_context
        self.now = SUNDAY
        self.assertIn("up to Sunday 2027-01-10", get_context(self.u))
        self.say("gym 3 times this week", [("plan_sessions", {"name": "Gym", "times": 3, "week": "this"})], "Here.")
        self.assertEqual({d["monday"].isoformat() for d in self.ps._drafts(self.u)}, {"2027-01-04"})
        self.now = SUNDAY.replace(hour=10)
        self.assertNotIn("Sunday evening", get_context(self.u))

    def test_asking_for_other_contents_makes_it_a_brief(self):
        self.add("day")
        s = self.ss.list_schedules(self.u)[0]
        self.assertEqual(self.ss.update_schedule(self.u, s["id"], time_of_day="08:30", instruction=s["instruction"])["ask"], "day")
        self.assertIsNone(self.ss.update_schedule(self.u, s["id"], instruction="List my overdue todos")["ask"])
        self.now = self.now.replace(hour=8, minute=30)
        with self.model("Two overdue."):
            self.delivery.tick()
        self.assertEqual(self.sent[0]["text"], "Two overdue.")

    def test_old_briefs_become_questions_at_their_own_time(self):
        from app import db_service
        self.ss.add_schedule(self.u, "Morning brief", "10:15", "Send my morning brief.", todo_buttons=True)
        self.ss.add_schedule(self.u, "Weekly review", "20:00", "Send my weekly review.", days="sun", todo_buttons=True)
        self.ss.add_schedule(self.u, "Water", "11:57", "Drink water")
        with db_service.tx() as cur:
            db_service._ask_instead_of_brief(cur)
        self.assertEqual([(s["name"], str(s["time_of_day"]), s["ask"], s["todo_buttons"]) for s in self.ss.list_schedules(self.u)],
                         [("Morning question", "10:15:00", "day", False), ("Water", "11:57:00", None, False), ("Week ahead", "20:00:00", "week", False)])

    def test_a_late_message_says_so(self):
        self.ss.add_schedule(self.u, "Water", "09:00", "Drink water")
        self.forward(hours=3)
        with self.model("Glass of water."):
            self.delivery.tick()
        self.assertEqual(self.sent[0]["text"], "This was for 09:00, but I was offline.\n\nGlass of water.")

    def test_scheduled_messages_never_see_the_chat_examples(self):
        from app.agent.prompts import RULES, SCHEDULED_RULES
        self.assertIn("I'll nudge you at 4", RULES)
        self.assertNotIn("I'll nudge you at 4", SCHEDULED_RULES)
