"""For tests that need a database: TEST_DATABASE_URL must point to an empty throwaway Postgres with SSL on."""
import itertools
import json
import os
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import patch

TEST_DB = os.getenv("TEST_DATABASE_URL")
_chats = itertools.count(7001)

NOW = datetime(2026, 12, 28, 8, 0)  # a Monday
CLOCKED = ["app.services.todo_service", "app.services.schedule_service", "app.services.habit_service", "app.services.plan_service",
           "app.services.maintenance", "app.agent.prompts", "app.agent.tools", "app.agent.intent", "app.agent.digest",
           "app.cards", "app.commands", "app.delivery", "app.handlers", "app.inbox", "app.keepalive",
           "app.calendar_feed", "app.calendar_out", "app.services.calendar_service",
           "app.mail", "app.services.mail_service", "app.done_log"]


@unittest.skipUnless(TEST_DB, "TEST_DATABASE_URL not set")
class DbTest(unittest.TestCase):
    """A fresh user on Monday 28 Dec 2026, 08:00, with the default schedules removed. Telegram is recorded in self.sent."""

    @classmethod
    def setUpClass(cls):
        from app import db_service
        if db_service.DATABASE_URL != TEST_DB:
            raise RuntimeError("Refusing to run: the app loaded another database. Use: python -m unittest discover -s tests -t .")
        cls.addClassCleanup(db_service.close_idle)  # so the database can be dropped
        db_service.init_db()

    def setUp(self):
        import app.handlers  # noqa: F401  loads everything that has a clock
        import app.calendar_feed  # noqa: F401
        import app.calendar_out  # noqa: F401
        import app.done_log  # noqa: F401
        import app.keepalive  # noqa: F401
        from app import delivery, telegram_service
        from app.db_service import tx
        from app.services import schedule_service, user_service
        self.now, self.sent, self.calls, self.telegram_up = NOW, [], [], True
        for module in CLOCKED:
            self.enterContext(patch(f"{module}.now_local", lambda: self.now))
        self.enterContext(patch.object(telegram_service, "_post", self._post))
        self.enterContext(patch.object(telegram_service.time, "sleep", lambda _: None))
        delivery._written.clear()
        self.real_arm = delivery.arm
        self.enterContext(patch.object(delivery, "arm", lambda: None))
        with tx() as cur:
            cur.execute("TRUNCATE users, inbox RESTART IDENTITY CASCADE")
        self.chat = next(_chats)
        self.u = user_service.get_or_create_user(self.chat, "t")
        for s in schedule_service.list_schedules(self.u):
            schedule_service.delete_schedule(self.u, s["id"])

    def _post(self, method, payload):
        if not self.telegram_up:
            return None
        self.calls.append((method, payload))
        if method == "sendMessage":
            self.sent.append(payload)
        return NS(status_code=200, ok=True, text="")

    def at(self, minutes):
        d = self.now + timedelta(minutes=minutes)
        return {"due_date": str(d.date()), "due_time": d.strftime("%H:%M")}

    def forward(self, **delta):
        self.now += timedelta(**delta)

    def model(self, *answers):
        """Fakes the AI. Each answer is a reply text, an error, or a list of (tool, arguments)."""
        script, self.prompts = list(answers), []

        def complete(**kwargs):
            self.prompts.append([dict(m) for m in kwargs["messages"]])
            answer = script.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if isinstance(answer, list):
                calls = [NS(id=str(n), type="function", function=NS(name=name, arguments=json.dumps(args)))
                         for n, (name, args) in enumerate(answer)]
                return NS(choices=[NS(message=NS(content=None, tool_calls=calls))])
            return NS(choices=[NS(message=NS(content=answer, tool_calls=None))])
        return patch("app.agent.agent.complete", complete)

    def say(self, text, *answers, **extra):
        from app import handlers
        with self.model(*answers):
            handlers.on_message({"chat_id": self.chat, "text": text, "username": "t", **extra})
        return self.sent[-1]

    def tap(self, data, message=None):
        from app import handlers
        handlers.on_tap({"id": "1", "chat_id": self.chat, "data": data, "message_id": 1, "reply_markup": (message or {}).get("reply_markup")})
        toast = [p["text"] for m, p in self.calls if m == "answerCallbackQuery"][-1]
        edits = [p["reply_markup"] for m, p in self.calls if m == "editMessageReplyMarkup"]
        self.markup = edits[-1] if edits else None
        return toast, buttons(edits[-1]) if edits else None


def buttons(markup):
    return [(b["text"], b["callback_data"]) for row in (markup or {}).get("inline_keyboard", []) for b in row]


def rate_limited():
    import httpx
    from groq import RateLimitError
    response = httpx.Response(429, headers={"retry-after": "9999"}, request=httpx.Request("POST", "http://x"))
    return RateLimitError("limit", response=response, body=None)
