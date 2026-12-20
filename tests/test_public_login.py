"""Login fails fast. Enrollment shares its slots with bounded admission waits."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier,Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from redrag.service.login_limits import PublicLogin


class PublicLoginTests(unittest.TestCase):
    def test_enrollment_and_login_share_the_same_slots_and_account_budget(self):
        gate = PublicLogin(None, SimpleNamespace(login=lambda *_: "session"))
        with patch("redrag.service.login_limits.reserve_login", return_value=True) as reserve:
            with gate.enrollment("One") as first, gate.enrollment("Two") as second:
                self.assertIsNone(first)
                self.assertIsNone(second)
                self.assertEqual(gate.login("Three", "unused"), (False, None))
                # No processing or budget consumption when both waiters are taken.
                with gate._waiting, gate._waiting, gate.enrollment("Four") as delay:
                    self.assertEqual(delay, 1)
                self.assertEqual(reserve.call_count, 2)
            self.assertEqual(gate.login("One", "unused"), (True, "session"))
            reserve.assert_called_with(None, "one")
            reserve.return_value = False
            with gate.enrollment("ONE") as delay:
                self.assertEqual(delay, 60)
            reserve.assert_called_with(None, "one")
            reserve.return_value = True
            with self.assertRaisesRegex(RuntimeError, "synthetic"):
                with gate.enrollment("One"):
                    raise RuntimeError("synthetic")
            for _ in range(2):
                self.assertTrue(gate.slots.acquire(blocking=False))
                self.addCleanup(gate.slots.release)
            self.assertFalse(gate.slots.acquire(blocking=False))

    def test_enrollment_timeout_releases_wait_capacity_and_bypasses_processing(self):
        gate = PublicLogin(None, SimpleNamespace())
        with patch("redrag.service.login_limits.reserve_login") as reserve:
            with gate.slots, gate.slots, gate.enrollment("One") as delay:
                self.assertEqual(delay, 1)
                reserve.assert_not_called()
            for _ in range(2):
                self.assertTrue(gate._waiting.acquire(blocking=False))
                self.addCleanup(gate._waiting.release)
            self.assertFalse(gate._waiting.acquire(blocking=False))

    def test_concurrent_overflow_does_not_enter_kdf_and_slots_survive_error(self):
        entered=Barrier(3);release=Event()
        def login(*args):
            entered.wait(timeout=5)
            if not release.wait(5):raise RuntimeError('test_timeout')
            return 'synthetic-session'
        gate=PublicLogin(None,SimpleNamespace(login=login))
        with patch('redrag.service.login_limits.reserve_login',return_value=True),ThreadPoolExecutor(3) as pool:
            first=pool.submit(gate.login,'one','password');second=pool.submit(gate.login,'two','password')
            try:
                entered.wait(timeout=5)
                self.assertEqual(pool.submit(gate.login,'three','password').result(timeout=1),(False,None))
            finally:release.set()
            self.assertEqual(first.result(timeout=5),(True,'synthetic-session'))
            self.assertEqual(second.result(timeout=5),(True,'synthetic-session'))
        gate.workspace.login=lambda *_:(_ for _ in ()).throw(ValueError('synthetic'))
        with patch('redrag.service.login_limits.reserve_login',return_value=True):
            for _ in range(3):
                with self.assertRaises(ValueError):gate.login('name','password')
