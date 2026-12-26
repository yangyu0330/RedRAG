import re
import secrets
import unittest
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from test_suite_web import ORIGIN, App, SuiteCase

from redrag.core.provenance import digest
from redrag.sdk.ledger import LocalError
from redrag.service.suite_ci import workflow
from redrag.service.suite_jobs import tick


class TeamTests(SuiteCase):
    def other(self):
        web = self.enterContext(
            TestClient(self.web.app, base_url=ORIGIN, follow_redirects=False, client=("127.0.0.1", 49151))
        )
        name = "peer-" + secrets.token_hex(5)
        pw = secrets.token_urlsafe(20)
        self.assertEqual(
            web.post(
                "/signup", data={"username": name, "password": pw, "confirm": pw}, headers={"Origin": ORIGIN}
            ).status_code,
            200,
        )
        return web, name

    def test_addressed_invite_roles_share_and_revoke(self):
        suite = self.prepare(App("F1"))
        peer, name = self.other()
        self.assertIn("초대와 공유", peer.get("/").text)
        self.assertEqual(peer.get(self.url).status_code, 404)
        run = self.queue(suite)
        result = suite.once("test-F1")
        path = self.url + "/runs/" + run
        for role in ("viewer", "operator"):
            invite = self.post(self.url + "/invite", recipient=name, role=role)
            code = re.search("<code>([a-f0-9]{64})</code>", invite.text)[1]
            self.assertEqual(self.post("/shared", code=code).status_code, 404)

            def join(code=code):
                return peer.post("/shared", data={"code": code}, headers={"Origin": ORIGIN})

            self.assertEqual(join().status_code, 303)
            self.assertEqual(join().status_code, 404)
            self.assertIn(self.url, peer.get("/shared").text)
            self.assertEqual(peer.get(self.url).status_code, 200)
            self.assertEqual(peer.get(self.url + "/cases/test-F1/policy.csv").status_code, 404)
            self.assertEqual(peer.get(path + "/report.json").json()["result"], result)
            self.assertEqual(peer.get(self.url + "/usage").status_code, 404)
            self.assertEqual(
                peer.post(
                    self.url + "/invite",
                    data={"recipient": self.name, "role": "operator"},
                    headers={"Origin": ORIGIN},
                ).status_code,
                404,
            )
            post = peer.post(
                self.url + "/queue",
                data={"name": "test-F1", "expected": self.approval, "prior": ""},
                headers={"Origin": ORIGIN},
            )
            self.assertEqual(post.status_code, 404 if role == "viewer" else 303)
        self.assertEqual(self.post(self.url + "/remove", recipient=name).status_code, 303)
        self.assertEqual(peer.get(path).status_code, 404)
        self.assertEqual(self.post(self.url + "/share", recipient=name, run=run).status_code, 303)
        self.assertIn(path, peer.get("/shared").text)
        self.assertEqual(peer.get(path).status_code, 200)
        self.assertEqual(peer.get(self.url).status_code, 404)
        self.assertEqual(peer.get(self.url + "/team").status_code, 404)
        self.assertEqual(self.post(self.url + "/unshare", recipient=name, run=run).status_code, 303)
        self.assertEqual(peer.get(path + "/report.json").status_code, 404)

    def test_ci_restricted_tokens_and_usage(self):
        suite = self.prepare(App("F1"))
        self.assertEqual(self.post(self.url + "/limits", limit="1", price="25").status_code, 303)

        def auth(mode):
            response = self.post(self.url + "/ci", mode=mode, name="test-F1", expected=self.approval)
            token = re.search("<code>([a-f0-9]{64})</code>", response.text)[1]
            return {"Authorization": "Bearer " + token, "Origin": ORIGIN}

        ci = f"/suite-ci/{self.project}"
        read = auth("read")
        self.assertEqual(self.client.post(ci + "/queue", headers=read).status_code, 403)
        run = auth("queue")
        self.assertEqual(self.client.post(ci + "/queue", headers=read).status_code, 401)
        self.assertEqual(self.web.post(ci + "/queue", headers=run).status_code, 401)
        rid = self.client.post(ci + "/queue", headers=run).json()["run"]
        detail = ci + "/runs/" + rid
        self.assertEqual(self.client.get(detail, headers=run).json()["status"], "queued")
        with self.assertRaisesRegex(LocalError, "budget_exceeded"):
            suite.once("test-F1")
        self.assertEqual(self.post(self.url + "/limits", limit="3", price="25").status_code, 303)
        result = suite.once("test-F1")
        self.assertEqual(result["calls"], 2)
        self.assertEqual(result["tokens"], 512)
        self.assertEqual(self.client.get(detail, headers=run).json()["result"], result)
        self.assertIn('failures="1"', self.client.get(detail + "/junit.xml", headers=run).text)
        self.assertEqual(self.client.get(ci + "/runs/" + ("0" * 32), headers=run).status_code, 404)
        self.assertIn("12.80원", self.web.get(self.url + "/usage").text)
        self.assertIn("위반 발견", self.web.get(self.url + "/team").text)
        self.assertEqual(
            self.post(self.url + "/ci", mode="revoke", name="test-F1", expected=self.approval).status_code,
            303,
        )
        self.assertEqual(self.client.get(detail, headers=run).status_code, 401)

    def test_key_withdrawal_or_rotation_cancels_queued_ci_only(self):
        suite = self.prepare(App("F5", fixed=True))

        def issue(mode):
            return self.post(
                self.url + "/ci",
                mode=mode,
                name="test-F5",
                expected=self.approval,
                **({"change": "yes"} if mode == "queue" else {}),
            )

        for mode in ("read", "revoke"):
            key = re.search("<code>([a-f0-9]{64})</code>", issue("queue").text)[1]
            ci = f"/suite-ci/{self.project}"
            headers = {"Authorization": "Bearer " + key, "Origin": ORIGIN}
            queued = self.client.post(ci + "/queue", headers=headers).json()["run"]
            self.assertIn("키 폐기", self.web.get(self.url + "/cases/test-F5").text)
            self.assertIn(issue(mode).status_code, (200, 303))
            self.assertIsNone(suite.once("test-F5", allow_change=True))
            self.assertEqual(
                self.web.get(self.url + "/runs/" + queued + "/report.json").json()["status"], "cancelled"
            )
        self.queue(suite)
        issue("read")
        issue("revoke")
        self.assertEqual(suite.once("test-F5", allow_change=True)["exit_code"], 0)

    def test_retiring_one_case_keeps_reports_and_cancels_future_jobs(self):
        app = App("F1")
        suite = self.prepare(app)
        first = self.queue(suite)
        suite.once("test-F1")
        second = self.queue(suite)
        with self.store._connect() as db:
            plan = db.execute(
                "SELECT plan FROM redrag.suite_cases WHERE project_id=%s AND name='test-F1'", (self.project,)
            ).fetchone()["plan"]
        data = {"name": "test-F1", "expected": digest([suite.offer(app.case()), plan])}
        self.assertNotEqual(self.post(self.url + "/retire", confirm="no", **data).status_code, 303)
        self.assertEqual(self.post(self.url + "/retire", confirm="retire", **data).status_code, 303)
        self.assertEqual(self.web.get(self.url + "/cases/test-F1").status_code, 404)

        def read(rid):
            return self.web.get(self.url + "/runs/" + rid + "/report.json").json()

        self.assertEqual(read(first)["result"]["verdict"], "FAIL")
        self.assertEqual(read(second)["status"], "cancelled")
        self.assertEqual(suite.publish()["cases"], 1)
        self.assertIn("정책 확인 필요", self.web.get(self.url).text)

    def test_schedules_once_and_stop(self):
        suite = self.prepare(App("F5", fixed=True))
        data = {"expected": self.approval, "name": "test-F5", "minutes": "60"}
        self.assertEqual(self.post(self.url + "/schedule", **data).status_code, 409)
        self.assertEqual(self.post(self.url + "/schedule", **data, change="yes").status_code, 303)

        def due():
            with self.store._connect() as db:
                db.execute(
                    "UPDATE redrag.suite_cases SET next_due=clock_timestamp() WHERE project_id=%s",
                    (self.project,),
                )
            with ThreadPoolExecutor(3) as pool:
                list(pool.map(tick, [self.store] * 3))

        try:
            due()
            result = suite.once("test-F5", allow_change=True)
            self.assertEqual(result["exit_code"], 0)
            self.assertIsNone(suite.once("test-F5", allow_change=True))
            due()
        finally:
            data["minutes"] = "0"
            self.assertEqual(self.post(self.url + "/schedule", **data).status_code, 303)
        self.assertIsNone(suite.once("test-F5", allow_change=True))

    def test_support_and_storage_filters(self):
        app = App("F2")
        suite = self.prepare(app)
        self.queue(suite)
        suite.once("test-F2")
        self.assertEqual(self.web.get(self.url + "/sources").status_code, 200)
        self.assertIn("v2", self.web.get(self.url + "/sources?doc=guide").text)
        self.assertEqual(self.post(self.url + "/support", topic="privacy", code="request").status_code, 303)
        self.assertIn("접수", self.web.get(self.url + "/usage").text)
        self.assertEqual(self.post(self.url + "/support", topic="privacy", code="raw text").status_code, 409)
        with self.store._connect() as db:
            packet = db.execute(
                "SELECT packet FROM redrag.suite_runs WHERE project_id=%s", (self.project,)
            ).fetchone()["packet"]
        self.assertNotIn("normal-18283", str(packet))
        self.assertNotIn("Where is the guide", str(packet))
        self.assertEqual(self.send("suite-finish", packet=packet).status_code, 200)
        packet["body"]["observations"][0]["principal"] = "0" * 64
        self.assertEqual(self.send("suite-finish", packet=packet).status_code, 409)


class WorkflowTests(unittest.TestCase):
    def test_generated_python(self):
        from textwrap import dedent

        for mode in ("queue", "read"):
            source = workflow("https://workspace.example", "0" * 32, "case-a", mode)
            compile(dedent(source.split("run: |\n")[-1]), "<workflow>", "exec")
            self.assertIn("secrets.REDRAG_CI_TOKEN", source)
            self.assertNotIn("checkout@", source)
