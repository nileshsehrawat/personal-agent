"""The public address: who gets in, and what is stored."""
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from tests.base import DbTest

HOOK = {"X-Telegram-Bot-Api-Secret-Token": "hook"}


class Web(DbTest):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        from app import main
        self.main, self.client = main, TestClient(main.app)  # not entered, so no background threads start

    def update(self, n=1, chat=None, sender=None, **extra):
        chat = chat or self.chat
        return {"update_id": n, "message": {"message_id": 1, "text": "hi", "chat": {"id": chat}, "from": {"id": sender or chat}}, **extra}

    def stored(self):
        from app.db_service import tx
        with tx() as cur:
            cur.execute("SELECT kind, payload FROM inbox ORDER BY update_id")
            return cur.fetchall()

    def test_stored_once(self):
        for _ in range(2):
            self.assertEqual(self.client.post("/webhook", json=self.update(), headers=HOOK).status_code, 200)
        self.assertEqual([(r["kind"], r["payload"]["text"]) for r in self.stored()], [("message", "hi")])

    def test_wrong_or_missing_secret(self):
        for headers in ({}, {"X-Telegram-Bot-Api-Secret-Token": "x"}, {"X-Telegram-Bot-Api-Secret-Token": "é".encode("latin-1")}):
            self.assertEqual(self.client.post("/webhook", json=self.update(), headers=headers).status_code, 403)

    def test_closed_until_configured(self):
        for name, value in (("TELEGRAM_WEBHOOK_SECRET", ""), ("ALLOWED_CHAT_IDS", frozenset())):
            with patch.object(self.main, name, value):
                self.assertEqual(self.client.post("/webhook", json=self.update(), headers=HOOK).status_code, 503)

    def test_strangers_groups_and_odd_updates_are_ignored(self):
        for update in (self.update(chat=5), self.update(chat=-100, sender=self.chat), {}, {"update_id": 1}, {"update_id": 2, "message": None},
                       {"update_id": 3, "edited_message": {}}, {"update_id": "x"}, [], 5):
            self.assertEqual(self.client.post("/webhook", json=update, headers=HOOK).status_code, 200, update)
        self.assertEqual(self.stored(), [])
        self.assertEqual(self.client.post("/webhook", content=b"{", headers=HOOK).status_code, 400)

    def test_nothing_is_read_from_a_stranger(self):
        import asyncio
        sent, reads = [], []

        async def receive():
            reads.append(1)
            return {"type": "http.request", "body": b"x", "more_body": True}

        async def send(message):
            sent.append(message)
        scope = {"type": "http", "method": "POST", "path": "/webhook", "raw_path": b"/webhook", "headers": [], "query_string": b"",
                 "http_version": "1.1", "scheme": "http", "server": ("x", 80), "client": ("x", 1), "root_path": ""}
        asyncio.run(self.main.app(scope, receive, send))
        self.assertEqual((sent[0]["status"], reads), (403, []))

    def test_forwarded_is_marked(self):
        update = self.update()
        update["message"]["forward_origin"] = {"type": "user"}
        self.client.post("/webhook", json=update, headers=HOOK)
        self.assertTrue(self.stored()[0]["payload"]["forwarded"])

    def test_photos_get_an_answer(self):
        from app import inbox
        for n, extra in enumerate(({"photo": []}, {"photo": [], "caption": "pay this"}, {"pinned_message": {}})):
            update = self.update(n)
            del update["message"]["text"]
            update["message"].update(extra)
            self.client.post("/webhook", json=update, headers=HOOK)
        self.assertEqual([r["payload"]["text"] for r in self.stored()], ["", "pay this"])
        with self.model("Noted."):
            inbox.work_through("message")
        self.assertIn("only read text", self.sent[0]["text"])

    def test_large_body_is_refused(self):
        self.assertEqual(self.client.post("/webhook", content=b"x" * 300_000, headers=HOOK).status_code, 413)

    def test_cron(self):
        with patch.object(self.main.delivery, "tick") as tick:
            self.assertEqual(self.client.get("/cron/tick").status_code, 401)
            self.assertEqual(self.client.get("/cron/tick", headers={"X-Cron-Secret": "cron"}).json(), {"ok": True})
        tick.assert_called_once_with(True)
        self.assertTrue(self.client.get("/").json()["last_cron"])

    def test_no_api_without_a_key(self):
        for path in ("/docs", "/openapi.json", "/chat", "/todos"):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_api_needs_the_key(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app import api
        app = FastAPI()
        app.include_router(api.api)
        client = TestClient(app)
        paths = [(m, r.path) for r in api.api.routes for m in r.methods]
        self.assertTrue(paths)
        with patch.object(api, "API_KEY", "k"):
            for method, path in paths:
                self.assertIn(client.request(method, path.replace("{", "").replace("}", "")).status_code, (401, 403), path)


class Startup(unittest.TestCase):
    """Real processes. DATABASE_URL leads nowhere, so reaching the database would show up as another error."""

    def start(self, **env):
        values = {"TELEGRAM_TOKEN": "tok-value", "GROQ_API_KEY": "groq-value", "DATABASE_URL": "postgresql://user:db-value@127.0.0.1:1/x",
                  "TELEGRAM_WEBHOOK_SECRET": "hook-value", "ALLOWED_CHAT_IDS": "7001", "CRON_SECRET": "", **env}
        done = subprocess.run([sys.executable, "-m", "app.main"], env={**os.environ, **values}, capture_output=True, text=True, timeout=60)
        return done.returncode, done.stderr

    def test_missing_variables_are_named_and_stop_the_start(self):
        for env, named in (({"TELEGRAM_TOKEN": ""}, "TELEGRAM_TOKEN"), ({"GROQ_API_KEY": ""}, "GROQ_API_KEY"), ({"DATABASE_URL": " "}, "DATABASE_URL"),
                           ({"DATABASE_URL": '"postgresql://user:db-value@x/y"'}, "DATABASE_URL (must start with postgresql://, without quotes)"),
                           ({"TELEGRAM_WEBHOOK_SECRET": "", "ALLOWED_CHAT_IDS": ""}, "TELEGRAM_WEBHOOK_SECRET, ALLOWED_CHAT_IDS"),
                           ({"ALLOWED_CHAT_IDS": "7001,@someone"}, "ALLOWED_CHAT_IDS (must be numbers separated by commas)")):
            code, log = self.start(**env)
            self.assertNotEqual(code, 0)
            self.assertEqual(len(log.strip().splitlines()), 1, log)
            self.assertTrue(log.strip().endswith(": " + named), log)
            self.assertNotIn("value", log)
            self.assertNotIn("someone", log)

    def test_complete_settings_get_as_far_as_the_database(self):
        code, log = self.start()
        self.assertNotEqual(code, 0)
        self.assertNotIn("Not starting", log)
        self.assertIn("CRON_SECRET IS NOT SET", log)
        self.assertIn("OperationalError", log)
