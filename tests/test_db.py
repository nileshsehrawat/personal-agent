"""Kept database connections: reused, always clean, and never a reason for a failed message."""
import threading
from unittest.mock import patch

import psycopg2

from tests.base import DbTest


class Connections(DbTest):
    def setUp(self):
        super().setUp()
        from app import db_service
        self.db = db_service
        db_service.close_idle()
        self.opened = 0
        real = db_service.get_connection

        def counted():
            self.opened += 1
            return real()
        self.enterContext(patch.object(db_service, "get_connection", counted))

    def ask(self, sql, *args):
        with self.db.tx() as cur:
            cur.execute(sql, args)
            return next(iter(cur.fetchone().values()))

    def pid(self):
        return self.ask("SELECT pg_backend_pid()")

    def kill(self, *pids):
        """The server ends these sessions, as Neon does when it goes to sleep. Returns once they are gone."""
        conn = psycopg2.connect(self.db.DATABASE_URL)
        conn.autocommit = True
        with conn.cursor() as cur:
            for pid in pids:
                cur.execute("SELECT pg_terminate_backend(%s, 5000)", (pid,))
                self.assertTrue(cur.fetchone()[0])
        conn.close()

    def saved(self):
        return self.ask("SELECT count(*) FROM memories")

    def save(self, cur):
        cur.execute("INSERT INTO memories (user_id, content) VALUES (%s, 'x')", (self.u,))

    def test_reused(self):
        self.assertEqual(len({self.pid() for _ in range(5)}), 1)
        self.assertEqual(self.opened, 1)

    def test_a_message_opens_few(self):
        self.say("hello", "Hi.")
        self.assertEqual(self.opened, 1)

    def test_commits_and_is_seen_by_others(self):
        with self.db.tx() as cur:
            self.save(cur)
        conn = psycopg2.connect(self.db.DATABASE_URL)
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM memories")
            self.assertEqual(cur.fetchone()[0], 1)
        conn.close()

    def test_rolled_back_after_an_error(self):
        for error, sql in ((ValueError, "SELECT 1"), (psycopg2.Error, "SELECT 1/0")):
            with self.assertRaises(error):
                with self.db.tx() as cur:
                    self.save(cur)
                    cur.execute(sql)
                    raise ValueError
            self.assertEqual(self.saved(), 0)
        self.assertEqual(self.opened, 1)
        self.assertEqual(self.ask("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                  "AND state LIKE 'idle in transaction%%'"), 0)

    def test_a_swallowed_sql_error_leaves_it_clean(self):
        with self.db.tx() as cur:
            self.save(cur)
            with self.assertRaises(psycopg2.Error):
                cur.execute("SELECT 1/0")
        self.assertEqual((self.saved(), self.opened), (0, 1))

    def test_closed_inside_is_not_kept(self):
        with self.assertRaises(psycopg2.Error):
            with self.db.tx() as cur:
                cur.connection.close()
        self.assertEqual((self.saved(), self.opened), (0, 2))

    def test_killed_while_idle(self):
        with self.db.tx() as a, self.db.tx() as b:
            pids = []
            for cur in (a, b):
                cur.execute("SELECT pg_backend_pid() AS pid")
                pids.append(cur.fetchone()["pid"])
        self.kill(*pids)
        self.assertNotIn(self.pid(), pids)
        self.assertEqual((self.opened, len(self.db._idle)), (3, 1))

    def test_killed_in_use_fails_and_is_not_repeated(self):
        runs = []
        with self.assertRaises(psycopg2.OperationalError):
            with self.db.tx() as cur:
                runs.append(1)
                self.save(cur)
                self.kill(cur.connection.info.backend_pid)
        self.assertEqual((self.saved(), len(runs), self.opened), (0, 1, 2))

    def test_too_old_is_replaced(self):
        first = self.pid()
        with patch.object(self.db, "IDLE_SECONDS", 0):
            self.assertNotEqual(self.pid(), first)

    def test_another_database_gets_its_own(self):
        self.pid()
        with patch.object(self.db, "DATABASE_URL", self.db.DATABASE_URL.rsplit("/", 1)[0] + "/postgres"):
            self.assertEqual(self.ask("SELECT current_database()"), "postgres")
        self.assertNotEqual(self.ask("SELECT current_database()"), "postgres")

    def test_nested_with_every_slot_taken(self):
        """More threads than slots, each opening a second connection while it holds one."""
        self.enterContext(patch.object(self.db, "_slots", threading.BoundedSemaphore(3)))
        together, results, held, most = threading.Barrier(3), [], [], []

        def work():
            with self.db.tx() as cur:
                held.append(1)
                most.append(len(held))
                try:
                    together.wait(10)  # all three slots are in use from here
                    self.save(cur)
                    results.append(self.ask("SELECT 1"))
                finally:
                    held.pop()
        self.run_threads(work, 12)
        self.assertEqual((results, max(most), self.saved()), ([1] * 12, 3, 12))
        self.assertLessEqual(len(self.db._idle), self.db.MAX_IDLE)

    def test_threads_never_share_one(self):
        busy, shared = set(), []

        def work():
            for _ in range(30):
                with self.db.tx() as cur:
                    if id(cur.connection) in busy:
                        shared.append(1)
                    busy.add(id(cur.connection))
                    self.save(cur)
                    busy.discard(id(cur.connection))
        self.run_threads(work, 8)
        self.assertEqual((shared, self.saved()), ([], 240))

    def run_threads(self, work, count):
        threads = [threading.Thread(target=work, daemon=True) for _ in range(count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertFalse([t for t in threads if t.is_alive()])

    def test_closed_at_shutdown(self):
        from fastapi.testclient import TestClient
        from app import inbox, main
        self.addCleanup(inbox._stopping.clear)  # or later tests would find the inbox stopped
        pid = self.pid()
        with patch.object(main.keepalive, "start"), patch.object(main.calendar_feed, "start"), TestClient(main.app):
            self.assertTrue(self.db._idle)
        self.assertEqual(self.db._idle, [])
        self.assertNotEqual(self.pid(), pid)
