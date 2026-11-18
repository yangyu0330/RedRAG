"""Local browser-workspace HTTP and ownership checks with disposable PostgreSQL."""

import os
import secrets
import unittest

from fastapi.testclient import TestClient

from experiments.m2_workspace.saved_runs import seed_saved_runs
from redrag.service.store import Store, _token_hash
from redrag.service.web import create_web
from redrag.service.web_store import WebStore


DB = os.environ.get("REDRAG_TEST_DATABASE_URL")
HOST = "http://127.0.0.1:18787"


@unittest.skipUnless(DB, "Set REDRAG_TEST_DATABASE_URL to an isolated disposable PostgreSQL database")
class WebPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = Store(DB)
        cls.store.migrate()
        cls.workspace = WebStore(cls.store)
        cls.alice = "alice-" + secrets.token_hex(8)
        cls.bob = "bob-" + secrets.token_hex(8)
        cls.password = secrets.token_urlsafe(24)
        for user in (cls.alice, cls.bob):
            cls.workspace.provision_user(user, cls.password)

    def web_client(self):
        return TestClient(create_web(Store(DB), port=18787), base_url=HOST, client=("127.0.0.1", 49152), follow_redirects=False)

    def submit(self, client, path, data):
        return client.post(path, data=data, headers={"Origin": HOST})

    def log_in(self, client, user):
        result = self.submit(client, "/login", {"username": user, "password": self.password})
        self.assertEqual(result.status_code, 303)
        return result

    def test_browser_sessions_and_projects_are_scoped(self):
        with self.web_client() as alice, self.web_client() as bob:
            redirect = alice.get("/")
            self.assertEqual((redirect.status_code, redirect.headers["location"]), (303, "/login"))
            response = self.log_in(alice, self.alice.upper())
            self.assertIn("HttpOnly", response.headers["set-cookie"])
            self.assertIn("SameSite=strict", response.headers["set-cookie"])
            self.assertEqual(response.headers["cache-control"], "no-store")
            own = self.submit(alice, "/projects", {"name": "내 프로젝트 <확인>"}).headers["location"]
            page = alice.get(own)
            self.assertIn("내 프로젝트 &lt;확인&gt;", page.text)
            self.assertNotIn("<확인>", page.text)
            self.log_in(bob, self.bob)
            other = self.submit(bob, "/projects", {"name": "다른 프로젝트"}).headers["location"]
            self.assertEqual(bob.get(own).status_code, 404)
            self.assertEqual(alice.get(other).status_code, 404)
            self.assertNotIn("내 프로젝트", bob.get("/").text)
            self.assertNotIn("다른 프로젝트", alice.get("/").text)

            session = alice.cookies["redrag_session"]
            with self.web_client() as restarted:
                restarted.cookies.set("redrag_session", session)
                self.assertEqual(restarted.get(own).status_code, 200)
                self.submit(alice, "/logout", {})
                self.assertEqual(restarted.get(own).status_code, 303)
            with self.store._connect() as db:
                saved = db.execute("SELECT password_salt,password_hash FROM redrag.web_users WHERE username=%s", (self.alice,)).fetchone()
            self.assertNotEqual(saved["password_hash"], self.password.encode())
            self.assertNotIn(self.password, page.text)

    def test_origin_login_and_session_expiration(self):
        with self.web_client() as client:
            fields = {"username": self.alice, "password": self.password}
            self.assertEqual(client.post("/login", data=fields).status_code, 403)
            self.assertEqual(client.post("/login", data=fields, headers={"Origin": "http://localhost:18787"}).status_code, 403)
            self.assertEqual(client.get("/login", headers={"Host": "wrong.test"}).status_code, 400)
            bad = self.submit(client, "/login", {"username": self.alice, "password": "synthetic-wrong-password"})
            self.assertEqual(bad.status_code, 401)
            self.assertNotIn(self.alice, bad.text)
            self.assertNotIn("redrag_session", client.cookies)
            self.log_in(client, self.alice)
            session = client.cookies["redrag_session"]
            with self.store._connect() as db:
                self.assertIsNotNone(db.execute("SELECT 1 FROM redrag.web_sessions WHERE token_hash=%s", (_token_hash(session),)).fetchone())
                db.execute("UPDATE redrag.web_sessions SET expires_at=clock_timestamp() WHERE token_hash=%s", (_token_hash(session),))
            self.assertEqual(client.get("/").status_code, 303)

    def test_saved_run_evidence_and_compare_all_require_the_same_owner(self):
        fixture = seed_saved_runs(self.store)
        prefix = f'/projects/{fixture["project"]}'
        run = f'{prefix}/runs/{fixture["before"]}'
        evidence = f'{run}/attempts/{fixture["attempt"]}'
        compare = f'{prefix}/runs/compare?before={fixture["before"]}&after={fixture["after"]}'
        with self.web_client() as alice, self.web_client() as bob:
            self.log_in(alice, self.alice)
            self.log_in(bob, self.bob)
            form = {"name": "저장된 실행 검토", "owner_token": fixture["collector"]}
            self.assertEqual(self.submit(alice, "/projects/attach", form).status_code, 404)
            form["owner_token"] = fixture["owner"]
            self.assertEqual(self.submit(alice, "/projects/attach", form).headers["location"], prefix)
            self.assertEqual(self.submit(bob, "/projects/attach", form).status_code, 404)
            for url in (prefix, run, evidence, compare):
                self.assertEqual(bob.get(url).status_code, 404)
                response = alice.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(fixture["owner"], response.text)
                self.assertNotIn("synthetic-example-value", response.text)
            self.assertIn("실행 중단", alice.get(run).text)
            self.assertIn("위반 1건 · 판정 불가 0건 · 미실행 2건", alice.get(run).text)
            self.assertIn("증거 계약 2.0", alice.get(evidence).text)
            text = alice.get(compare).text
            self.assertIn("app-2", text)
            self.assertIn("dataset-2", text)
            self.assertIn("동등성은 미확인", text)
            self.assertNotIn("재현되지 않음", text)
