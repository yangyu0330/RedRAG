"""Disposable Postgres. Reuse transport, never a transaction or a user's settings."""

import os
import secrets
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import psycopg
from psycopg.rows import tuple_row
from psycopg_pool import PoolTimeout

from redrag.service.store import Store
from redrag.service.web_pool import _reset, _WebConnection

DB = os.environ.get("REDRAG_TEST_DATABASE_URL")


class PoolErrorTests(unittest.TestCase):
    def test_workers_mask_connect_and_reset_errors(self):
        with self.assertRaisesRegex(psycopg.OperationalError, "^web database unavailable$"):
            _WebConnection.connect("private-credential-invalid")
        db = Mock()
        db.execute.side_effect = ValueError("private-content")
        with self.assertRaisesRegex(psycopg.OperationalError, "^web session reset failed$"):
            _reset(db)


@unittest.skipUnless(DB, "Use disposable PostgreSQL")
class PoolTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(DB)
        self.sessions = self.store._web_sessions
        self.enterContext(self.sessions.serve(DB, size=1))

    def test_reuse_clears_server_client_and_transaction_state(self):
        key = secrets.randbits(55)
        with self.store.web_transaction() as db:
            pid = db.info.backend_pid
            db.execute("CREATE TEMP TABLE previous_data (value text)")
            db.execute("INSERT INTO previous_data VALUES ('previous-session')")
            db.execute("SET application_name = 'previous-session'")
            db.execute("SELECT pg_advisory_lock(%s)", (key,))
            db.row_factory = tuple_row
        with self.store.web_transaction() as db:
            self.assertEqual(db.info.backend_pid, pid)
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            db.read_only = True
            db.deferrable = True
            row = db.execute(
                "SELECT to_regclass('pg_temp.previous_data') AS previous, current_setting('application_name') AS name"
            ).fetchone()
            self.assertIsNone(row["previous"])
            self.assertNotEqual(row["name"], "previous-session")
            with self.store._connect() as other:
                self.assertNotEqual(other.info.backend_pid, pid)
                self.assertTrue(
                    other.execute("SELECT pg_try_advisory_xact_lock(%s) AS ok", (key,)).fetchone()["ok"]
                )
        with self.store.web_transaction() as db:
            self.assertEqual(db.info.backend_pid, pid)
            self.assertIsNone(db.read_only)
            self.assertIsNone(db.deferrable)
            self.assertIsNone(db.isolation_level)
            self.assertIsNone(db.prepare_threshold)
            db.execute("CREATE TEMP TABLE current_data (id int)")
            for _ in range(10):
                db.execute("INSERT INTO current_data VALUES (1)")

    def test_checkout_after_rollback_and_disconnection(self):
        with self.assertRaises(psycopg.errors.DivisionByZero), self.store.web_transaction() as db:
            pid = db.info.backend_pid
            db.execute("SELECT 1/0")
        with self.store.web_transaction() as db:
            self.assertEqual(db.info.backend_pid, pid)
            self.assertEqual(db.execute("SELECT 1 AS n").fetchone()["n"], 1)
            db.close()
        with self.store.web_transaction() as db:
            self.assertNotEqual(db.info.backend_pid, pid)
            self.assertEqual(db.execute("SELECT 2 AS n").fetchone()["n"], 2)

    def test_two_lifespans_and_bounded_wait_do_not_fall_back_to_extra_connections(self):
        with self.store.serve_web(), self.store.web_transaction() as db:
            pid = db.info.backend_pid
            with self.assertRaises(PoolTimeout), self.sessions._pool.connection(timeout=0.02):
                self.fail("pool bound ignored")
        with self.store.web_transaction() as db:
            self.assertEqual(db.info.backend_pid, pid)

        def session(index):
            with self.store.web_transaction() as db:
                self.assertNotEqual(
                    db.execute("SHOW application_name").fetchone()["application_name"], "stale"
                )
                db.execute("SET application_name='stale'")
                return db.info.backend_pid, db.execute("SELECT %s AS n", (index,)).fetchone()["n"]

        with ThreadPoolExecutor(max_workers=6) as executor:
            self.assertEqual(list(executor.map(session, range(20))), [(pid, n) for n in range(20)])

    def test_shutdown_restores_standalone_connections_after_exception(self):
        store = Store(DB)
        with self.assertRaisesRegex(RuntimeError, "stop"), store.serve_web():
            pool = store._web_sessions._pool
            with store.web_transaction() as db:
                db.execute("SELECT 1")
            raise RuntimeError("stop")
        self.assertTrue(pool.closed)
        self.assertIsNone(store._web_sessions._pool)
        with store.web_transaction() as standalone:
            standalone.execute("SELECT 1")
        self.assertTrue(standalone.closed)
        with store.serve_web():
            self.assertIsNot(pool, store._web_sessions._pool)
