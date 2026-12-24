"""Planning end to end: the model picks a tool, code does the maths, buttons save it."""
from datetime import date, datetime, time, timedelta

from tests.base import DbTest, NOW, buttons


class Planning(DbTest):
    def setUp(self):
        super().setUp()
        from app.services import habit_service, plan_service, routine_service, todo_service
        self.hs, self.ps, self.rs, self.ts = habit_service, plan_service, routine_service, todo_service

    def office(self):
        self.rs.set_routine(self.u, "Office", "work", "weekdays", "09:00", "17:30")

    def gym(self, times=4, **options):
        return self.ps.propose(self.u, "gym", times, **options)

    def sessions(self):
        return [f"{t['due_date']:%a} {t['due_time']:%H:%M}" for t in self.ts.find_todos(self.u) if t["habit_id"]]

    def goal(self):
        return self.hs.list_habits(self.u)[0]

    def test_a_skipped_week_is_not_cancelled_session_by_session(self):
        from app.agent import intent
        self.office()
        self.ps.accept(self.u, self.gym(3, week="next", repeats=True)["_ui"][0]["draft_id"])
        ids = [str(t["id"]) for t in self.ts.find_todos(self.u) if t["habit_id"]]
        self.assertEqual(len(ids), 3)
        self.say("skip gym next week yaar, travelling", [("update_todo", {"todo_id": ids[0], "status": "cancelled"})],
                 [("plan_sessions", {"name": "gym", "times": 0, "week": "next"})], "Skipped, safe travels.")
        self.assertEqual(self.sessions(), [])
        self.assertNotIn("Add to my todos", str(self.sent[-1]))  # no replacements for a week off
        self.assertEqual(self.goal()["per_week"], 3)
        for one in ("skip one gym session next week", "skip monday's gym next week", "move gym to next week"):
            self.assertIsNone(intent.skipped_week(one), one)

    def test_iss_hafte_is_one_week(self):
        self.ps.accept(self.u, self.gym(4, repeats=True)["_ui"][0]["draft_id"])
        self.say("iss hafte gym 3 baar hi jaunga", [("plan_sessions", {"name": "gym", "times": 3, "week": "this", "repeats": False})], "Sure.")
        self.assertIn("3x this week", self.sent[-1]["text"])
        self.assertEqual(self.goal()["per_week"], 4)

    def test_last_weeks_session_does_not_join_a_full_week(self):
        self.ps.accept(self.u, self.gym(3)["_ui"][0]["draft_id"])
        missed = [t for t in self.ts.find_todos(self.u) if t["habit_id"]][-1]
        self.forward(days=7)
        self.ps.accept(self.u, self.gym(3)["_ui"][0]["draft_id"])
        self.assertIsNone(self.ps.push_to_later(self.u, self.ts.get_todo(self.u, missed["id"])))

    def test_a_saved_todo_is_confirmed_beside_a_plan(self):
        self.say("dentist 10:35 tomorrow, and yoga 2 times this week",
                 [("add_todo", {"title": "Dentist", "due_date": "2026-12-29", "due_time": "10:35"}), ("plan_sessions", {"name": "yoga", "times": 2})],
                 "Saved:\n- Dentist tomorrow 10:35\n\nYoga fits after work.")
        self.assertIn("Dentist tomorrow 10:35", str(self.sent))

    # the user's own examples
    def test_office_daily_means_weekdays(self):
        self.say("I go to office from 9 to 5:30 daily", [("set_routine", {"name": "Office", "kind": "work", "days": "daily", "start": "09:00", "end": "05:30"})], "Got it.")
        (r,) = self.rs.list_routine(self.u)
        self.assertEqual((r["days"], r["start_time"], r["end_time"]), ("mon,tue,wed,thu,fri", time(9), time(17, 30)))
        self.assertIn("Office", self.ps.context(self.u))

    def test_off_today_knows_what_fits(self):
        self.office()
        fix = self.ts.add_todo(self.u, "Fix login", area="Work", due_date="2026-12-28")
        car = self.ts.add_todo(self.u, "Wash the car")
        self.assertIn("Today (Mon): work until 17:30", self.ps.context(self.u))
        message = self.say("it's off today, what can we do", [("set_day", {"day": "today", "type": "off"})], f"Start easy.\n- #{fix['id']} Fix login")
        # The app lists what fits, even if the model tries to list a work todo
        self.assertEqual([b for b, _ in buttons(message["reply_markup"])], ["🔵 Wash the car"])
        self.assertTrue(message["text"].startswith("Start easy."))
        self.assertNotIn("Fix login", message["text"])
        result = self.prompts[1][-1]["content"]
        self.assertIn("Wash the car", result)
        self.assertNotIn("Fix login", result)
        self.assertIn('"work_todos_left_out": 1', result)
        self.assertIn("Today (Mon): no work; free 08:00-22:30", self.ps.context(self.u))

    def test_weekend_is_free(self):
        self.office()
        self.now = datetime(2027, 1, 2, 10, 0)
        self.assertIn("Today (Sat): no work; free 10:00-22:30", self.ps.context(self.u))

    def test_gym_four_times(self):
        self.office()
        message = self.say("I'll hit the gym 4 times this week", [("plan_sessions", {"name": "gym", "times": 4})], "Weekend first, those are your light days.")
        self.assertIn("Sat 02 Jan · 18:00", message["text"])
        self.assertEqual(self.sessions(), [])  # nothing is saved before the tap
        (label, data), _ = buttons(message["reply_markup"])
        toast, shown = self.tap(data)
        self.assertEqual((toast, shown[0][0]), ("Added 4", "Undo"))
        self.assertEqual(self.sessions(), ["Mon 18:00", "Wed 18:00", "Sat 18:00", "Sun 18:00"])
        self.assertIn("Already added", self.tap(data)[0])
        self.assertEqual(len(self.sessions()), 4)
        self.tap(shown[0][1])
        self.assertEqual(self.sessions(), [])

    # goals
    def add(self, times=4, **options):
        """Plans gym and accepts it."""
        self.gym(times, **options)
        toast, shown = self.accept()
        return shown

    def accept(self):
        return self.tap(f"p:a:{self.ps._drafts(self.u)[-1]['id']}")

    def test_done_sessions_count_once_on_their_own_day(self):
        self.office()
        self.add(4)
        mon, wed = [t["id"] for t in self.ts.find_todos(self.u) if t["habit_id"]][:2]
        self.now = datetime(2026, 12, 30, 20, 0)
        self.ts.complete_todo(self.u, mon)
        self.ts.complete_todo(self.u, wed)
        self.assertEqual(self.goal()["done_this_week"], 2)
        self.ts.reopen_todo(self.u, wed)
        self.assertEqual(self.goal()["done_this_week"], 1)

    def test_more_adds_fewer_drops_and_mornings_replans(self):
        self.office()
        self.add(2)
        first = self.sessions()
        more = self.gym(3)
        self.assertEqual((len(more["already_planned"]), len(more["offered"])), (2, 1))
        self.accept()
        self.assertTrue(set(first) < set(self.sessions()))
        kept = self.sessions()[:2]
        self.assertIn("Drops", self.gym(2)["_ui"][0]["card"])
        self.assertEqual(self.accept()[0], "Updated")
        self.assertEqual(self.sessions(), kept)
        self.gym(3, prefer="morning")
        self.accept()
        self.assertEqual({s.split()[1] for s in self.sessions()}, {"07:30"})
        self.assertEqual(len(self.sessions()), 3)
        self.assertIn("already covered", self.gym(3)["status"])

    def test_a_repeating_goal_keeps_repeating(self):
        self.office()
        self.add(3, repeats=True)
        self.add(3, prefer="morning")
        self.assertEqual(self.goal()["per_week"], 3)
        self.gym(5, week="this")
        self.tap(f"p:x:{self.ps._drafts(self.u)[-1]['id']}")
        self.assertEqual((self.goal()["per_week"], self.goal()["prefer"]), (3, "morning"))
        self.add(5, week="this")  # one busy week is not a new goal
        self.assertEqual((self.goal()["per_week"], self.goal()["target"], len(self.sessions())), (3, 5, 5))

    def test_every_week_said_on_sunday_night_starts_next_week(self):
        self.now = datetime(2027, 1, 3, 22, 0)
        self.assertEqual(self.gym(3, repeats=True)["offered"][0]["when"][:10], "Mon 04 Jan")

    def test_no_thanks_leaves_everything_as_it_was(self):
        self.gym(2)
        draft = self.ps._drafts(self.u)[0]["id"]
        self.assertEqual(self.tap(f"p:x:{draft}")[0], "Okay, dropped")
        self.assertEqual((self.hs.list_habits(self.u), self.ts.find_todos(self.u, status="all")), ([], []))
        self.assertNotIn("offered", self.ps.context(self.u))
        self.assertIn("Already", self.tap(f"p:a:{draft}")[0])

    def test_an_old_card_does_nothing(self):
        self.gym(3)
        old = self.ps._drafts(self.u)[0]["id"]
        self.gym(3, prefer="morning")
        self.assertIn("replaced by a newer plan", self.tap(f"p:a:{old}")[0])
        self.assertEqual(self.sessions(), [])

    def test_only_the_last_plan_of_a_message_is_shown(self):
        message = self.say("gym 3 times, no 4", [("plan_sessions", {"name": "gym", "times": 3}), ("plan_sessions", {"name": "Gym", "times": 4})], "Four it is.")
        self.assertEqual((len(self.sent), len(self.ps._drafts(self.u))), (1, 1))
        self.assertIn("4x this week", message["text"])

    def test_time_taken_before_accepting_gives_a_new_plan(self):
        self.office()
        self.gym(4)
        self.ts.add_todo(self.u, "Dinner", kind="event", due_date="2026-12-30", due_time="17:30", minutes=180)
        self.assertIn("nothing was changed", self.accept()[0])
        self.assertEqual(self.sessions(), [])
        self.assertIn("new version", self.sent[-1]["text"])
        self.assertEqual(self.accept()[0], "Added 4")

    def test_an_expired_replacement_keeps_the_week(self):
        self.office()
        self.add(3)
        before = self.sessions()
        self.gym(3, prefer="morning")
        old = self.ps._drafts(self.u)[0]["id"]
        self.now = datetime(2027, 1, 3, 8, 0)
        self.tap(f"p:a:{old}")
        self.assertEqual(self.sessions(), before)

    def test_two_goals_get_different_times(self):
        self.office()
        gym = self.gym(3)["offered"]
        guitar = self.ps.propose(self.u, "Guitar", 3)["offered"]
        self.assertFalse({s["when"] for s in gym} & {s["when"] for s in guitar})
        for d in self.ps._drafts(self.u):
            self.assertEqual(self.tap(f"p:a:{d['id']}")[0], "Added 3")

    def test_undo_brings_the_goal_back_too(self):
        self.office()
        shown = self.add(3)
        self.tap(shown[0][1])
        self.assertEqual((self.hs.list_habits(self.u), self.sessions()), ([], []))
        self.add(3)
        before = self.sessions()
        shown = self.add(2, prefer="morning")
        self.tap(shown[0][1])
        self.assertEqual((self.goal()["target"], self.goal()["prefer"], self.sessions()), (3, "any", before))

    def test_drop_goal_or_skip_a_week(self):
        self.add(2, repeats=True)
        for text in ("skip gym this week", "no gym for the week", "won’t do gym this week"):
            self.say(text, [("plan_sessions", {"name": "gym", "times": 0, "repeats": True})], "Rest up.")
            self.assertEqual((self.sessions(), self.goal()["per_week"], self.goal()["target"]), ([], 2, 0), text)
            self.assertIn("The weekly goal is back", self.say("/undo")["text"])
            self.assertEqual((len(self.sessions()), self.goal()["target"]), (2, 2))
        self.say("skip gym today", [("plan_sessions", {"name": "gym", "times": 0})], "Hm.")
        self.assertIn("update_todo", self.prompts[-1][-1]["content"])
        self.say("skip gym next week", [("plan_sessions", {"name": "gym", "times": 0})], "Ok.")
        self.assertEqual(len(self.sessions()), 2)
        self.say("skip gym this week", [("plan_sessions", {"name": "gym", "times": 0})], "Ok.")
        self.add(2, week="this")  # changed their mind
        self.assertEqual((self.goal()["target"], len(self.sessions())), (2, 2))
        self.now = datetime(2027, 1, 5, 9, 0)
        self.assertEqual(self.goal()["target"], 0)
        self.now = datetime(2027, 1, 12, 9, 0)
        self.assertEqual(self.goal()["target"], 2)
        self.say("what's the gym plan", [("plan_sessions", {"name": "gym", "times": 0})], "Hm.")
        self.assertEqual(self.goal()["per_week"], 2)
        self.say("drop the gym goal", [("plan_sessions", {"name": "gym", "times": 0})], "Dropped.")
        self.assertEqual((self.goal()["per_week"], self.goal()["target"]), (None, None))
        self.assertFalse(self.ps.propose(self.u, "yoga", 0)["success"])
        with self.assertRaises(ValueError):
            self.gym(9)

    def test_changing_a_plan_before_tapping_keeps_what_was_said(self):
        self.office()
        self.gym(3, repeats=True, minutes=90)
        self.add(3, prefer="morning")
        self.assertEqual((self.goal()["per_week"], self.goal()["minutes"], self.goal()["prefer"]), (3, 90, "morning"))

    def test_changing_next_week(self):
        self.office()
        self.add(3, week="next")
        first = self.sessions()
        self.gym(3, prefer="morning")
        self.accept()
        self.assertEqual((len(first), len(self.sessions())), (3, 3))
        self.assertTrue(all(t["due_date"] >= date(2027, 1, 4) for t in self.ts.find_todos(self.u)))

    def test_next_week_does_not_hide_this_week(self):
        self.office()
        self.add(3)
        self.add(4, week="next")
        self.assertIn("0 of 3 done this week, 3 planned", self.ps.context(self.u))

    def test_a_one_week_exception_is_respected(self):
        from app import delivery
        self.office()
        self.add(3, repeats=True)
        self.add(5, week="this")
        today = next(t for t in self.ts.find_todos(self.u) if t["due_date"] == NOW.date())
        text = self.say("skip gym today", [("update_todo", {"todo_id": today["id"], "status": "cancelled"})], "Ok.")["text"]
        self.assertIn("5x this week", text)
        self.assertNotIn("Drops", text)
        self.now = datetime(2027, 1, 3, 17, 0)
        self.add(2, week="next")
        self.now = datetime(2027, 1, 3, 18, 5)
        before = len(self.sent)
        delivery.offer_next_week()
        self.assertEqual(len(self.sent), before)

    def test_the_users_own_draft_is_not_replaced_on_sunday(self):
        from app import delivery
        self.office()
        self.add(3, repeats=True)
        self.now = datetime(2027, 1, 3, 17, 55)
        self.gym(3, week="next", prefer="morning")
        self.now = datetime(2027, 1, 3, 18, 5)
        before = len(self.sent)
        delivery.offer_next_week()
        self.assertEqual(len(self.sent), before)
        self.assertEqual(self.accept()[0], "Added 3")

    def test_called_off_days_are_not_offered_back(self):
        self.office()
        self.add(4)
        mon, wed = [t["id"] for t in self.ts.find_todos(self.u) if t["habit_id"]][:2]
        text = self.say("skip gym today and wed", [("update_todo", {"todo_id": mon, "status": "cancelled"}),
                                                    ("update_todo", {"todo_id": wed, "status": "cancelled"})], "Ok.")["text"]
        self.assertNotIn("Mon 28", text)
        self.assertNotIn("Wed 30", text)

    def test_goal_and_habit_with_one_name(self):
        self.office()
        self.say("track gym, 4 times a week", [("plan_sessions", {"name": "gym", "times": 4}), ("create_habit", {"name": "Gym"})], "Ok.")
        self.accept()
        self.assertEqual((len(self.hs.list_habits(self.u)), len(self.sessions())), (1, 4))
        self.now = datetime(2027, 1, 12, 9, 0)
        self.assertIn("Gym", self.say("/habits")["text"])  # still a habit once the goal is over

    def test_named_days_hold_for_moves_too(self):
        self.office()
        self.add(2, only_days="tue,thu")
        thu = next(t for t in self.ts.find_todos(self.u) if t["due_date"] == date(2026, 12, 31))
        self.assertIsNone(self.ps.new_time(self.u, thu, other_day=True))
        self.assertEqual(self.ps.pull_forward(self.u, date(2026, 12, 30)), [])
        self.assertEqual(self.ps.new_time(self.u, thu, later=True).weekday(), 1)

    def test_two_on_one_day(self):
        self.office()
        self.add(3)
        mon, sat, _ = [t for t in self.ts.find_todos(self.u) if t["habit_id"]]
        text = self.say("move gym to sat 8pm", [("update_todo", {"todo_id": mon["id"], "due_date": "2027-01-02", "due_time": "20:30"})], "Ok.")["text"]
        self.assertIn("Sat 18:00 would be the second that day", text)
        self.assertNotIn("instead: <b>Sat", text)

    def test_undo_in_the_wrong_order(self):
        self.office()
        first = self.add(3)
        self.add(3, prefer="morning")
        self.assertIn("undo the newer change first", self.tap(first[0][1])[0])
        self.assertEqual(len(self.sessions()), 3)

    def test_undo_and_no_after_a_card(self):
        self.say("/add Buy milk")
        self.say("gym 3 times", [("plan_sessions", {"name": "gym", "times": 3})], "Ok.")
        self.assertIn("Dropped the plan", self.say("/undo")["text"])
        self.gym(3)
        self.say("nah, drop it", [("plan_sessions", {"name": "gym", "times": 0})], "Ok.")
        self.assertEqual((self.ps._drafts(self.u), len(self.ts.find_todos(self.u))), ([], 1))

    def test_already_covered_is_saved(self):
        self.now = datetime(2026, 12, 29, 20, 0)
        self.assertIn("Saved", self.gym(2, repeats=True, done_days="mon,tue")["status"])
        self.assertEqual((self.goal()["per_week"], self.goal()["done_this_week"]), (2, 2))

    def test_every_week_from_next_week(self):
        self.office()
        self.say("gym 3 times every week from next week", [("plan_sessions", {"name": "Gym", "times": 3, "week": "next"})], "Nice:\n- Mon 28 Dec 18:00 after work")
        self.assertIn("3x every week from 04 Jan", self.sent[-1]["text"])
        self.assertNotIn("Mon 28 Dec 18:00 after", self.sent[-1]["text"])
        self.accept()
        self.assertEqual((self.goal()["target"], self.goal()["per_week"]), (None, 3))

    def test_a_week_means_every_week_and_this_week_does_not(self):
        self.office()
        self.say("gym 4 times a week", [("plan_sessions", {"name": "Gym", "times": 4})], "Ok.")
        self.accept()
        self.say("only 3 this week", [("plan_sessions", {"name": "Gym", "times": 3, "repeats": True})], "Ok.")
        self.accept()
        self.assertEqual((self.goal()["per_week"], self.goal()["target"], len(self.sessions())), (4, 3, 3))
        self.say("make them mornings", [("plan_sessions", {"name": "Gym", "times": 3, "prefer": "morning"})], "Ok.")
        self.accept()
        self.assertEqual((self.goal()["per_week"], self.goal()["target"]), (4, 3))
        self.assertIn("0 of 3 this week", self.say("/habits")["text"])

    def test_sunday_changes_after_accepting_the_offer(self):
        self.office()
        self.add(4, repeats=True)
        self.now = datetime(2027, 1, 3, 19, 35)
        self.add(4, week="next")
        self.say("make them mornings", [("plan_sessions", {"name": "Gym", "times": 4, "prefer": "morning", "week": "this"})], "Ok.")
        self.accept()
        ahead = [t for t in self.ts.find_todos(self.u) if t["due_date"] >= date(2027, 1, 4)]
        self.assertEqual((len(ahead), {t["due_time"] for t in ahead}), (4, {time(7, 30)}))
        self.say("make it 3 times a week", [("plan_sessions", {"name": "Gym", "times": 3})], "Ok.")
        self.accept()
        self.assertEqual(len([t for t in self.ts.find_todos(self.u) if t["due_date"] >= date(2027, 1, 4)]), 3)
        self.now = datetime(2027, 1, 4, 9, 0)
        self.assertEqual((self.goal()["target"], self.goal()["per_week"]), (3, 3))

    def test_days_named_for_one_week_end_with_it(self):
        self.office()
        self.add(4, repeats=True)
        self.say("this week I can only do tue and thu", [("plan_sessions", {"name": "Gym", "times": 2, "only_days": "tue,thu"})], "Ok.")
        self.accept()
        self.assertEqual([x[:3] for x in self.sessions()], ["Tue", "Thu"])
        self.assertIsNone(self.goal()["only_days"])
        self.now = datetime(2027, 1, 4, 9, 0)
        self.assertEqual(len(self.gym(4)["offered"]), 4)

    def test_pause_and_end(self):
        self.office()
        self.add(3, repeats=True)
        off = [("plan_sessions", {"name": "Gym", "times": 0})]
        self.say("taking a break from gym this week", off, "Ok.")
        self.assertEqual((self.goal()["target"], self.goal()["per_week"]), (0, 3))
        self.say("I give up on gym", off, "Ok.")
        self.assertIsNone(self.goal()["per_week"])
        self.add(3, repeats=True)
        self.say("not feeling gym any more, end the goal?", "End it for good?")
        self.say("yes", off, "Ok.")
        self.assertIsNone(self.goal()["per_week"])

    def test_going_after_all(self):
        self.office()
        self.add(4)
        today = next(t for t in self.ts.find_todos(self.u) if t["due_date"] == NOW.date())
        self.say("skip gym today", [("update_todo", {"todo_id": today["id"], "status": "cancelled"})], "Ok.")
        self.assertIn("Nothing changed", self.gym(4, only_days="mon")["status"])
        self.assertEqual(len(self.sessions()), 3)
        self.assertEqual(self.gym(4, only_days="mon,wed,sat,sun")["offered"][0]["when"][:3], "Mon")
        self.ts.add_todo(self.u, "Gym", due_date="2026-12-28")
        self.assertIn("4 planned", self.ps.context(self.u))

    def test_a_long_trip_offers_to_drop(self):
        self.office()
        self.add(4)
        message = self.say("away tue to sun", [("set_day", {"day": "tue", "last_day": "sun", "type": "away"})], "Have fun.")
        drops = [d for t, d in buttons(message["reply_markup"]) if t.startswith("Drop Gym")]
        self.assertEqual(len(drops), 3)
        markup = message
        for d in drops:
            self.assertEqual(self.tap(d, markup)[0], "Dropped")
            markup = {"reply_markup": self.markup}
        self.assertEqual(self.sessions(), ["Mon 18:00"])

    # what really happened
    def test_went_this_morning_completes_todays_session(self):
        self.office()
        self.add(4)
        self.gym(4, done_days="today")
        self.assertIn("1 of 4 done this week, 3 planned", self.ps.context(self.u))
        self.now = datetime(2026, 12, 30, 9, 0)
        self.say(f"/log {self.goal()['id']}")
        self.assertIn("2 of 4 done this week, 2 planned", self.ps.context(self.u))

    def test_an_old_drop_button_keeps_a_finished_session(self):
        self.office()
        self.add(1)
        t = self.ts.find_todos(self.u)[0]
        self.ts.complete_todo(self.u, t["id"])
        self.assertEqual(self.tap(f"p:d:{t['id']}")[0], "That one is already closed")

    def test_went_on_an_unplanned_day(self):
        self.office()
        self.gym(4, done_days="today")
        self.accept()
        self.assertEqual(len(self.sessions()), 3)
        self.now = datetime(2026, 12, 29, 20, 0)
        message = self.say("went to the gym", [("log_habit", {"habit_id": self.goal()["id"]})], "Nice.")
        self.assertEqual(self.goal()["done_this_week"], 2)
        self.assertEqual(self.tap(buttons(message["reply_markup"])[0][1])[0], "Dropped")
        self.assertEqual(len(self.sessions()), 2)

    def test_went_yesterday_and_not_after_all(self):
        from app.agent.registry import registry
        self.office()
        self.add(4)
        self.now = datetime(2026, 12, 29, 9, 0)
        self.assertTrue(registry.execute("log_habit", {"habit_id": self.goal()["id"], "day": "yesterday"}, self.u)["success"])
        self.assertEqual((self.goal()["done_this_week"], len(self.sessions())), (1, 3))
        registry.execute("log_habit", {"habit_id": self.goal()["id"], "day": "mon", "undo": True}, self.u)
        self.assertEqual((self.goal()["done_this_week"], len(self.sessions())), (0, 4))

    def test_skipping_today_offers_another_day(self):
        self.office()
        self.add(3)
        today = next(t for t in self.ts.find_todos(self.u) if t["due_date"] == NOW.date())
        message = self.say("skip gym today", [("update_todo", {"todo_id": today["id"], "status": "cancelled"})], "Okay.")
        self.assertNotIn("Mon 28", message["text"])
        self.tap(buttons(message["reply_markup"])[0][1])
        self.assertEqual(len(self.sessions()), 3)

    def test_a_missed_session_is_noticed(self):
        self.office()
        self.add(4)
        self.assertNotIn("still to plan", self.ps.context(self.u))
        self.now = datetime(2026, 12, 29, 9, 0)
        self.assertIn("0 of 4 done this week, 3 planned, 1 still to plan", self.ps.context(self.u))
        self.now = datetime(2027, 1, 4, 9, 0)
        from app.services import maintenance
        maintenance.cleanup()
        self.assertEqual(self.sessions(), [])

    def test_gym_added_by_hand_counts(self):
        self.office()
        self.gym(2)
        self.accept()
        t = self.ts.add_todo(self.u, "Go to the gym", due_date="2026-12-29", due_time="19:00")
        self.assertEqual((t["habit_id"], t["minutes"]), (self.goal()["id"], 60))

    # when things change
    def test_a_late_day_offers_a_new_time(self):
        self.office()
        self.add(4)
        message = self.say("working till 9 on wed", [("set_day", {"day": "wed", "type": "hours", "end": "21:00"})], "Long one.")
        self.assertIn("Gym", message["text"])
        self.assertIn("no longer fits", message["text"])
        label, data = buttons(message["reply_markup"])[0]
        self.assertEqual(self.sessions()[1], "Wed 18:00")  # nothing moves without a tap
        self.assertIn("Moved to", self.tap(data)[0])
        self.assertNotIn("Wed 18:00", self.sessions())
        self.assertEqual(len(self.sessions()), 4)

    def test_a_clashing_meeting_offers_a_new_time(self):
        self.office()
        self.add(4)
        message = self.say("standup dinner wed 6pm", [("add_todo", {"title": "Dinner", "kind": "event", "due_date": "2026-12-30", "due_time": "18:00"})], "Noted.")
        self.assertIn("no longer fits", message["text"])

    def test_another_day_never_doubles_up(self):
        self.office()
        self.add(4)
        wed = [t for t in self.ts.find_todos(self.u) if t["habit_id"]][1]
        self.ts.reminder_sent(wed)
        self.tap(f"t:t:{wed['id']}")
        days = [s.split()[0] for s in self.sessions()]
        self.assertEqual(len(set(days)), 4)
        self.assertNotIn("Wed", days)

    def test_a_trip_moves_each_session(self):
        self.office()
        self.add(4)
        message = self.say("away wed and thu, sat too", [("set_day", {"day": "wed", "last_day": "sat", "type": "away"})], "Have fun.")
        self.assertIn("Wed 18:00 no longer fits. Free instead: <b>Tue 18:00</b>", message["text"])
        self.assertIn("Sat 18:00 no longer fits, and nothing else is free this week", message["text"])
        self.tap(buttons(message["reply_markup"])[0][1], message)
        self.assertEqual(self.sessions(), ["Mon 18:00", "Tue 18:00", "Sat 18:00", "Sun 18:00"])

    def test_several_moves_in_one_message(self):
        self.office()
        self.add(2)  # Sat, Sun
        message = self.say("away all weekend", [("set_day", {"day": "sat", "last_day": "sun", "type": "away"})], "Have fun.")
        (_, first), (_, second), _ = buttons(message["reply_markup"])
        self.tap(first, message)
        self.assertEqual([t for t, _ in buttons(self.markup)][1:], ["Leave as is", "Undo"])
        self.assertIn("Moved", self.tap(second, {"reply_markup": self.markup})[0])
        self.assertEqual(len({s[:3] for s in self.sessions()} - {"Sat", "Sun"}), 2)

    def test_away_mentions_appointments_and_overlaps_are_noticed(self):
        self.ts.add_todo(self.u, "Dentist", kind="event", due_date="2026-12-30", due_time="11:00")
        message = self.say("call with sam wed 11:30", [("add_todo", {"title": "Call Sam", "kind": "event", "due_date": "2026-12-30", "due_time": "11:30"})], "Hm.")
        self.assertIn("Call Sam overlaps Dentist", message["text"])
        self.assertIn("Dentist is still on for Wed", self.say("away on wed", [("set_day", {"day": "wed", "type": "away"})], "Ok.")["text"])

    def test_a_free_day_pulls_a_session_forward(self):
        self.office()
        self.add(2)
        message = self.say("off on tue", [("set_day", {"day": "tue", "type": "off"})], "Nice.")
        self.assertIn("on Sun could move to <b>Tue 18:00</b>", message["text"])
        self.tap(buttons(message["reply_markup"])[0][1], message)
        self.assertEqual(self.sessions(), ["Tue 18:00", "Sat 18:00"])
        self.assertIn("Tue 18:00 Gym", self.say("/week")["text"])

    def test_new_office_hours_recheck_the_week(self):
        self.office()
        self.add(4)
        message = self.say("office is 10 to 7 now", [("set_routine", {"name": "Work", "kind": "work", "days": "weekdays", "start": "10:00", "end": "19:00"})], "Later days then.")
        self.assertIn("no longer fits", message["text"])
        self.assertEqual(len(self.rs.list_routine(self.u)), 1)

    def test_plan_and_trip_in_one_message(self):
        self.office()
        message = self.say("gym 4 times, but I'm away wed", [("plan_sessions", {"name": "gym", "times": 4}), ("set_day", {"day": "wed", "type": "away"})], "Around the trip.")
        self.assertNotIn("Wed", message["text"])
        self.assertEqual(self.accept()[0], "Added 4")

    def test_sunday_session_pushed_into_next_week_avoids_its_days(self):
        self.office()
        self.now = datetime(2027, 1, 3, 9, 0)
        self.gym(1)
        self.accept()
        self.ts.add_todo(self.u, "Gym", due_date="2027-01-04", due_time="18:00")
        sun = next(t for t in self.ts.find_todos(self.u) if t["due_date"] == date(2027, 1, 3))
        self.ts.reminder_sent(sun)
        self.assertIn("Moved", self.tap(f"t:t:{sun['id']}")[0])
        self.assertEqual(len({s[:3] for s in self.sessions()}), len(self.sessions()))

    def test_weekly_goal_is_offered_once_on_sunday_evening(self):
        from app import delivery
        self.office()
        self.add(3, repeats=True)
        delivery.offer_next_week()
        self.assertEqual(self.sent, [])
        self.now = datetime(2027, 1, 3, 18, 5)
        self.telegram_up = False
        delivery.offer_next_week()
        self.telegram_up = True
        delivery.offer_next_week()
        delivery.offer_next_week()
        self.assertEqual(len(self.sent), 1)
        self.tap(buttons(self.sent[0]["reply_markup"])[0][1])
        self.assertEqual(sum(t["due_date"] >= date(2027, 1, 4) for t in self.ts.find_todos(self.u) if t["habit_id"]), 3)

    # which week, and for how long
    def plan(self, text, *calls):
        """The user's words and the model's plan_sessions calls. Returns the reply and all cards as one text."""
        before = len(self.sent)
        self.say(text, [("plan_sessions", {"name": "Gym", **c}) for c in calls], "Ok.")
        return "\n".join(m["text"] for m in self.sent[before:])

    def cancel(self, text, session):
        return self.say(text, [("update_todo", {"todo_id": session["id"], "status": "cancelled"})], "Ok.")["text"]

    def rows(self):
        return [t for t in self.ts.find_todos(self.u) if t["habit_id"]]

    def later(self, todo):
        self.ts.reminder_sent(todo)
        return self.tap(f"t:t:{todo['id']}")[0]

    def test_a_message_that_names_both_weeks(self):
        self.office()
        self.assertIn("4x next week", self.plan("done with gym this week, plan 4 for next week", {"times": 4, "week": "next"}))
        self.accept()
        self.assertEqual({t["due_date"] >= date(2027, 1, 4) for t in self.rows()}, {True})

    def test_skip_this_week_and_plan_the_next(self):
        self.office()
        self.add(3, repeats=True)
        text = self.plan("skip gym this week and do 4 next week", {"times": 0, "week": "this"}, {"times": 4, "week": "next"})
        self.assertIn("4x next week", text)
        self.assertEqual((self.sessions(), self.goal()["target"], self.goal()["per_week"]), ([], 0, 3))

    def test_a_plan_for_each_week_keeps_both_cards(self):
        self.office()
        text = self.plan("gym 4 times this week and 5 times next week", {"times": 4, "week": "this"}, {"times": 5, "week": "next"})
        self.assertIn("4x this week", text)
        self.assertIn("5x next week", text)
        taps = [buttons(m["reply_markup"])[0][1] for m in self.sent]
        self.assertEqual([self.tap(t)[0] for t in taps], ["Added 4", "Added 5"])
        self.assertEqual((len(self.hs.list_habits(self.u)), len(self.sessions())), (1, 9))

    def test_a_replaced_card_is_not_shown(self):
        text = self.plan("gym 4 times a week, starting next week", {"times": 4, "repeats": True}, {"times": 4, "week": "next", "repeats": True})
        self.assertEqual((text.count("every week"), len(self.ps._drafts(self.u))), (1, 1))
        self.assertIn("every week from 04 Jan", text)

    def test_only_clear_words_end_a_goal(self):
        for text in ("pause my gym goal", "put my gym goal on hold", "not hitting my gym goal, skip it", "cancel gym, I'm sick",
                     "can't do gym, stop reminding me for now", "cancel gym", "don't end the gym goal, just skip"):
            self.add(3, repeats=True)
            self.plan(text, {"times": 0, "repeats": True})
            self.assertIn("goes on after that", self.prompts[-1][-1]["content"], text)
            self.assertEqual((self.sessions(), self.goal()["target"], self.goal()["per_week"]), ([], 0, 3), text)
        for text in ("stop tracking gym", "end the gym goal", "I quit gym", "cancel gym for good", "I don't want to do gym any more"):
            self.add(3, repeats=True)
            self.plan(text, {"times": 0})
            self.assertEqual((self.sessions(), self.goal()["per_week"]), ([], None), text)

    def test_skipping_tonight_keeps_next_weeks_offer(self):
        from app import delivery
        self.office()
        self.add(4, repeats=True)
        self.now = datetime(2027, 1, 3, 9, 0)
        tonight = self.rows()[-1]
        self.now = datetime(2027, 1, 3, 18, 5)
        self.ts.update_todo(self.u, tonight["id"], due_time="20:30")
        delivery.offer_next_week()
        offer = buttons(self.sent[-1]["reply_markup"])[0][1]
        self.cancel("skip gym tonight", tonight)
        self.assertEqual(self.tap(offer)[0], "Added 4")

    def test_cancelling_without_a_week_finds_the_sessions(self):
        self.office()
        self.now = datetime(2027, 1, 3, 19, 0)
        self.add(4, week="next")
        self.plan("cancel gym", {"times": 0, "week": "this"})
        self.assertIn("off for next week", self.prompts[-1][-1]["content"])
        self.assertEqual(self.sessions(), [])

    def test_cancelling_with_both_weeks_planned_takes_the_first(self):
        self.office()
        self.add(2)
        self.add(3, week="next")
        self.plan("cancel gym", {"times": 0})
        self.assertIn("off for this week. Next week's sessions still stand", self.prompts[-1][-1]["content"])
        self.assertEqual({t["due_date"] >= date(2027, 1, 4) for t in self.rows()}, {True})
        self.assertEqual(len(self.rows()), 3)

    def test_a_repeated_skip_does_not_reach_next_week(self):
        self.office()
        self.add(2, repeats=True)
        self.add(3, week="next")
        self.plan("skip gym, I'm sick", {"times": 0}, {"times": 0})
        self.assertIn("already off for this week", self.prompts[-1][-1]["content"])
        self.assertEqual(len(self.rows()), 3)
        self.plan("next week too", {"times": 0, "week": "next"})
        self.assertEqual((self.rows(), self.goal()["per_week"]), ([], 2))

    def test_no_to_a_changed_plan_keeps_the_old_one(self):
        self.office()
        self.add(3)
        self.gym(3, prefer="morning")
        self.plan("nah, drop it", {"times": 0})
        self.assertEqual((len(self.sessions()), self.ps._drafts(self.u)), (3, []))

    def test_moves_avoid_called_off_days(self):
        self.office()
        self.add(3)
        sat = next(t for t in self.rows() if t["due_date"] == date(2027, 1, 2))
        self.cancel("can't go sat", sat)
        self.assertEqual(self.ps.pull_forward(self.u, date(2027, 1, 2)), [])
        self.assertNotIn("Sat", self.later(self.rows()[0]))

    def test_moves_avoid_a_skipped_week(self):
        self.office()
        self.add(4, repeats=True)
        self.plan("skip gym next week", {"times": 0})
        self.now = datetime(2027, 1, 3, 17, 35)
        before = self.sessions()
        self.assertIn("it stays", self.later(self.rows()[-1]))
        self.assertEqual(self.sessions(), before)
        self.assertEqual(self.tap("c:m:0", {"reply_markup": {"inline_keyboard": [[{"text": "x", "callback_data": f"c:d:{self.rows()[-1]['id']}"}]]}})[0],
                         "Moved 0, no other day suits 1")

    def test_moves_use_the_days_of_the_week_they_land_in(self):
        self.office()
        self.add(2, repeats=True, only_days="mon,wed")
        self.add(2, week="this", only_days="daily")
        self.ts.add_todo(self.u, "Trip", kind="event", due_date="2027-01-04", due_time="17:30", minutes=300)
        self.now = datetime(2027, 1, 3, 17, 35)
        self.assertIn("Wed 06 Jan", self.later(self.rows()[-1]))

    def test_cancelling_a_session_of_next_week_offers_another_day(self):
        self.office()
        self.now = datetime(2027, 1, 3, 19, 0)
        self.add(3, repeats=True, week="next")
        text = self.cancel("can't do gym on monday", self.rows()[0])
        self.assertIn("3x next week · 2 already planned", text)
        self.assertNotIn("Mon 04", text)
        self.assertNotIn("Mon", self.gym(3)["offered"][0]["when"])

    def test_undo_after_the_habit_is_gone(self):
        self.office()
        undo = self.add(3)[0][1]
        self.say("/add Buy milk")
        first = self.rows()[0]
        self.cancel("skip gym today", first)
        self.say("delete the other one", [("delete_todo", {"todo_id": self.rows()[0]["id"]})], "Ok.")
        self.say("stop tracking gym", [("delete_habit", {"habit_id": first["habit_id"]})], "Ok.")
        replies = [self.say("/undo")["text"] for _ in range(4)]
        self.assertIn("the deleted habit", replies[0])
        self.assertIn("Restored: Gym", replies[1])
        self.assertIn("habit was deleted since", replies[2])
        self.assertEqual(replies[3], "Removed: Buy milk")
        self.assertNotIn("wrong", self.tap(undo)[0])

    def test_the_undo_button_after_the_habit_is_gone(self):
        self.add(3)
        undo = self.add(2, prefer="morning")[0][1]
        self.say("stop tracking gym", [("delete_habit", {"habit_id": self.goal()["id"]})], "Ok.")
        self.assertIn("habit was deleted since", self.tap(undo)[0])

    def test_other_words_for_the_week(self):
        self.office()
        self.now = datetime(2027, 1, 3, 19, 0)
        for text in ("gym 4 times this coming week", "gym 4 times from monday"):
            self.assertIn("4x next week", self.plan(text, {"times": 4, "week": "next"}), text)

    def test_a_week_off_is_not_every_week(self):
        self.office()
        self.assertIn("5x this week", self.plan("I have a week off, will hit gym 5 times", {"times": 5}))

    def test_every_week_moved_to_start_next_week(self):
        self.office()
        self.plan("gym 4 times a week", {"times": 4})
        self.assertIn("4x every week from 04 Jan", self.plan("start from next week", {"times": 4, "week": "next"}))
        self.accept()
        self.assertEqual((self.goal()["per_week"], self.ps._drafts(self.u)), (4, []))

    def test_going_before_accepting_counts(self):
        self.office()
        self.add(3)
        self.gym(4)
        self.say(f"/log {self.goal()['id']}")
        self.accept()
        self.gym(3, prefer="morning")
        self.ts.add_todo(self.u, "Gym", due_date="2026-12-29", due_time="20:00")
        self.assertEqual(self.accept()[0], "Your week changed since then, nothing was changed")
        self.accept()
        self.assertEqual((self.goal()["done_this_week"], len(self.sessions())), (1, 2))

    def test_no_second_session_on_a_day_already_done(self):
        self.office()
        habit = self.hs.create_habit(self.u, "Gym")
        self.gym(4)
        self.hs.log_habit(self.u, habit)
        self.accept()
        self.assertEqual(self.accept()[0], "Added 3")
        self.assertNotIn("Mon", " ".join(self.sessions()))

    def test_already_done_before_accepting_the_only_session(self):
        habit = self.hs.create_habit(self.u, "Gym")
        self.gym(1, only_days="mon")
        self.hs.log_habit(self.u, habit)
        self.assertIn("already covered", self.accept()[0])

    def test_a_change_from_next_week_leaves_this_one(self):
        self.office()
        self.add(3, repeats=True, only_days="mon,wed,fri")
        self.now = datetime(2027, 1, 5, 8, 0)  # no plan was accepted for this week
        self.plan("make it 5 every week from next week", {"times": 5, "week": "next", "only_days": "daily"})
        self.accept()
        self.assertEqual((self.goal()["target"], self.goal()["per_week"]), (3, 5))
        self.assertEqual(self.hs.only_days(self.goal(), date(2027, 1, 4)), "mon,wed,fri")

    def test_undo_mentions_a_logged_day(self):
        self.office()
        self.add(3)
        self.now = datetime(2026, 12, 29, 9, 0)
        self.plan("5 times this week, did today already", {"times": 5, "done_days": "today"})
        text = self.say("/undo")["text"]
        self.assertIn("Dropped the plan", text)
        self.assertIn("the habit log", text)

    # days and habits
    def test_days(self):
        self.office()
        self.rs.set_routine(self.u, "office", "work", "fri", "09:00", "13:00")
        self.assertEqual({r["days"] for r in self.rs.list_routine(self.u)}, {"mon,tue,wed,thu", "fri"})
        self.rs.set_day(self.u, date(2026, 12, 29), date(2026, 12, 29), "half_day", None, None, NOW)
        self.assertIn("Tue: work until 13:15", self.ps.context(self.u))
        self.rs.set_day(self.u, date(2026, 12, 29), date(2026, 12, 29), "normal", None, None, NOW)
        self.assertIn("Tue: work until 17:30", self.ps.context(self.u))
        with self.assertRaises(ValueError):
            self.rs.set_day(self.u, date(2026, 12, 27), date(2026, 12, 27), "off", None, None, NOW)

    def test_late_nights_and_half_days(self):
        self.office()
        for end, text in (("00:00", "Tue: work until 00:00"), ("02:00", "Tue: work until 02:00")):
            self.rs.set_day(self.u, date(2026, 12, 29), date(2026, 12, 29), "hours", None, end, NOW)
            self.assertIn("free", self.ps.context(self.u))
            self.assertEqual(self.ps.load_days(self.u, date(2026, 12, 29), 1, NOW)[0].free[-1][1], datetime(2026, 12, 29, 9, 0), text)
        self.rs.set_day(self.u, date(2026, 12, 29), date(2026, 12, 29), "half_day", "13:30", None, NOW)
        self.assertIn("Tue: work until 17:30", self.ps.context(self.u))

    def test_a_full_day_says_so(self):
        for n in range(9):
            self.ts.add_todo(self.u, f"part {n} of it", due_date="2026-12-28", minutes=120)
        self.assertIn("todos need about 18h, more than fits", self.ps.context(self.u))

    def test_streaks(self):
        today = date(2026, 12, 28)
        self.assertEqual(self.hs.streak({today - timedelta(days=n) for n in (1, 2, 4)}, "daily", today), 2)
        self.assertEqual(self.hs.streak({date(2026, 12, 23), date(2026, 12, 15), date(2026, 12, 14)}, "weekly", today), 2)
        self.assertEqual(self.hs.streak(set(), "weekly", today), 0)
