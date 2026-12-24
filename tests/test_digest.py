"""Needs TEST_DATABASE_URL, see test_todos.py. The model is always faked."""
import json
import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

TEST_DB = os.getenv("TEST_DATABASE_URL")
if TEST_DB:
    from app import db_service
    from app.agent import digest
    from app.services import chat_history_service as ch, memory_service as ms, user_service


@unittest.skipUnless(TEST_DB, "TEST_DATABASE_URL not set")
class Digest(unittest.TestCase):
    chat = 8000

    @classmethod
    def setUpClass(cls):
        if db_service.DATABASE_URL != TEST_DB:
            raise RuntimeError("Refusing to run: the app loaded another database.")
        db_service.init_db()

    def setUp(self):
        Digest.chat += 1
        self.u = user_service.get_or_create_user(Digest.chat, "t")

    def say(self, n, text="hi"):
        for i in range(n):
            ch.add_chat_message(self.u, "user" if i % 2 == 0 else "assistant", f"{text} {i}")

    def run_with(self, reply):
        if not isinstance(reply, Exception):
            reply = [NS(choices=[NS(message=NS(content=json.dumps(reply)))])]
        with patch.object(digest, "complete", side_effect=reply) as m:
            digest.digest_chat(self.u)
        return m

    def facts(self):
        return sorted(m[2] for m in ms.list_memories(self.u))

    def test_waits_for_enough_messages_then_saves_once(self):
        self.say(7)
        self.run_with({}).assert_not_called()
        self.say(1)
        ms.add_memory(self.u, "Dollar is a golden retriever.")
        self.run_with({"summary": "Busy week.", "facts": [
            "dollar is a golden retriever", "Works at NIC.", "Works at NIC", "Wants a daily reminder at 9 pm.", "Email password is hunter2",
            "Card is 4111 1111 1111 1111", 7]})
        self.assertEqual(self.facts(), ["Dollar is a golden retriever.", "Works at NIC."])
        self.assertEqual(ch.get_context(self.u, 5)["summary"], "Busy week.")
        self.run_with({}).assert_not_called()

    def test_failure_is_retried_but_never_stuck(self):
        self.say(8)
        self.run_with(RuntimeError("down"))
        self.assertEqual(len(ch.get_undigested(self.u, 99)["messages"]), 8)
        self.say(30)
        self.run_with(RuntimeError("down"))
        self.assertEqual(len(ch.get_undigested(self.u, 99)["messages"]), 8)

    def test_clearing_chat_discards_a_running_digest(self):
        self.say(8)
        state = ch.get_undigested(self.u, 99)
        ch.clear_chat_history(self.u)
        self.assertFalse(ch.save_digest(self.u, "old", state["digested_id"], state["messages"][-1][0]))
        self.assertEqual(ch.get_context(self.u, 5), {"messages": [], "summary": None, "hours_since": None})

    def test_context_order_and_gap(self):
        self.say(4)
        c = ch.get_context(self.u, 2)
        self.assertEqual([m["content"] for m in c["messages"]], ["hi 2", "hi 3"])
        self.assertLess(c["hours_since"], 0.1)


if __name__ == "__main__":
    unittest.main()
