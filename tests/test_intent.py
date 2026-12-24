import unittest
from datetime import datetime

from app.agent.intent import exact_reminder


class ExactReminder(unittest.TestCase):
    def fixed(self, message, due_time, tool="add_todo"):
        args = {"title": "x", "due_time": due_time, "kind": "event"}
        return exact_reminder(message, tool, args).get("remind_before") == 0

    def test_named_time_is_exact(self):
        for message, due in [
            ("could you remind me about going to the gym at 6:30?", "18:30"),
            ("remind me at 7 pm to call mom", "19:00"),
            ("remind me at 6:30 about the gym", "18:30"),
            ("remind me at 9 pick up the kids", "09:00"),
            ("remind me 7 baje to call mom", "19:00"),
            ("ping me at 9", "21:00"),
            ("remind me to stretch in 10 minutes", "17:24"),
            ("remind me tomorrow 6.30am to run", "06:30"),
        ]:
            self.assertTrue(self.fixed(message, due), message)
        self.assertTrue(self.fixed("remind me at 6:30", "18:30", "update_todo"))

    def test_past_morning_means_tonight(self):
        def due(message, now, **args):
            out = exact_reminder(message, "add_todo", {"due_time": "09:30", **args}, now)
            return out.get("due_date"), out["due_time"]
        evening = datetime(2026, 12, 24, 19, 16)
        self.assertEqual(due("remind me at 9:30", evening), ("2026-12-24", "21:30"))
        self.assertEqual(due("remind me at 9:30", evening, due_date="2026-12-24"), ("2026-12-24", "21:30"))
        self.assertEqual(due("remind me at 9:30", evening, due_date="2026-12-25"), ("2026-12-24", "21:30"))
        self.assertEqual(due("remind me at 9:30 am", evening), (None, "09:30"))
        self.assertEqual(due("remind me at 9:30", evening.replace(hour=22)), (None, "09:30"))
        self.assertEqual(due("remind me at 9:30", evening.replace(hour=8)), (None, "09:30"))

    def test_a_named_day_or_part_of_the_day_wins(self):
        now = datetime(2026, 12, 24, 20, 0)

        def due(message, day=None, at="09:30", recent="", now=now, tool="add_todo", **extra):
            out = exact_reminder(message, tool, {"due_time": at, "due_date": day}, now, recent, **extra)
            return out["due_date"], out["due_time"]
        tomorrow, tonight = ("2026-12-25", "09:30"), ("2026-12-24", "21:30")
        for message in ("remind me tomorrow at 9:30", "kal 9:30 pe call Raj", "remind me at 9:30 in the morning", "subah 9:30 call Raj",
                        "सुबह 9:30 बजे", "कल 9:30 बजे", "Tomorrow is busy. Remind me at 9:30", "call Raj on friday at 9:30"):
            self.assertEqual(due(message, "2026-12-25"), tomorrow, message)
        for message in ("I have to take medicine in the morning. Remind me at 9:30", "subha 9:30 baje dawa leni hai", "wake me up at 9:30",
                        "remind me at 9:30 before office to call Raj"):
            self.assertEqual(due(message, "2026-12-25"), tomorrow, message)
        self.assertEqual(due("9:30", "2026-12-25", recent="medicine in the morning\nWhat time in the morning?"), tomorrow)
        self.assertEqual(due("itwar ko 9:30 baje Raj ko call", "2026-12-25"), tomorrow)
        self.assertEqual(due("at 9:30", "2026-12-25", recent="call Raj tomorrow\nWhat time?"), tomorrow)
        self.assertEqual(due("remind me at 9:30", "2027-01-02"), ("2027-01-02", "09:30"))
        for message in ("remind me at 9:30", "call Raj at 9:30", "aaj raat 9:30 call Raj", "raat 9:30 baje", "remind me tonight at 9:30", "रात 9:30 बजे",
                        "lunch on friday with Sam. remind me to call Raj at 9:30"):
            self.assertEqual(due(message), tonight, message)
        self.assertEqual(due("raat 9 baje dawa", at="09:00"), ("2026-12-24", "21:00"))
        self.assertEqual(due("remind me at 2 tonight", "2026-12-25", "02:00", now=now.replace(hour=13)), ("2026-12-25", "02:00"))
        self.assertEqual(due("at 9:30", tool="update_todo", due=now.date().replace(day=26)), (None, "09:30"))

    def test_everything_else_is_left_alone(self):
        for message, due in [
            ("interview with Acme tomorrow 4pm", "16:00"),
            ("interview at 4pm, remind me an hour before", "16:00"),
            ("remind me 15 minutes before the 4pm call", "16:00"),
            ("standup at 10:30. remind me to call mom at 6", "10:30"),
            ("remind me at 7 am", "19:00"),
            ("remind me to buy 6 eggs", "18:00"),
        ]:
            self.assertFalse(self.fixed(message, due), message)
        self.assertFalse(self.fixed("remind me at 6", None))


if __name__ == "__main__":
    unittest.main()
