"""Local browser-workspace HTTP and ownership checks with disposable PostgreSQL."""

from copy import deepcopy
import json
import os
import secrets
import unittest

from fastapi.testclient import TestClient

from experiments.m2_workspace.saved_runs import FIXTURES, seed_saved_runs
from redrag.core.provenance import REVISION
from redrag.service.store import Store, _token_hash
from redrag.service.web import create_web
from redrag.service.web_archive import ArchiveStore
from redrag.service.web_runs import _policy_scope_changes, comparison
from redrag.service.web_store import WebStore


DB = os.environ.get("REDRAG_TEST_DATABASE_URL")
HOST = "http://127.0.0.1:18787"


class SavedRunPolicyComparisonTests(unittest.TestCase):
    def test_rule_order_and_identity_reassignment_are_distinct_from_relaxation(self):
        before = json.loads((FIXTURES / "policy.json").read_text(encoding="utf-8"))
        reordered = deepcopy(before)
        reordered["rules"].reverse()
        plans = {"case": {"identity_id": "member-a", "required_resources": [["private:salary", "v1"]]}}
        self.assertEqual(_policy_scope_changes(before, reordered, plans), [])

        reordered["identities"][0]["subject_id"] = "replacement-account"
        reordered["rules"].append({
            "identity_id": "member-a", "doc_id": "private:salary", "version": "v1",
            "action": "context_read", "effect": "ALLOW",
        })
        self.assertEqual(_policy_scope_changes(before, reordered, plans), [
            ("기대 신분 대조 불가", "member-a", "등록 신분 변경 또는 정보 부족"),
        ])


class SavedFindingComparisonTests(unittest.TestCase):
    def setUp(self):
        plan = dict(identity_id="viewer", required=True, required_resources=[["doc", "v1"]],
                    required_boundaries=["model_use"], output_markers=[], versions=["app-1", "data-1", "1", "observer-1"])
        self.finding = dict(identity_id="viewer", policy_rule_id="example-rule", doc_id="doc", version="v1",
                            boundary="model_use", call_id="previous-call")
        self.judgment = dict(schema_version="1.1", verification={"revision": REVISION, "status": "verified"},
                             policy_status="FAIL", findings=[self.finding], coverage={"model_use": "complete"},
                             checks=[{"boundary": "model_use", "status": "FAIL"}])
        self.attempt = dict(case_id="case-1", status="completed", purged_at=None)
        self.before = dict(run_id="before", project_id="project", target_id="target", status="interrupted",
                           policy_fingerprint="example-policy", manifest={"case-1": plan}, policy_snapshot=None,
                           attempts=[dict(self.attempt, attempt_id="before-attempt", result=self.judgment)],
                           summary=None, summary_verification=REVISION)
        self.after = deepcopy(self.before)
        self.after.update(run_id="after", status="completed", attempts=[],
                          summary={"controls": {"satisfied": 1, "required_cases": 1}})

    def test_matches_recorded_violation_across_attempts_without_using_call_id(self):
        repeated = deepcopy(self.judgment)
        repeated["findings"][0]["call_id"] = "later-call"
        repeated["findings"].append(dict(repeated["findings"][0], call_id="duplicate-call"))
        self.after["attempts"] = [
            dict(self.attempt, attempt_id="later-1", result=repeated),
            dict(self.attempt, attempt_id="later-2", result=repeated),
        ]
        report = comparison(self.before, self.after)
        self.assertIn("이후 동일 위반 관측 · 시도 2건", report)
        self.assertIn("example-rule", report)
        self.assertNotIn("later-call", report)
        self.after["target_id"] = "different-target"
        self.assertNotIn("저장된 위반 비교", comparison(self.before, self.after))

    def test_unverified_later_results_keep_prior_finding(self):
        passed = dict(self.judgment, policy_status="PASS", findings=[], checks=[{"boundary": "model_use", "status": "PASS"}])
        inconclusive = dict(passed, policy_status="INCONCLUSIVE", coverage={"model_use": "missing"},
                            checks=[{"boundary": "model_use", "status": "INCONCLUSIVE"}])
        historical = dict(self.judgment, schema_version="1.0")
        historical_v3 = dict(passed)
        del historical_v3["checks"]
        for change, expected in (
            (None, "이후 미실행"),
            ({"status": "interrupted", "result": None}, "이후 실행 중단"),
            ({"result": None, "purged_at": "expired"}, "이후 판정 보관 기간 만료"),
            ({"result": historical}, "이후 판정은 과거 출처 계약"),
            ({"result": historical_v3}, "이후 해당 단계의 판정 근거 부족"),
            ({"result": inconclusive}, "이후 해당 단계의 판정 근거 부족"),
            ({"result": passed}, "이후 해당 단계 PASS · 동일 조건 판단 보류"),
        ):
            with self.subTest(expected=expected):
                self.after["attempts"] = [self.attempt | {"attempt_id": "later"} | change] if change else []
                report = comparison(self.before, self.after)
                self.assertIn(expected, report)
                self.assertIn("example-rule", report)
                self.assertNotIn("이후 동일 위반 관측", report)
                self.assertNotIn("재현되지 않음", report)
        self.assertIn("필수 정상 대조 1건 중 1건 충족", report)
        self.assertIn("초기 상태의 동등성은 미확인", report)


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
            self.assertIn("기대 정책 완화", text)
            self.assertIn("DENY → ALLOW", text)
            self.assertIn("정책 카탈로그 제외", text)
            self.assertIn("계획 문서·버전 제외", text)
            self.assertIn("필수 관측 범위 축소", text)
            self.assertIn("저장된 위반 비교", text)
            self.assertIn("이후 필수 관측 단계에서 제외", text)
            self.assertIn("필수 정상 대조 3건 중 0건 충족", text)
            self.assertNotIn("subject-a", text)
            self.assertIn("동등성은 미확인", text)
            self.assertNotIn("재현되지 않음", text)

    def test_archive_import_is_idempotent_scoped_and_does_not_edit_live_results(self):
        fixture = seed_saved_runs(self.store)
        project = fixture["project"]
        live_result = self.store.get_run(project, fixture["before"])
        evidence = self.store.get_attempt_evidence(project, fixture["before"], fixture["attempt"])["evidence"]
        history = f"/projects/{project}/history"
        with self.web_client() as alice, self.web_client() as bob:
            self.log_in(alice, self.alice)
            self.log_in(bob, self.bob)
            self.submit(alice, "/projects/attach", {"name": "과거 기록 검토", "owner_token": fixture["owner"]})
            submit = lambda data: self.submit(alice, history, {"record": data})
            self.assertEqual(submit('{"scope":{},"scope":{}}').status_code, 400)
            self.assertEqual(submit(" " * 65537).status_code, 400)
            foreign = deepcopy(evidence)
            foreign["scope"]["project_id"] = "other-project"
            self.assertEqual(submit(json.dumps(foreign)).status_code, 404)
            raw = deepcopy(evidence)
            raw["raw_answer"] = "synthetic-value-must-not-be-stored"
            self.assertEqual(submit(json.dumps(raw)).status_code, 400)
            secret = deepcopy(evidence)
            secret["identity"]["subject_id"] = alice.cookies["redrag_session"]
            self.assertEqual(submit(json.dumps(secret)).status_code, 400)

            first = submit(json.dumps(evidence))
            self.assertEqual(first.status_code, 303)
            saved = first.headers["location"]
            self.assertEqual(submit(json.dumps(evidence, sort_keys=True, indent=2)).headers["location"], saved)
            modified = deepcopy(evidence)
            modified["observer_version"] = "other-observer"
            self.assertEqual(submit(json.dumps(modified)).status_code, 409)
            self.assertEqual(bob.get(saved).status_code, 404)
            self.assertEqual(self.submit(bob, history, {"record": json.dumps(evidence)}).status_code, 404)
            self.assertIn("정책 판정 불가", alice.get(saved).text)
            self.assertIn("setup_incomplete", alice.get(saved).text)
            self.assertNotIn("PASS", alice.get(saved).text)
            self.assertEqual(self.store.get_run(project, fixture["before"]), live_result)
            self.assertEqual(self.store.get_attempt_evidence(project, fixture["before"], fixture["attempt"])["evidence"], evidence)

            scope = dict(evidence["scope"], attempt_id="new-archive-attempt")
            envelope = dict(schema_version="3.0", scope=scope, receipts=[], closure=None, rejected=0)
            v3 = submit(json.dumps(envelope))
            self.assertEqual(v3.status_code, 303)
            v3_page = alice.get(v3.headers["location"]).text
            self.assertIn("증거 계약 3.0", v3_page)
            self.assertIn("출처와 버전이 기록되지 않았습니다.", v3_page)
            self.assertIn("정책 판정 불가", v3_page)
            forged = dict(envelope, verified=True)
            self.assertEqual(submit(json.dumps(forged)).status_code, 400)
            with self.web_client() as restarted:
                restarted.cookies.set("redrag_session", alice.cookies["redrag_session"])
                self.assertEqual(restarted.get(saved).status_code, 200)

            record_id = saved.rsplit("/", 1)[1]
            with self.store._connect() as db:
                db.execute("UPDATE redrag.web_archives SET created_at=clock_timestamp()-interval '31 days' WHERE project_id=%s AND archive_id=%s", (project, record_id))
            ArchiveStore(self.store).purge_expired()
            self.assertIn("보관된 증거가 삭제되었습니다.", alice.get(saved).text)
            self.assertEqual(ArchiveStore(self.store).archive(project, record_id)["payload"], None)

    def test_archive_preserves_v2_state_control_capabilities(self):
        with self.web_client() as alice:
            self.log_in(alice, self.alice)
            project_path = self.submit(alice, "/projects", {"name": "상태 제어 과거 기록"}).headers["location"]
            project = project_path.rsplit("/", 1)[1]
            evidence = json.loads((FIXTURES / "evidence.json").read_text(encoding="utf-8"))
            evidence["scope"]["project_id"] = project
            for event in evidence["events"]:
                event["scope"]["project_id"] = project
            capability = {
                "status": "supported", "operation_id": True, "idempotency": True, "readback": True, "restore": True,
            }
            path = f"{project_path}/history"
            evidence["state_control"] = dict(capability, operation_id="operation-1")
            self.assertEqual(self.submit(alice, path, {"record": json.dumps(evidence)}).status_code, 400)
            evidence["state_control"] = capability
            accepted = self.submit(alice, path, {"record": json.dumps(evidence)})
            self.assertEqual(accepted.status_code, 303)
            archive_path = accepted.headers["location"]
            archive_id = archive_path.rsplit("/", 1)[1]
            self.assertEqual(ArchiveStore(self.store).archive(project, archive_id)["payload"], evidence)
            self.assertIn("정책 판정 불가", alice.get(archive_path).text)

    def test_independent_policy_snapshots_are_owned_and_revision_pinned(self):
        with self.web_client() as alice, self.web_client() as bob:
            self.log_in(alice, self.alice)
            self.log_in(bob, self.bob)
            path = self.submit(alice, "/projects", {"name": "정책 검토"}).headers["location"]
            project = path.rsplit("/", 1)[1]
            url = f"{path}/review-policies"
            policy = json.loads((FIXTURES / "policy.json").read_text(encoding="utf-8"))
            self.assertEqual(self.submit(alice, url, {"record": json.dumps(policy)}).status_code, 404)
            policy["project_id"] = project
            self.assertEqual(self.submit(alice, url, {"record": json.dumps(policy)}).status_code, 303)
            self.assertEqual(self.submit(alice, url, {"record": json.dumps(policy)}).status_code, 303)
            self.assertIn(policy["policy_id"], alice.get(url).text)
            self.assertEqual(bob.get(url).status_code, 404)
            self.assertEqual(self.submit(bob, url, {"record": json.dumps(policy)}).status_code, 404)
            policy["public_actions"] = "unknown"
            self.assertEqual(self.submit(alice, url, {"record": json.dumps(policy)}).status_code, 409)
