import secrets
import unittest
from concurrent.futures import ThreadPoolExecutor

from test_suite_web import ORIGIN, SuiteCase

from redrag.service.suite_limits import Window


class WindowTests(unittest.TestCase):
    def test_bounded_session_windows_and_clock(self):
        limits = Window(4, 2)
        token = secrets.token_hex(32)
        self.assertEqual(limits.reserve(token, lambda: 0), 0)
        self.assertEqual(limits.reserve(token, lambda: 1), 0)
        self.assertEqual(limits.reserve(token, lambda: 1.5), 59)
        self.assertEqual(limits.reserve("other", lambda: 2), 0)
        self.assertEqual(limits.reserve("other", lambda: 3), 0)
        for n in range(100):
            self.assertEqual(limits.reserve(str(n), lambda: 4), 56)
        self.assertEqual(len(limits.keys), 2)
        self.assertNotIn(token, repr(limits.keys))
        self.assertEqual(limits.reserve(token, lambda: 60), 0)
        self.assertEqual(limits.reserve(None, lambda: 121), 0)
        self.assertEqual(len(limits.keys), 1)

    def test_parallel_requests_do_not_exceed_the_per_process_budget(self):
        limits = Window(37, 7)

        def request(n):
            return limits.reserve(str(n % 10), lambda: 2)

        with ThreadPoolExecutor(max_workers=16) as pool:
            self.assertEqual(list(pool.map(request, range(350))).count(0), 37)
        self.assertEqual(len(limits.entries), 37)
        self.assertTrue(all(len(entries) <= 7 for entries in limits.keys.values()))


class LinkedLimitTests(SuiteCase):
    def test_sdk_read_write_and_recovery_are_independent(self):
        windows = self.web.app.state.request_limits.windows
        windows["sdk"] = Window(1, 1)
        self.assertEqual(self.send("status").status_code, 200)
        response = self.send("status")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json(), {"error": "request_limit"})
        self.assertTrue(1 <= int(response.headers["retry-after"]) <= 60)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.web.get(self.url).status_code, 200)
        self.assertEqual(self.web.get("/healthz").status_code, 200)
        self.assertEqual(self.send("suite-finish", packet={}).status_code, 409)
        self.assertEqual(len(windows["settle"].entries), 1)
        windows["ci"] = Window(1, 1)
        ci_url = "/suite-ci/" + self.project + "/queue"
        self.assertEqual(self.client.post(ci_url, headers={"Origin": ORIGIN}).status_code, 401)
        self.assertEqual(self.client.post(ci_url, headers={"Origin": ORIGIN}).status_code, 429)
        self.assertEqual(self.send("suite-recover", packet={}).status_code, 409)

    def test_blocked_browser_mutation_does_not_touch_project(self):
        windows = self.web.app.state.request_limits.windows
        windows["edit"] = Window(1, 1)
        self.assertEqual(self.post("/projects", name="accepted").status_code, 303)
        blocked = self.post("/projects", name="not-created")
        self.assertEqual(blocked.status_code, 429)
        self.assertNotIn("not-created", self.web.get("/").text)
        self.assertIn("accepted", self.web.get("/").text)
        self.assertEqual(self.web.post("/projects", data={"name": "not-created"}).status_code, 403)
        self.assertEqual(self.send("status").status_code, 200)
