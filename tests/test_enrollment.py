"""Enrollment and session consistency with real disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
import secrets
from threading import Event
from unittest.mock import patch

from redrag.service import web_store
from redrag.service.store import StoreError
from redrag.service.web_store import WebStore
from test_guided_web import GuidedWebCase


class EnrollmentTests(GuidedWebCase):
    def test_signup_and_recovery_hash_once_each_and_keep_only_the_new_session(self):
        work = WebStore(self.store)
        cookie = "__Host-redrag_session"
        with patch.object(web_store, "_password_hash", wraps=web_store._password_hash) as compute:
            self.register()
            self.assertEqual(compute.call_count, 1)
            first = self.web.cookies.get(cookie)
            password = secrets.token_urlsafe(24)
            result = self.post("/recover", username=self.name.upper(), recovery=self.backup,
                               password=password, confirm=password)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(compute.call_count, 2)
        second = self.web.cookies.get(cookie)
        self.assertIsNone(work.session_user(first))
        self.assertEqual(work.session_user(second), self.name)
        self.assertNotIn(self.backup, result.text)
        self.assertIsNone(work.login(self.name, self.password, second))
        self.assertEqual(work.session_user(second), self.name)
        fresh = work.login(self.name, password, second)
        self.assertIsNone(work.session_user(second))
        self.assertEqual(work.session_user(fresh), self.name)

    def test_session_write_failure_rolls_back_creation_recovery_device_and_previous_session(self):
        work = WebStore(self.store)
        self.register()
        self.pair()
        first = self.web.cookies.get("__Host-redrag_session")
        changed = secrets.token_urlsafe(24)
        other = "other-" + secrets.token_hex(6)
        issue = work._new_session

        def fail_after_insert(*args):
            issue(*args)
            raise RuntimeError("session write interrupted")

        with patch.object(work, "_new_session", side_effect=fail_after_insert):
            with self.assertRaises(RuntimeError):
                work.enroll_session(other, changed, previous=first)
            with self.assertRaises(RuntimeError):
                work.enroll_session(self.name, changed, recovery=self.backup, previous=first)
        self.assertEqual(work.session_user(first), self.name)
        self.assertEqual(self.send("status").json()["state"], "active")
        self.assertIsNone(work.login(self.name, changed))
        self.assertIsNone(work.login(other, changed))
        work.enroll(other, changed)
        _, new = work.enroll_session(self.name, changed, recovery=self.backup, previous=first)
        self.assertEqual(work.session_user(new), self.name)
        self.assertIsNone(work.session_user(first))
        self.assertEqual(self.send("status").status_code, 409)
        with self.assertRaises(StoreError):
            work.enroll_session(self.name, self.password, recovery=self.backup, previous=new)
        self.assertEqual(work.session_user(new), self.name)

    def test_outstanding_password_check_cannot_open_a_session_after_account_recovery(self):
        work = WebStore(self.store)
        code = work.enroll(self.name, self.password)
        replacement = secrets.token_urlsafe(24)
        original = web_store._password_hash
        started, resume = Event(), Event()

        def pause_check(password, salt):
            digest = original(password, salt)
            if password == self.password.encode():
                started.set()
                self.assertTrue(resume.wait(10))
            return digest

        with patch.object(web_store, "_password_hash", pause_check), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(work.login, self.name, self.password)
            try:
                self.assertTrue(started.wait(10))
                _, fresh = work.enroll_session(self.name, replacement, recovery=code)
            finally:
                resume.set()
            self.assertIsNone(pending.result(timeout=10))
        self.assertEqual(work.session_user(fresh), self.name)
        self.assertIsNotNone(work.login(self.name, replacement))

    def test_limited_forms_show_retry_delay_and_do_not_reflect_submitted_values(self):
        fields = dict(username=self.name, password=self.password, confirm=self.password)
        backup = secrets.token_urlsafe(32)
        with patch.object(web_store, "_password_hash") as compute:
            for route, data in (("/signup", fields), ("/recover", dict(fields, recovery=backup))):
                for method, delay in (("PublicLogin._admit_enrollment", "1"), ("reserve_login", "60")):
                    with patch("redrag.service.login_limits." + method, return_value=False):
                        result = self.post(route, **data)
                    self.assertEqual(result.status_code, 429)
                    self.assertEqual(result.headers.get("Retry-After"), delay)
                    self.assertIn('role="alert"', result.text)
                    self.assertIn(f'action="{route}"', result.text)
                    self.assertNotIn("set-cookie", result.headers)
                    for marker in (self.name, self.password, backup):
                        self.assertNotIn(marker, result.text)
            compute.assert_not_called()
