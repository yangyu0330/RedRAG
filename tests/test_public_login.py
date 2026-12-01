"""Bound expensive public password work before the KDF, without queued waits."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier,Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from redrag.service.login_limits import PublicLogin


class PublicLoginTests(unittest.TestCase):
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
