import re
import secrets
from unittest.mock import patch

from test_suite_web import ORIGIN, App, SuiteCase

from redrag.service import suite_privacy


class ErasureTests(SuiteCase):
    def erase(self, project=None, **values):
        key = self.project if project is None else project
        fields = {"password": self.password, "confirmation": key[:8] if key else self.name, "erase": "yes"}
        fields.update(values)
        return self.post("/account/erase", project=key, **fields)

    def test_owner_closes_project_then_account_and_removes_issued_access(self):
        suite = self.prepare(App("F1"))
        run = self.queue(suite)
        suite.once("test-F1")
        page = self.web.get("/account/data")
        self.assertIn(self.project[:8], page.text)
        self.assertNotIn(self.password, page.text)
        session = self.web.cookies.get("__Host-redrag_session")
        self.assertEqual(self.erase("").status_code, 409)
        self.assertEqual(self.erase(password=secrets.token_urlsafe(16)).status_code, 403)
        self.assertEqual(self.erase(confirmation="wrong").status_code, 400)
        self.assertEqual(self.erase(erase="").status_code, 400)
        self.assertEqual(self.web.get(self.url + "/runs/" + run).status_code, 200)
        self.assertEqual(self.erase().status_code, 303)
        self.assertEqual(self.web.get(self.url + "/runs/" + run).status_code, 404)
        self.assertNotEqual(self.send("status").status_code, 200)
        with self.store._connect() as db:
            for table in (
                "projects",
                "web_projects",
                "guided_devices",
                "suite_pages",
                "suite_directory",
                "suite_cases",
                "suite_runs",
                "suite_usage",
                "suite_alerts",
            ):
                self.assertIsNone(
                    db.execute(
                        f"SELECT 1 FROM redrag.{table} WHERE project_id=%s", (self.project,)
                    ).fetchone()
                )
        self.assertIn("내 계정 영구 삭제", self.web.get("/account/data").text)
        self.assertEqual(self.erase("").status_code, 303)
        self.web.cookies.set("__Host-redrag_session", session)
        self.assertEqual(self.web.get("/account/data").status_code, 303)
        with self.store._connect() as db:
            for table in ("web_users", "web_sessions", "web_user_recovery"):
                self.assertIsNone(
                    db.execute(f"SELECT 1 FROM redrag.{table} WHERE username=%s", (self.name,)).fetchone()
                )

    def test_binding_to_account_and_session_after_password_check(self):
        session = self.web.cookies.get("__Host-redrag_session")

        def after_check(password, salt):
            with self.store._connect() as db:
                current = db.execute(
                    "SELECT password_hash FROM redrag.web_users WHERE username=%s", (self.name,)
                ).fetchone()
                db.execute("DELETE FROM redrag.web_sessions WHERE username=%s", (self.name,))
                return current["password_hash"]

        with patch.object(suite_privacy, "_password_hash", after_check):
            self.assertEqual(
                suite_privacy.erase(self.store, self.name, session, self.password, self.project),
                "credentials",
            )
        self.assertEqual(self.post("/login", username=self.name, password=self.password).status_code, 303)
        self.assertEqual(self.web.get(self.url).status_code, 200)

    def test_no_cross_project_erasure_or_reuse_of_invitation_after_closure(self):
        name, pw = "peer-" + secrets.token_hex(4), secrets.token_urlsafe(18)
        headers = {"Origin": ORIGIN}

        def signup():
            self.assertEqual(
                self.client.post(
                    "/signup", headers=headers, data={"username": name, "password": pw, "confirm": pw}
                ).status_code,
                200,
            )

        def remove(project, confirm):
            return self.client.post(
                "/account/erase",
                headers=headers,
                data={"project": project, "confirmation": confirm, "password": pw, "erase": "yes"},
            )

        url = self.url + "/invite"
        self.assertEqual(self.post(url, recipient=name, role="viewer").status_code, 404)
        signup()
        offer = self.post(url, recipient=name, role="viewer")
        code = re.search("<code>([a-f0-9]{64})</code>", offer.text)[1]
        self.assertEqual(remove(self.project, self.project[:8]).status_code, 404)
        self.assertEqual(remove("", name).status_code, 303)
        signup()
        self.assertEqual(self.client.post("/shared", data={"code": code}, headers=headers).status_code, 404)
        self.assertEqual(self.web.get(self.url).status_code, 200)

    def test_active_run_or_unresolved_change_blocks_removal_but_queued_work_is_cancelled(self):
        suite = self.prepare(App("F6"))
        run = self.queue(suite)
        for phase in ("running", "blocked", "queued"):
            with self.store._connect() as db:
                db.execute("UPDATE redrag.suite_runs SET status=%s WHERE run_id=%s", (phase, run))
            if phase != "queued":
                self.assertEqual(self.erase().status_code, 409)
                self.assertEqual(self.web.get(self.url).status_code, 200)
        self.assertEqual(self.erase().status_code, 303)

    def test_transfer_and_legacy_data_prevent_cascade_deletion(self):
        with self.store._connect() as db:
            db.execute(
                """INSERT INTO redrag.suite_orders(order_id,project_id,mode,amount,status)
                VALUES (%s,%s,'transfer',10000,'pending')""",
                (secrets.token_hex(16), self.project),
            )
        self.assertEqual(self.erase().status_code, 409)
        with self.store._connect() as db:
            db.execute("UPDATE redrag.suite_orders SET status='void' WHERE project_id=%s", (self.project,))
            db.execute(
                """INSERT INTO redrag.targets(project_id,target_id,evidence_key_hash)
               VALUES (%s,'external',%s)""",
                (self.project, secrets.token_bytes(32)),
            )
        self.assertEqual(self.erase().status_code, 409)
        self.assertEqual(self.send("status").json()["state"], "active")
        self.assertEqual(self.web.get(self.url).status_code, 200)
