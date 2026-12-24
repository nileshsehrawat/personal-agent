import unittest
from datetime import date, datetime, time
from unittest.mock import patch

from app import telegram_service as tg
from app.cards import expand_cards, grouped_cards, todo_card

NOW = datetime(2026, 12, 24, 19, 30)


def todo(**changes):
    return {"id": 12, "title": "Fix login", "kind": "task", "area": "Work", "project": "webshop", "tags": ["bug"],
            "priority": 1, "status": "todo", "due_date": date(2026, 12, 24), "due_time": time(21, 0), "notes": None,
            "created_at": datetime(2026, 12, 24, 17, 13), "completed_at": None, "habit_id": None, **changes}


class Cards(unittest.TestCase):
    def test_card(self):
        self.assertEqual(todo_card(todo(), NOW),
                         "🔴 *Fix login* `#12`\nUrgent · ⏰ today 21:00 · 📁 Work / webshop · #bug\n"
                         "🕓 Added today 17:13 (2h ago)")
        late = todo_card(todo(due_date=date(2026, 12, 22), created_at=datetime(2026, 12, 20, 9, 5), priority=4), NOW)
        self.assertIn("⚪", late)
        self.assertIn("Low · ⚠️ overdue 2d", late)
        self.assertIn("Added 20 Dec 09:05 (4d ago)", late)
        done = todo_card(todo(status="done", completed_at=datetime(2026, 12, 24, 18, 0)), NOW)
        self.assertTrue(done.startswith("🟢") and "🏁 Finished today 18:00 · added today 17:13" in done)

    def test_code_in_title_is_not_wrapped_in_bold(self):
        self.assertIn("🔴 Fix `a_b` `#12`", todo_card(todo(title="Fix `a_b`"), NOW))

    def test_only_list_lines_become_cards(self):
        text = expand_cards("Two left:\n*Work*\n- #12 Fix login (urgent)\n- #99 Gone\n#12 moved to Friday\nSee #12", [todo()])
        self.assertEqual(text.count("🔴"), 1)
        self.assertNotIn("(urgent)", text)
        for kept in ("Two left:", "- #99 Gone", "#12 moved to Friday", "See #12"):
            self.assertIn(kept, text)

    def test_grouped(self):
        text = grouped_cards([todo(), todo(id=2, area="Personal", priority=3)], "Open todos")
        self.assertTrue(text.startswith("*Open todos* (2)  🔴 1  🔵 1\n\n*WORK*\n\n🔴"))
        self.assertIn("*PERSONAL*", text)


class Buttons(unittest.TestCase):
    def test_colors(self):
        rows = tg.checklist_keyboard([todo(), todo(id=2, priority=3, title="Fix `x`"), todo(id=3, status="done")], NOW.date())["inline_keyboard"]
        self.assertEqual([r[0].get("style") for r in rows], ["danger", None, "success", "primary"])
        self.assertEqual(rows[1][0]["text"], "🔵 Fix x")

    def test_rejected_message_is_resent_without_colors(self):
        sent = []

        class Reply:
            text = ""

            def __init__(self, code):
                self.status_code, self.ok = code, code == 200

        def post(method, payload):
            sent.append(dict(payload))
            return Reply(400 if len(sent) == 1 else 200)

        with patch.object(tg, "_post", post):
            self.assertTrue(tg.send_message(1, "hi", reply_markup=tg.todo_keyboard(todo())))
        self.assertIn("style", sent[0]["reply_markup"]["inline_keyboard"][0][0])
        self.assertNotIn("style", sent[1]["reply_markup"]["inline_keyboard"][0][0])

    def test_a_long_message_goes_on_from_the_missing_part(self):
        sent, up = [], [True, False, False, False]

        def post(method, payload):
            ok = up.pop(0) if up else True
            if ok:
                sent.append(payload["text"][0])
            return type("Reply", (), {"status_code": 200 if ok else 502, "ok": ok})

        text = "a" * 3000 + "\n" + "b" * 3000
        with patch.object(tg, "_post", post), patch.object(tg.time, "sleep"):
            self.assertEqual([tg.send_message(1, text) for _ in range(3)], [False, True, True])
        self.assertEqual(sent, ["a", "b", "a", "b"])  # the third is a new message, sent whole


if __name__ == "__main__":
    unittest.main()
