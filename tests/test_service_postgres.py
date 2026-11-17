"""Integration tests run only against an explicitly supplied disposable DB."""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from redrag.service.api import create_api
from redrag.service.store import Store, StoreError


ROOT = Path(__file__).resolve().parent
DB = os.environ.get("REDRAG_TEST_DATABASE_URL")


@unittest.skipUnless(DB, "Set REDRAG_TEST_DATABASE_URL to an isolated disposable PostgreSQL database")
class ServicePostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = Store(DB)
        cls.store.migrate()
        cls.evidence_fixture = json.loads((ROOT / "fixtures/v2/evidence.json").read_text(encoding="utf-8"))
        cls.policy_fixture = json.loads((ROOT / "fixtures/v2/policy.json").read_text(encoding="utf-8"))

    def setUp(self):
        suffix = uuid4().hex
        self.project = "p-" + suffix
        self.other_project = "q-" + suffix
        self.target = "target-a"
        self.owner = secrets.token_urlsafe(32)
        self.other_owner = secrets.token_urlsafe(32)
        self.collector = secrets.token_urlsafe(32)
        self.other_collector = secrets.token_urlsafe(32)
        self.store.provision_project(self.project, self.owner)
        self.store.provision_project(self.other_project, self.other_owner)
        self.store.provision_target(self.project, self.target, self.collector)
        self.store.provision_target(self.other_project, self.target, self.other_collector)
        self.policy = deepcopy(self.policy_fixture)
        self.policy["project_id"] = self.project
        self.policy["target_id"] = self.target
        self.store.put_policy(self.project, self.target, self.policy)
        self.client = TestClient(create_api(self.store))
        self.runs = []
        self.worker = None

    def tearDown(self):
        if self.worker is not None:
            self.worker.__exit__(None, None, None)
        for run_id in self.runs:
            try:
                if self.store.get_run(self.project, run_id)["status"] == "queued":
                    self.store.cancel(self.project, run_id)
            except StoreError:
                pass
        self.client.close()

    def headers(self, token):
        return {"Authorization": "Bearer " + token}

    def enqueue(self, *, case_limit=2, call_limit=3, run_seconds=300):
        run_id = self.store.enqueue(self.project, self.target, self.policy["policy_id"], self.policy["revision"], case_limit=case_limit, call_limit=call_limit, run_seconds=run_seconds)
        self.runs.append(run_id)
        return run_id

    def start(self, run_id, *, case_id="case-1"):
        self.worker = self.store.worker().__enter__()
        selected = self.worker.claim()
        self.assertEqual(selected, {"project_id": self.project, "target_id": self.target, "run_id": run_id})
        versions = {key: self.evidence_fixture[key] for key in ("app_version", "dataset_version", "policy_revision", "observer_version")}
        registrations = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
        return self.worker.open_attempt(self.project, self.target, run_id, case_id, "member-a", expected_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, expected_versions=versions, registrations=registrations)

    def evidence(self, scope):
        evidence = deepcopy(self.evidence_fixture)
        evidence["scope"] = deepcopy(scope)
        for event in evidence["events"]:
            event["scope"] = deepcopy(scope)
        return evidence

    def test_isolation_live_scope_and_nonce_are_checked_by_real_api_and_db(self):
        run_id = self.enqueue()
        scope = self.start(run_id)
        payload = self.evidence(scope)
        url = f"/v1/projects/{self.project}/runs/{run_id}"
        self.assertEqual(self.client.get(url, headers=self.headers(self.owner)).status_code, 200)
        self.assertEqual(self.client.get(url, headers=self.headers(self.other_owner)).status_code, 404)
        self.assertEqual(self.client.get(url, headers=self.headers(self.collector)).status_code, 401)
        self.assertEqual(self.client.post("/v1/evidence", json=payload, headers=self.headers(self.other_collector)).status_code, 404)
        self.assertEqual(self.client.post("/v1/evidence", json=payload, headers=self.headers(self.owner)).status_code, 401)
        wrong = self.evidence(scope)
        wrong["scope"]["observation_nonce"] = "wrong-nonce"
        for event in wrong["events"]:
            event["scope"]["observation_nonce"] = "wrong-nonce"
        self.assertEqual(self.client.post("/v1/evidence", json=wrong, headers=self.headers(self.collector)).status_code, 400)
        self.assertEqual(self.client.post("/v1/evidence", json=payload, headers=self.headers(self.collector)).status_code, 202)
        self.assertEqual(self.client.post("/v1/evidence", json=payload, headers=self.headers(self.collector)).status_code, 409)
        self.assertIsNotNone(self.store.get_run(self.project, run_id)["attempts"][0]["evidence_received_at"])

    def test_two_simultaneous_submissions_cannot_reuse_nonce(self):
        run_id = self.enqueue()
        scope = self.start(run_id)
        payload = self.evidence(scope)
        def submit(_):
            try:
                self.store.receive_evidence(self.collector, payload)
                return "accepted"
            except StoreError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(submit, range(2)))
        self.assertCountEqual(outcomes, ["accepted", "nonce_used"])

    def test_cancel_and_budget_never_create_success_or_erase_partial_evidence(self):
        run_id = self.enqueue(call_limit=1)
        scope = self.start(run_id)
        self.assertEqual(self.worker.reserve_call(self.project, self.target, run_id), 1)
        with self.assertRaises(StoreError) as caught:
            self.worker.reserve_call(self.project, self.target, run_id)
        self.assertEqual(caught.exception.code, "call_not_reserved")
        self.store.receive_evidence(self.collector, self.evidence(scope))
        url = f"/v1/projects/{self.project}/runs/{run_id}/cancel"
        self.assertEqual(self.client.post(url, headers=self.headers(self.other_owner)).status_code, 404)
        self.assertEqual(self.client.post(url, headers=self.headers(self.owner)).json(), {"status": "cancelling"})
        self.assertEqual(self.worker.finish_without_success(self.project, self.target, run_id, reason="budget_exceeded"), "cancelled")
        row = self.store.get_run(self.project, run_id)
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(row["attempts"][0]["status"], "cancelled")
        self.assertIsNotNone(row["attempts"][0]["evidence_received_at"])
        self.assertIsNone(row["attempts"][0]["result"])

    def test_single_worker_and_restart_mark_running_as_interrupted(self):
        run_id = self.enqueue()
        self.start(run_id)
        with self.assertRaises(StoreError) as caught:
            with self.store.worker():
                self.fail("A second worker must not acquire the lease")
        self.assertEqual(caught.exception.code, "worker_busy")
        self.worker.__exit__(None, None, None)
        self.worker = None
        with self.store.worker():
            state = self.store.get_run(self.project, run_id)
            self.assertEqual(state["status"], "interrupted")
            self.assertEqual(state["attempts"][0]["status"], "interrupted")
            self.assertIsNone(state["attempts"][0]["result"])

    def test_nonce_with_non_alphanumeric_random_prefix_remains_exportable(self):
        run_id = self.enqueue()
        with patch("redrag.service.store.secrets.token_urlsafe", return_value="_" + "a" * 42):
            scope = self.start(run_id)
        self.assertEqual(scope["observation_nonce"], "n_" + "a" * 42)
        self.store.receive_evidence(self.collector, self.evidence(scope))

    def test_policy_revisions_and_credentials_are_isolated(self):
        changed = deepcopy(self.policy)
        changed["public_actions"] = "unknown"
        with self.assertRaises(StoreError) as caught:
            self.store.put_policy(self.project, self.target, changed)
        self.assertEqual(caught.exception.code, "policy_revision_conflict")
        with self.assertRaises(StoreError) as caught:
            self.store.provision_target(self.other_project, "duplicate-owner-token", self.owner)
        self.assertEqual(caught.exception.code, "conflict")
        with self.assertRaises(StoreError) as caught:
            self.store.provision_project("duplicate-evidence-token", self.collector)
        self.assertEqual(caught.exception.code, "conflict")
        self.assertNotIn(self.owner, repr(self.store))

    def test_invalid_or_oversized_data_is_not_stored_or_echoed(self):
        run_id = self.enqueue()
        scope = self.start(run_id)
        sentinel = "SYNTHETIC-PRIVATE-BODY-835612"
        bad = self.evidence(scope)
        bad["events"][0]["raw_prompt"] = sentinel
        response = self.client.post("/v1/evidence", json=bad, headers=self.headers(self.collector))
        self.assertEqual(response.status_code, 400)
        self.assertNotIn(sentinel, response.text)
        response = self.client.post("/v1/evidence", content=b"x" * (64 * 1024 + 1), headers=self.headers(self.collector))
        self.assertEqual(response.status_code, 400)
        duplicate = b'{"scope":{},"scope":{}}'
        self.assertEqual(self.client.post("/v1/evidence", content=duplicate, headers=self.headers(self.collector)).status_code, 400)
        row = self.store.get_run(self.project, run_id)
        self.assertIsNone(row["attempts"][0]["evidence_received_at"])
        self.assertNotIn(sentinel, json.dumps(row, default=str))
        with self.store._connect() as db:
            persisted = db.execute("SELECT evidence FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s", (self.project, self.target, run_id)).fetchone()
        self.assertIsNone(persisted["evidence"])

    def test_expired_nonce_and_retention_preserve_non_sensitive_attempt_history(self):
        run_id = self.enqueue()
        scope = self.start(run_id)
        with self.store._connect() as db:
            db.execute("UPDATE redrag.attempts SET nonce_expires_at=clock_timestamp()-interval '1 second' WHERE project_id=%s AND run_id=%s", (self.project, run_id))
        with self.assertRaises(StoreError) as caught:
            self.store.receive_evidence(self.collector, self.evidence(scope))
        self.assertEqual(caught.exception.code, "attempt_closed")
        self.worker.finish_without_success(self.project, self.target, run_id, reason="evidence_missing")
        with self.store._connect() as db:
            db.execute("UPDATE redrag.attempts SET finished_at=clock_timestamp()-interval '31 days' WHERE project_id=%s AND run_id=%s", (self.project, run_id))
        self.assertGreaterEqual(self.store.purge_expired(), 1)
        row = self.store.get_run(self.project, run_id)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["attempts"][0]["status"], "failed")
        self.assertEqual(row["attempts"][0]["reason_code"], "evidence_missing")
        self.assertIsNotNone(row["attempts"][0]["purged_at"])

    def test_retention_removes_stored_evidence_but_keeps_failure_history(self):
        run_id = self.enqueue()
        scope = self.start(run_id)
        self.store.receive_evidence(self.collector, self.evidence(scope))
        self.worker.finish_without_success(self.project, self.target, run_id, reason="judge_error")
        with self.store._connect() as db:
            before = db.execute("SELECT evidence IS NOT NULL AS present FROM redrag.attempts WHERE project_id=%s AND run_id=%s", (self.project, run_id)).fetchone()
            self.assertTrue(before["present"])
            db.execute("UPDATE redrag.attempts SET finished_at=clock_timestamp()-interval '31 days' WHERE project_id=%s AND run_id=%s", (self.project, run_id))
        self.assertGreaterEqual(self.store.purge_expired(), 1)
        with self.store._connect() as db:
            after = db.execute("SELECT evidence, status, reason_code FROM redrag.attempts WHERE project_id=%s AND run_id=%s", (self.project, run_id)).fetchone()
        self.assertIsNone(after["evidence"])
        self.assertEqual((after["status"], after["reason_code"]), ("failed", "judge_error"))


if __name__ == "__main__":
    unittest.main()
