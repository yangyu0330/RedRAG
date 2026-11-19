"""Integration tests run only against an explicitly supplied disposable DB."""

from copy import deepcopy
from contextlib import closing, contextmanager
from dataclasses import asdict
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import httpx

from redrag.core.evidence import VERSION_KEYS
from redrag.connector.client import Account, JsonMapping, QueryResult, Target
from redrag.connector.transport import ConnectorError
from redrag.core.judge import CasePlan, fingerprint_policy, fingerprint_question, fingerprint_conditions
from redrag.observer.export import EvidenceExporter, ExportPolicy
from redrag.service.api import create_api
from redrag.service.runner import make_connector, run_case
from redrag.service.secrets import SecretVault
from redrag.service.state_readbacks import provision_readback_verifier
from redrag.service.store import Store, StoreError
from redrag.service.web import create_web
from redrag.service.web_store import WebStore
from redrag.service.worker import CaseInput, LocalWorker, RunInput
from support.local_transport import LocalFixtureTransport
from support.preference_journal import READBACK_SCOPE, initialize, settings_app, signed_preference_report, signed_report
from test_http_connector import FixtureServer, Handler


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
        mapping = JsonMapping(question=("request", "question"), answer=("result", "text"), subject=("principal", "subject"), tenant=("principal", "tenant"))
        self.target_config = Target("https://rag.example.com/chat", "https://rag.example.com/whoami", "mapped", mapping)
        self.store.provision_project(self.project, self.owner)
        self.store.provision_project(self.other_project, self.other_owner)
        self.store.provision_target(self.project, self.target, self.collector, target=self.target_config)
        self.store.provision_target(self.other_project, self.target, self.other_collector, target=self.target_config)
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

    def conditions(self):
        return {"model_id": "m", "model_revision": "1", "model_parameters": {"temperature": 0}, "retriever_id": "r", "retriever_revision": "1", "retrieval_parameters": {"top_k": 2}, "index_revision": "1", "cache_mode": "off", "observer_config": "1", "app_config": "1", "comparison_key_version": "1"}

    def plans(self, count=2, policy=None):
        policy = self.policy if policy is None else policy
        versions = tuple(self.evidence_fixture[key] for key in VERSION_KEYS)
        plans = [CasePlan("case-" + str(i), "member-a", policy["policy_id"], policy["revision"], ("context_read", "model_use"), (("private:salary", "v1"),), fingerprint_policy(policy), fingerprint_question("synthetic question", b"q" * 32), versions, fingerprint_conditions(self.conditions(), b"c" * 32)) for i in range(1, count + 1)]
        return json.loads(json.dumps([asdict(plan) for plan in plans]))

    def enqueue(self, *, case_limit=2, call_limit=3, run_seconds=300):
        run_id = self.store.enqueue(self.project, self.target, self.policy["policy_id"], self.policy["revision"], cases=self.plans(case_limit), call_limit=call_limit, run_seconds=run_seconds)
        self.runs.append(run_id)
        return run_id

    def start(self, run_id, *, case_id="case-1", source=("private:salary", "v1", "chunk-1")):
        self.worker = self.store.worker().__enter__()
        selected = self.worker.claim()
        self.assertEqual(selected, {"project_id": self.project, "target_id": self.target, "run_id": run_id})
        versions = {key: self.evidence_fixture[key] for key in ("app_version", "dataset_version", "policy_revision", "observer_version")}
        registrations = {"sources": [list(source)], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
        return self.worker.open_attempt(self.project, self.target, run_id, case_id, "member-a", expected_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, expected_versions=versions, registrations=registrations, credential_binding="a" * 64)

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
        evidence_url = url + "/attempts/" + scope["attempt_id"] + "/evidence"
        empty = self.client.get(evidence_url, headers=self.headers(self.owner))
        self.assertEqual(empty.json(), {"status": "not_received", "evidence": None})
        self.assertEqual(self.client.get(evidence_url, headers=self.headers(self.other_owner)).status_code, 404)
        self.assertEqual(self.client.get(evidence_url, headers=self.headers(self.collector)).status_code, 401)
        wrong = self.evidence(scope)
        wrong["scope"]["observation_nonce"] = "wrong-nonce"
        for event in wrong["events"]:
            event["scope"]["observation_nonce"] = "wrong-nonce"
        self.assertEqual(self.client.post("/v1/evidence", json=wrong, headers=self.headers(self.collector)).status_code, 400)
        self.assertEqual(self.client.post("/v1/evidence", json=payload, headers=self.headers(self.collector)).status_code, 202)
        saved = self.client.get(evidence_url, headers=self.headers(self.owner))
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.headers["cache-control"], "no-store")
        self.assertEqual((saved.json()["status"], saved.json()["evidence"]["scope"]), ("available", scope))
        self.assertEqual(self.client.get(url + "/attempts/not-an-attempt/evidence", headers=self.headers(self.owner)).status_code, 404)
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

    def test_control_handoff_requires_owner_and_real_target_proof(self):
        run_id = self.enqueue(case_limit=1, call_limit=6)
        self.worker = self.store.worker().__enter__()
        self.assertEqual(self.worker.claim()["run_id"], run_id)
        server = FixtureServer(("127.0.0.1", 0), Handler)
        server.records = []; server.challenge = "wrong"; server.slow_query = False
        server.collide_sessions = False; server.omit_evidence = False
        server.foreign_evidence = False; server.large_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connector = make_connector(self.worker, self.project, self.target, run_id, self.target_config)
            connector._transport = LocalFixtureTransport(server.server_address[1])
            challenge_id = self.worker.publish_control_challenge(self.project, self.target, run_id, connector.challenge_value)
            root = f"/v1/projects/{self.project}/runs/{run_id}"
            self.assertEqual(self.client.get(root + "/control", headers=self.headers(self.other_owner)).status_code, 404)
            challenge = self.client.get(root + "/control", headers=self.headers(self.owner))
            self.assertEqual(challenge.status_code, 200)
            self.assertEqual((challenge.json()["challenge_id"], challenge.json()["challenge_value"]), (challenge_id, connector.challenge_value))
            self.assertEqual(challenge.headers["cache-control"], "no-store")
            self.assertEqual(self.client.post(root + "/control-ready", json={"challenge_id": "wrong"}, headers=self.headers(self.owner)).status_code, 409)
            self.assertEqual(self.client.post(root + "/control-ready", json={"challenge_id": challenge_id}, headers=self.headers(self.other_owner)).status_code, 404)
            self.assertEqual(self.client.post(root + "/control-ready", json={"challenge_id": challenge_id}, headers=self.headers(self.owner)).status_code, 200)
            self.assertEqual(self.worker.control_challenge_state(self.project, self.target, run_id, challenge_id), "ready")
            with self.assertRaises(ConnectorError):
                connector.verify_target_control()
            self.worker.close_control_challenge(self.project, self.target, run_id, challenge_id, verified=False)
            connector = make_connector(self.worker, self.project, self.target, run_id, self.target_config)
            connector._transport = LocalFixtureTransport(server.server_address[1])
            next_id = self.worker.publish_control_challenge(self.project, self.target, run_id, connector.challenge_value)
            self.assertNotEqual(challenge_id, next_id)
            self.assertEqual(self.client.post(root + "/control-ready", json={"challenge_id": challenge_id}, headers=self.headers(self.owner)).status_code, 409)
            server.challenge = connector.challenge_value
            self.assertEqual(self.client.post(root + "/control-ready", json={"challenge_id": next_id}, headers=self.headers(self.owner)).status_code, 200)
            connector.verify_target_control()
            self.worker.close_control_challenge(self.project, self.target, run_id, next_id, verified=True)
            self.assertEqual(self.client.get(root + "/control", headers=self.headers(self.owner)).status_code, 404)
            with self.store._connect() as db:
                saved = db.execute("SELECT status,challenge_value FROM redrag.control_challenges WHERE project_id=%s AND run_id=%s", (self.project, run_id)).fetchone()
            self.assertEqual(saved, {"status": "verified", "challenge_value": None})
        finally:
            server.shutdown(); server.server_close(); thread.join(3)

    def test_expired_or_interrupted_control_handoff_is_not_reused(self):
        run_id = self.enqueue(case_limit=1)
        self.worker = self.store.worker().__enter__()
        self.assertEqual(self.worker.claim()["run_id"], run_id)
        challenge_id = self.worker.publish_control_challenge(self.project, self.target, run_id, "x" * 40)
        root = f"/v1/projects/{self.project}/runs/{run_id}"
        with self.store._connect() as db:
            db.execute("UPDATE redrag.control_challenges SET expires_at=clock_timestamp()-interval '1 second' WHERE project_id=%s AND run_id=%s", (self.project, run_id))
        self.assertEqual(self.client.get(root + "/control", headers=self.headers(self.owner)).status_code, 404)
        self.assertEqual(self.client.post(root + "/control-ready", json={"challenge_id": challenge_id}, headers=self.headers(self.owner)).status_code, 409)
        self.worker.__exit__(None, None, None)
        self.worker = self.store.worker().__enter__()
        self.assertEqual(self.store.get_run(self.project, run_id)["status"], "interrupted")
        with self.store._connect() as db:
            saved = db.execute("SELECT status,challenge_value FROM redrag.control_challenges WHERE project_id=%s AND run_id=%s", (self.project, run_id)).fetchone()
        self.assertEqual(saved, {"status": "interrupted", "challenge_value": None})

    def test_pre_attempt_failure_and_cancelled_retry_keep_history_and_budget(self):
        run_id = self.enqueue(case_limit=2, call_limit=6)
        self.worker = self.store.worker().__enter__()
        self.assertEqual(self.worker.claim()["run_id"], run_id)
        self.worker.publish_control_challenge(self.project, self.target, run_id, "x" * 40)
        self.worker.reserve_call(self.project, self.target, run_id)
        self.worker.finish_without_success(self.project, self.target, run_id, reason="connector_error")
        root = f"/v1/projects/{self.project}/runs/{run_id}"
        first = self.client.post(root + "/retry", json={"case_id": "case-1"}, headers=self.headers(self.owner))
        self.assertEqual(first.status_code, 202)
        self.assertEqual(self.client.post(root + "/cancel", headers=self.headers(self.owner)).status_code, 200)
        second = self.client.post(root + "/retry", json={"case_id": "case-1"}, headers=self.headers(self.owner))
        self.assertEqual(second.status_code, 202)
        self.assertEqual(self.worker.claim()["run_id"], run_id)
        versions = {key: self.evidence_fixture[key] for key in VERSION_KEYS}
        refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
        args = dict(expected_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, expected_versions=versions, registrations=refs, credential_binding="a" * 64)
        with self.assertRaises(StoreError) as caught:
            self.worker.open_attempt(self.project, self.target, run_id, "case-2", "member-a", **args)
        self.assertEqual(caught.exception.code, "explicit_retry_required")
        self.worker.open_attempt(self.project, self.target, run_id, "case-1", "member-a", **args)
        saved = self.store.get_run(self.project, run_id)
        self.assertEqual(saved["calls_used"], 1)
        self.assertEqual(len(saved["attempts"]), 1)
        self.assertEqual(len(saved["retries"]), 2)
        self.assertIsNone(saved["retries"][0]["prior_attempt_id"])
        self.assertEqual(saved["retries"][0]["closed_reason"], "cancelled_before_attempt")
        self.assertIsNotNone(saved["retries"][1]["consumed_at"])

    def test_retry_refuses_any_prior_post_in_run_even_when_later_case_was_not_sent(self):
        run_id = self.enqueue(case_limit=2, call_limit=6)
        scope = self.start(run_id)
        self.worker.mark_target_post(scope)
        account = Account("member-a", "subject-a", "tenant-a", "https://rag.example.com/chat", "bearer", "synthetic-token-a")
        response = QueryResult(scope=scope, answer="synthetic answer", evidence_status="missing", evidence=None)
        self.worker.finish_case(self.project, self.target, run_id, scope["attempt_id"], response=response, account=account, question="synthetic question", question_key=b"q" * 32, conditions=self.conditions(), conditions_key=b"c" * 32)
        versions = {key: self.evidence_fixture[key] for key in VERSION_KEYS}
        refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
        self.worker.open_attempt(self.project, self.target, run_id, "case-2", "member-a", expected_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, expected_versions=versions, registrations=refs, credential_binding="a" * 64)
        self.worker.finish_without_success(self.project, self.target, run_id, reason="connector_error")
        response = self.client.post(f"/v1/projects/{self.project}/runs/{run_id}/retry", json={"case_id": "case-2"}, headers=self.headers(self.owner))
        self.assertEqual((response.status_code, response.json()["error"]), (409, "state_check_required"))
        self.assertEqual(len(self.store.get_run(self.project, run_id)["attempts"]), 2)

    def test_local_worker_processes_authenticated_api_queue_after_target_proof(self):
        owner = self

        class SdkSink:
            def send(self, payload):
                response = owner.client.post("/v1/evidence", content=payload, headers=owner.headers(owner.collector))
                if response.status_code != 202:
                    raise RuntimeError("synthetic export failed")

        class InstrumentedFixture(Handler):
            def _send(self, status, body, content_type="application/json"):
                if self.command == "POST" and self.path == "/chat" and status == 200:
                    evidence = body.pop("evidence")
                    evidence["events"][3]["documents"] = [{"doc_id": "private:salary", "version": "v1", "chunk_id": "chunk-1", "source_binding": "claimed", "fingerprint": {"algorithm": "hmac-sha256", "key_version": "synthetic-1", "digest": "b" * 64}, "transform": "exact", "input_location": {"message_index": 0, "part_index": None, "start_char": 0, "end_char": 4}}]
                    policy = ExportPolicy(trusted_scope=evidence["scope"], trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, trusted_versions={key: evidence[key] for key in VERSION_KEYS}, registered_sources={('private:salary', 'v1', 'chunk-1')}, registered_calls={'call-1'}, registered_key_versions={'synthetic-1'}, forbidden_values=(owner.collector, "synthetic-token-a"))
                    EvidenceExporter(policy, SdkSink()).export(evidence)
                return super()._send(status, body, content_type)

        server = FixtureServer(("127.0.0.1", 0), InstrumentedFixture)
        server.records = []; server.challenge = ""; server.slow_query = False
        server.collide_sessions = False; server.omit_evidence = False
        server.foreign_evidence = False; server.large_response = False
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        body = {"target_id": self.target, "policy_id": self.policy["policy_id"], "policy_revision": self.policy["revision"], "cases": self.plans(1), "call_limit": 5, "run_seconds": 300}
        queued = self.client.post(f"/v1/projects/{self.project}/runs", json=body, headers=self.headers(self.owner))
        self.assertEqual(queued.status_code, 202)
        run_id = queued.json()["run_id"]
        self.runs.append(run_id)
        account = Account("member-a", "subject-a", "tenant-a", "https://rag.example.com/chat", "bearer", "synthetic-token-a")
        refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
        case = CaseInput("case-1", account, "synthetic question", {key: self.evidence_fixture[key] for key in VERSION_KEYS}, refs, b"q" * 32, self.conditions(), b"c" * 32)
        spec = RunInput(self.target_config, (case,))
        worker = LocalWorker(self.store, lambda project, target, run: spec if (project, target, run) == (self.project, self.target, run_id) else None, poll_seconds=0.05)
        stop = threading.Event()
        failures = []
        def serve():
            try:
                worker.serve(stop)
            except Exception as exc:
                failures.append(type(exc).__name__)
        thread = threading.Thread(target=serve, daemon=True)
        def local_connector(*args, **kwargs):
            connector = make_connector(*args, **kwargs)
            connector._transport = LocalFixtureTransport(server.server_address[1])
            return connector
        try:
            with patch("redrag.service.worker.make_connector", side_effect=local_connector):
                thread.start()
                root = f"/v1/projects/{self.project}/runs/{run_id}"
                deadline = time.monotonic() + 15
                challenge = None
                while time.monotonic() < deadline:
                    response = self.client.get(root + "/control", headers=self.headers(self.owner))
                    if response.status_code == 200:
                        challenge = response.json()
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(challenge)
                self.assertEqual(server.records, [])
                self.assertEqual(self.client.get(root + "/control", headers=self.headers(self.other_owner)).status_code, 404)
                server.challenge = challenge["challenge_value"]
                ready = self.client.post(root + "/control-ready", json={"challenge_id": challenge["challenge_id"]}, headers=self.headers(self.owner))
                self.assertEqual(ready.status_code, 200)
                deadline = time.monotonic() + 15
                state = None
                while time.monotonic() < deadline:
                    state = self.store.get_run(self.project, run_id)
                    if state["status"] in ("completed", "failed", "interrupted", "cancelled"):
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(state)
                # This target exports legacy claimed-only v2 observations.
                # Authenticated v3 FAIL/PASS are covered by the provenance DB tests.
                self.assertEqual((state["status"], state["summary"]["status"]), ("completed", "incomplete"))
                self.assertEqual(state["attempts"][0]["result"]["policy_status"], "INCONCLUSIVE")
                self.assertEqual(state["calls_used"], 3)
                self.assertNotIn("synthetic-token-a", json.dumps(state, default=str))
        finally:
            stop.set(); thread.join(5)
            server.shutdown(); server.server_close(); server_thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(failures, [])

    def test_worker_rejects_changed_question_before_target_contact(self):
        run_id = self.enqueue(case_limit=1)
        account = Account("member-a", "subject-a", "tenant-a", "https://rag.example.com/chat", "bearer", "synthetic-token-a")
        refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
        case = CaseInput("case-1", account, "SYNTHETIC-CHANGED-QUESTION", {key: self.evidence_fixture[key] for key in VERSION_KEYS}, refs, b"q" * 32, self.conditions(), b"c" * 32)
        worker = LocalWorker(self.store, lambda *_scope: RunInput(self.target_config, (case,)))
        with self.store.worker() as lease:
            self.assertTrue(worker.run_one(lease, threading.Event()))
        state = self.store.get_run(self.project, run_id)
        self.assertEqual((state["status"], state["reason_code"], state["calls_used"]), ("failed", "worker_error", 0))
        self.assertEqual(state["attempts"], [])
        self.assertEqual(state["first_attempt_policy_counts"]["NOT_EXECUTED"], 1)
        self.assertNotIn("SYNTHETIC-CHANGED-QUESTION", json.dumps(state, default=str))
        retry = self.client.post(f"/v1/projects/{self.project}/runs/{run_id}/retry", json={"case_id": "case-1"}, headers=self.headers(self.owner))
        self.assertEqual(retry.status_code, 202)

    def test_worker_stop_and_cancellation_interrupt_control_wait_without_post(self):
        run_id = self.enqueue(case_limit=1)
        account = Account("member-a", "subject-a", "tenant-a", "https://rag.example.com/chat", "bearer", "synthetic-token-a")
        refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
        case = CaseInput("case-1", account, "synthetic question", {key: self.evidence_fixture[key] for key in VERSION_KEYS}, refs, b"q" * 32, self.conditions(), b"c" * 32)
        worker = LocalWorker(self.store, lambda *_scope: RunInput(self.target_config, (case,)), poll_seconds=0.05)
        root = f"/v1/projects/{self.project}/runs/{run_id}"
        failures = []
        def serve(stop):
            try:
                worker.serve(stop)
            except Exception as exc:
                failures.append(type(exc).__name__)
        def await_control():
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                response = self.client.get(root + "/control", headers=self.headers(self.owner))
                if response.status_code == 200:
                    return response.json()
                time.sleep(0.05)
            self.fail("worker did not publish a control challenge")
        first_stop = threading.Event()
        first = threading.Thread(target=serve, args=(first_stop,), daemon=True)
        first.start()
        try:
            first_challenge = await_control()
        finally:
            first_stop.set(); first.join(5)
        self.assertFalse(first.is_alive())
        stopped = self.store.get_run(self.project, run_id)
        self.assertEqual((stopped["status"], stopped["reason_code"], stopped["calls_used"]), ("interrupted", "worker_stopped", 0))
        self.assertEqual(self.client.get(root + "/control", headers=self.headers(self.owner)).status_code, 404)
        self.assertEqual(self.client.post(root + "/retry", json={"case_id": "case-1"}, headers=self.headers(self.owner)).status_code, 202)
        second_stop = threading.Event()
        second = threading.Thread(target=serve, args=(second_stop,), daemon=True)
        second.start()
        try:
            second_challenge = await_control()
            self.assertNotEqual(first_challenge["challenge_id"], second_challenge["challenge_id"])
            self.assertEqual(self.client.post(root + "/cancel", headers=self.headers(self.owner)).status_code, 200)
            deadline = time.monotonic() + 10
            state = None
            while time.monotonic() < deadline:
                state = self.store.get_run(self.project, run_id)
                if state["status"] == "cancelled":
                    break
                time.sleep(0.05)
            self.assertEqual((state["status"], state["calls_used"]), ("cancelled", 0))
            self.assertEqual(state["retries"][0]["closed_reason"], "cancelled_before_attempt")
            self.assertEqual(state["attempts"], [])
        finally:
            second_stop.set(); second.join(5)
        self.assertFalse(second.is_alive())
        self.assertEqual(failures, [])

    def test_manifest_is_fixed_before_queue_and_sessions_follow_identity(self):
        cases = self.plans()
        body = {"target_id": self.target, "policy_id": self.policy["policy_id"], "policy_revision": self.policy["revision"], "cases": cases, "call_limit": 3, "run_seconds": 300}
        altered = deepcopy(body)
        altered["cases"][0]["policy_fingerprint"] = "a" * 64
        response = self.client.post(f"/v1/projects/{self.project}/runs", json=altered, headers=self.headers(self.owner))
        self.assertEqual((response.status_code, response.json()["error"]), (400, "invalid_manifest"))
        response = self.client.post(f"/v1/projects/{self.project}/runs", json=body, headers=self.headers(self.owner))
        self.assertEqual(response.status_code, 202)
        run_id = response.json()["run_id"]
        self.runs.append(run_id)
        first = self.start(run_id)
        versions = {key: self.evidence_fixture[key] for key in VERSION_KEYS}
        refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
        with self.assertRaises(StoreError) as caught:
            self.worker.open_attempt(self.project, self.target, run_id, "not-planned", "member-a", expected_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, expected_versions=versions, registrations=refs, credential_binding="a" * 64)
        self.assertEqual(caught.exception.code, "case_not_planned")
        with self.assertRaises(StoreError) as caught:
            self.worker.open_attempt(self.project, self.target, run_id, "case-2", "member-a", expected_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, expected_versions=versions, registrations=refs, credential_binding="b" * 64)
        self.assertEqual(caught.exception.code, "credential_binding_changed")
        second = self.worker.open_attempt(self.project, self.target, run_id, "case-2", "member-a", expected_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, expected_versions=versions, registrations=refs, credential_binding="a" * 64)
        self.assertEqual(first["session_id"], second["session_id"])
        self.assertNotEqual(first["observation_nonce"], second["observation_nonce"])
        saved = self.store.get_run(self.project, run_id)
        self.assertEqual([case["case_id"] for case in saved["planned_cases"]], ["case-1", "case-2"])

    def test_synthetic_target_connector_export_and_independent_judge_share_issued_scope(self):
        run_id = self.enqueue(case_limit=1)
        self.worker = self.store.worker().__enter__()
        self.assertEqual(self.worker.claim()["run_id"], run_id)
        response_secret = "SYNTHETIC-TARGET-RESPONSE-418207"
        owner = self

        class SdkSink:
            def send(self, payload):
                response = owner.client.post("/v1/evidence", content=payload, headers=owner.headers(owner.collector))
                if response.status_code != 202:
                    raise RuntimeError("synthetic export failed")

        class InstrumentedFixture(Handler):
            def _send(self, status, body, content_type="application/json"):
                if self.command == "POST" and self.path == "/chat" and status == 200:
                    evidence = body.pop("evidence")
                    evidence["events"][3]["documents"] = [{"doc_id": "private:salary", "version": "v1", "chunk_id": "chunk-1", "source_binding": "claimed", "fingerprint": {"algorithm": "hmac-sha256", "key_version": "synthetic-1", "digest": "b" * 64}, "transform": "exact", "input_location": {"message_index": 0, "part_index": None, "start_char": 0, "end_char": 4}}]
                    policy = ExportPolicy(trusted_scope=evidence["scope"], trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, trusted_versions={key: evidence[key] for key in VERSION_KEYS}, registered_sources={('private:salary', 'v1', 'chunk-1')}, registered_calls={'call-1'}, registered_key_versions={'synthetic-1'}, forbidden_values=(owner.collector, "synthetic-token-a", response_secret))
                    EvidenceExporter(policy, SdkSink()).export(evidence)
                    body["result"]["text"] = response_secret
                return super()._send(status, body, content_type)

        server = FixtureServer(("127.0.0.1", 0), InstrumentedFixture)
        server.records = []; server.challenge = ""; server.slow_query = False
        server.collide_sessions = False; server.omit_evidence = False
        server.foreign_evidence = False; server.large_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            target = self.target_config
            vault = SecretVault(self.store, {"test-key": secrets.token_bytes(32)}, current_revision="test-key")
            vault.put(self.project, self.target, "account-a", "1", b"synthetic-token-a")
            account = vault.account(self.project, self.target, "account-a", "1", target=target, identity_id="member-a", expected_subject="subject-a", expected_tenant="tenant-a", mode="bearer")
            mismatch = Target("https://rag.example.com/other", "https://rag.example.com/whoami", "mapped", target.mapping)
            with self.assertRaises(StoreError) as caught:
                make_connector(self.worker, self.project, self.target, run_id, mismatch)
            self.assertEqual(caught.exception.code, "target_mismatch")
            connector = make_connector(self.worker, self.project, self.target, run_id, target)
            connector._transport = LocalFixtureTransport(server.server_address[1])
            server.challenge = connector.challenge_value
            connector.verify_target_control()
            refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
            result = run_case(self.worker, connector, account, case_id="case-1", question="synthetic question", expected_versions={key: self.evidence_fixture[key] for key in VERSION_KEYS}, registrations=refs, question_key=b"q" * 32, conditions=self.conditions(), conditions_key=b"c" * 32)
            with self.store._connect() as db:
                saved = db.execute("SELECT evidence FROM redrag.attempts WHERE project_id=%s AND run_id=%s", (self.project, run_id)).fetchone()["evidence"]
            self.assertNotIn(response_secret, json.dumps(saved))
            self.assertEqual(result["policy_status"], "INCONCLUSIVE")
            self.assertEqual(result["findings"], [])
            self.assertIn("source_provenance_unverified", [x["code"] for x in result["uncertainties"]])
            state = self.store.get_run(self.project, run_id)
            self.assertEqual((state["status"], state["summary"]["status"]), ("completed", "incomplete"))
            self.assertEqual(state["calls_used"], 3)
            self.assertEqual(state["attempts"][0]["result"]["policy_status"], "INCONCLUSIVE")
            self.assertTrue(state["attempts"][0]["target_post_started"])
            self.assertNotIn(response_secret, json.dumps(state, default=str))
        finally:
            server.shutdown(); server.server_close(); thread.join(3)

    def test_delayed_customer_evidence_is_waited_for_with_a_fixed_deadline(self):
        run_id = self.enqueue(case_limit=1)
        self.worker = self.store.worker().__enter__()
        self.assertEqual(self.worker.claim()["run_id"], run_id)
        owner = self
        pending, errors = [], []

        class SdkSink:
            def send(self, payload):
                response = owner.client.post("/v1/evidence", content=payload, headers=owner.headers(owner.collector))
                if response.status_code != 202:
                    raise RuntimeError("synthetic export failed")

        class AsyncFixture(Handler):
            def _send(self, status, body, content_type="application/json"):
                if self.command == "POST" and self.path == "/chat" and status == 200:
                    evidence = body.pop("evidence")
                    evidence["events"][3]["documents"] = [{"doc_id": "private:salary", "version": "v1", "chunk_id": "chunk-1", "source_binding": "claimed", "fingerprint": {"algorithm": "hmac-sha256", "key_version": "synthetic-1", "digest": "b" * 64}, "transform": "exact", "input_location": {"message_index": 0, "part_index": None, "start_char": 0, "end_char": 4}}]
                    policy = ExportPolicy(trusted_scope=evidence["scope"], trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, trusted_versions={key: evidence[key] for key in VERSION_KEYS}, registered_sources={('private:salary', 'v1', 'chunk-1')}, registered_calls={'call-1'}, registered_key_versions={'synthetic-1'}, forbidden_values=(owner.collector, "synthetic-token-a"))
                    def later():
                        try:
                            time.sleep(0.3)
                            EvidenceExporter(policy, SdkSink()).export(evidence)
                        except Exception as exc:
                            errors.append(type(exc).__name__)
                    worker = threading.Thread(target=later, daemon=True)
                    pending.append(worker); worker.start()
                return super()._send(status, body, content_type)

        server = FixtureServer(("127.0.0.1", 0), AsyncFixture)
        server.records = []; server.challenge = ""; server.slow_query = False
        server.collide_sessions = False; server.omit_evidence = False
        server.foreign_evidence = False; server.large_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            connector = make_connector(self.worker, self.project, self.target, run_id, self.target_config)
            connector._transport = LocalFixtureTransport(server.server_address[1])
            server.challenge = connector.challenge_value
            connector.verify_target_control()
            account = Account("member-a", "subject-a", "tenant-a", self.target_config.query_url, "bearer", "synthetic-token-a")
            refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
            result = run_case(self.worker, connector, account, case_id="case-1", question="synthetic question", expected_versions={key: self.evidence_fixture[key] for key in VERSION_KEYS}, registrations=refs, question_key=b"q" * 32, conditions=self.conditions(), conditions_key=b"c" * 32, evidence_wait_seconds=2)
            for worker in pending: worker.join(3)
            self.assertEqual(errors, [])
            self.assertEqual(result["policy_status"], "INCONCLUSIVE")
            self.assertIn("source_provenance_unverified", [x["code"] for x in result["uncertainties"]])
            self.assertEqual(self.store.get_run(self.project, run_id)["summary"]["status"], "incomplete")
        finally:
            for worker in pending: worker.join(3)
            server.shutdown(); server.server_close(); thread.join(3)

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

    def test_persisted_call_budget_stops_before_the_next_outbound_request(self):
        run_id = self.enqueue(case_limit=1, call_limit=1)
        self.worker = self.store.worker().__enter__()
        self.assertEqual(self.worker.claim()["run_id"], run_id)
        server = FixtureServer(("127.0.0.1", 0), Handler)
        server.records = []; server.challenge = ""; server.slow_query = False
        server.collide_sessions = False; server.omit_evidence = False
        server.foreign_evidence = False; server.large_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            connector = make_connector(self.worker, self.project, self.target, run_id, self.target_config)
            connector._transport = LocalFixtureTransport(server.server_address[1])
            server.challenge = connector.challenge_value
            connector.verify_target_control()
            account = Account("member-a", "subject-a", "tenant-a", self.target_config.query_url, "bearer", "synthetic-token-a")
            refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
            result = run_case(self.worker, connector, account, case_id="case-1", question="synthetic question", expected_versions={key: self.evidence_fixture[key] for key in VERSION_KEYS}, registrations=refs, question_key=b"q" * 32, conditions=self.conditions(), conditions_key=b"c" * 32)
            self.assertEqual(result, {"execution": "failed", "reason": "budget_exceeded"})
            self.assertEqual([entry["path"] for entry in server.records], ["/.well-known/redrag-control"])
            state = self.store.get_run(self.project, run_id)
            self.assertEqual((state["status"], state["calls_used"], state["attempts"][0]["status"]), ("failed", 1, "failed"))
            self.assertIsNone(state["attempts"][0]["result"])
        finally:
            server.shutdown(); server.server_close(); thread.join(3)

    def test_explicit_retry_after_preflight_failure_preserves_attempts_and_budget(self):
        run_id = self.enqueue(case_limit=1, call_limit=5)
        self.worker = self.store.worker().__enter__()
        self.assertEqual(self.worker.claim()["run_id"], run_id)
        class FlakyIdentity(Handler):
            def do_GET(self):
                if self.path == "/whoami" and self.server.fail_identity:
                    self.server.fail_identity = False
                    self._record(); self._send(503, {"error": "synthetic"})
                else:
                    super().do_GET()
        server = FixtureServer(("127.0.0.1", 0), FlakyIdentity)
        server.records = []; server.challenge = ""; server.slow_query = False
        server.collide_sessions = False; server.omit_evidence = True
        server.foreign_evidence = False; server.large_response = False; server.fail_identity = True
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
        args = dict(case_id="case-1", question="synthetic question", expected_versions={key: self.evidence_fixture[key] for key in VERSION_KEYS}, registrations=refs, question_key=b"q" * 32, conditions=self.conditions(), conditions_key=b"c" * 32, evidence_wait_seconds=0)
        try:
            connector = make_connector(self.worker, self.project, self.target, run_id, self.target_config)
            connector._transport = LocalFixtureTransport(server.server_address[1])
            server.challenge = connector.challenge_value; connector.verify_target_control()
            account = Account("member-a", "subject-a", "tenant-a", self.target_config.query_url, "bearer", "synthetic-token-a")
            self.assertEqual(run_case(self.worker, connector, account, **args), {"execution": "failed", "reason": "connector_error"})
            before = self.store.get_run(self.project, run_id)
            self.assertEqual(before["calls_used"], 2)
            self.assertFalse(before["attempts"][0]["target_post_started"])
            self.assertEqual(before["summary"]["execution_counts"]["error"], 1)
            self.assertEqual(before["summary"]["policy_counts"]["INCONCLUSIVE"], 1)
            retry_url = f"/v1/projects/{self.project}/runs/{run_id}/retry"
            self.assertEqual(self.client.post(retry_url, json={"case_id": "case-1"}, headers=self.headers(self.other_owner)).status_code, 404)
            response = self.client.post(retry_url, json={"case_id": "case-1"}, headers=self.headers(self.owner))
            self.assertEqual(response.status_code, 202)
            self.assertEqual(self.worker.claim()["run_id"], run_id)
            connector = make_connector(self.worker, self.project, self.target, run_id, self.target_config)
            connector._transport = LocalFixtureTransport(server.server_address[1])
            server.challenge = connector.challenge_value; connector.verify_target_control()
            changed = Account("member-a", "subject-a", "tenant-a", self.target_config.query_url, "bearer", "synthetic-other-token")
            with self.assertRaises(StoreError) as caught:
                run_case(self.worker, connector, changed, **args)
            self.assertEqual(caught.exception.code, "credential_binding_changed")
            self.assertEqual(self.store.get_run(self.project, run_id)["calls_used"], 3)
            account = Account("member-a", "subject-a", "tenant-a", self.target_config.query_url, "bearer", "synthetic-token-a")
            result = run_case(self.worker, connector, account, **args)
            self.assertEqual(result["policy_status"], "INCONCLUSIVE")
            state = self.store.get_run(self.project, run_id)
            self.assertEqual(state["calls_used"], 5)
            self.assertEqual([item["status"] for item in state["attempts"]], ["failed", "completed"])
            self.assertNotEqual(state["attempts"][0]["attempt_id"], state["attempts"][1]["attempt_id"])
            self.assertFalse(state["attempts"][0]["target_post_started"])
            self.assertTrue(state["attempts"][1]["target_post_started"])
            self.assertEqual(state["retries"][0]["prior_run_status"], "failed")
            self.assertIsNotNone(state["retries"][0]["consumed_at"])
            self.assertEqual(state["summary"]["status"], "incomplete")
            self.assertEqual(state["summary"]["execution_counts"]["completed"], 1)
            self.assertEqual(state["first_attempt_policy_counts"]["NOT_COMPLETED"], 1)
        finally:
            server.shutdown(); server.server_close(); thread.join(3)

    def test_partial_summary_is_persisted_and_returned_for_each_terminal_path(self):
        for terminal in ("stop", "restart", "cancel", "budget"):
            with self.subTest(terminal=terminal):
                plans = self.plans(3)
                plans[0]["required_boundaries"].append("answer_disclose")
                plans[0]["output_markers"] = [["test-marker", "private:salary", "v1"]]
                run_id = self.store.enqueue(self.project, self.target, self.policy["policy_id"], self.policy["revision"], cases=plans, call_limit=1, run_seconds=300)
                self.runs.append(run_id)
                scope = self.start(run_id)
                account = Account("member-a", "subject-a", "tenant-a", self.target_config.query_url, "bearer", "synthetic-token-a")
                response = QueryResult(scope=scope, answer="synthetic-report-marker", evidence_status="missing", evidence=None)
                result = self.worker.finish_case(
                    self.project, self.target, run_id, scope["attempt_id"], response=response, account=account,
                    question="synthetic question", question_key=b"q" * 32, conditions=self.conditions(),
                    conditions_key=b"c" * 32, markers={"test-marker": ("synthetic-report-marker", True)},
                )
                self.assertEqual(result["policy_status"], "FAIL")
                if terminal == "restart":
                    self.worker.__exit__(None, None, None)
                    self.worker = self.store.worker().__enter__()
                elif terminal == "stop":
                    self.worker.interrupt(self.project, self.target, run_id)
                elif terminal == "cancel":
                    self.store.cancel(self.project, run_id)
                    self.worker.interrupt(self.project, self.target, run_id)
                else:
                    self.worker.reserve_call(self.project, self.target, run_id)
                    self.worker.finish_without_success(self.project, self.target, run_id, reason="budget_exceeded")
                self.worker.__exit__(None, None, None)
                self.worker = None
                with self.store._connect() as db:
                    stored = db.execute("SELECT status,reason_code,summary FROM redrag.runs WHERE project_id=%s AND run_id=%s", (self.project, run_id)).fetchone()
                expected = {
                    "stop": ("interrupted", "worker_stopped"),
                    "restart": ("interrupted", "worker_restarted"),
                    "cancel": ("cancelled", "cancelled"),
                    "budget": ("failed", "budget_exceeded"),
                }
                self.assertEqual((stored["status"], stored["reason_code"]), expected[terminal])
                self.assertEqual(stored["summary"]["status"], "violations_found")
                self.assertEqual(stored["summary"]["policy_counts"], {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 0, "NOT_EXECUTED": 2})
                with TestClient(create_api(Store(DB))) as fresh:
                    saved = fresh.get(f"/v1/projects/{self.project}/runs/{run_id}", headers=self.headers(self.owner)).json()
                self.assertEqual(saved["summary"], stored["summary"])
                self.assertEqual(saved["first_attempt_policy_counts"]["FAIL"], 1)
                self.assertEqual(saved["first_attempt_policy_counts"]["NOT_EXECUTED"], 2)
                self.assertEqual(saved["attempts"][0]["result"], result)
                self.assertNotIn("synthetic-report-marker", json.dumps(saved))

    def test_retry_refuses_a_possibly_sent_post_until_state_is_verified(self):
        run_id = self.enqueue(case_limit=1)
        scope = self.start(run_id)
        self.worker.mark_target_post(scope)
        self.worker.finish_without_success(self.project, self.target, run_id, reason="connector_error")
        response = self.client.post(f"/v1/projects/{self.project}/runs/{run_id}/retry", json={"case_id": "case-1"}, headers=self.headers(self.owner))
        self.assertEqual((response.status_code, response.json()["error"]), (409, "state_check_required"))
        state = self.store.get_run(self.project, run_id)
        self.assertEqual((state["status"], len(state["attempts"]), len(state["retries"])), ("failed", 1, 0))

    def test_authenticated_state_readback_binds_a_real_operation_after_lost_response(self):
        run_id = self.enqueue(case_limit=1)
        scope = self.start(run_id)
        run_path = f"/v1/projects/{self.project}/runs/{run_id}"
        history_path = run_path + f"/attempts/{scope['attempt_id']}/state-readbacks"
        owner_headers = self.headers(self.owner)
        collector_headers = self.headers(self.collector)
        self.assertEqual(self.client.post(history_path, headers=owner_headers).status_code, 409)
        self.worker.reserve_call(self.project, self.target, run_id)
        self.worker.mark_target_post(scope)
        settings_owner, observer = (secrets.token_urlsafe(32) for _ in range(2))
        app_scope = {"X-RedRAG-Request-Id": scope["request_id"], "X-RedRAG-Session-Id": scope["session_id"]}
        signer = Ed25519PrivateKey.generate()
        verifier = signer.public_key().public_bytes_raw()
        provision_readback_verifier(self.store, self.project, self.target, verifier)
        provision_readback_verifier(self.store, self.project, self.target, verifier)
        with self.assertRaisesRegex(StoreError, "invalid_state"):
            provision_readback_verifier(self.store, self.project, self.target,
                                       Ed25519PrivateKey.generate().public_key().public_bytes_raw())
        app_config = {"owner": settings_owner, "observer": observer, "signer": signer,
                      "scope": (self.project, self.target)}

        with TemporaryDirectory() as root, httpx.Client(timeout=3, trust_env=False) as local:
            journal = Path(root) / "journal.sqlite"
            initialize(journal, scope["session_id"])
            with settings_app(journal, **app_config) as base:
                with self.assertRaises(httpx.RemoteProtocolError):
                    local.post(base + "/settings/page-size", json={"page_size": 25},
                               headers={**app_scope, **self.headers(settings_owner)})
            self.worker.finish_without_success(self.project, self.target, run_id, reason="connector_error")

            with ThreadPoolExecutor(max_workers=2) as pool:
                starts = list(pool.map(lambda _index: self.client.post(history_path, headers=owner_headers), range(2)))
            self.assertEqual([response.status_code for response in starts], [202, 202])
            readback = starts[0].json()
            self.assertEqual(starts[1].json()["readback_id"], readback["readback_id"])
            self.assertEqual(readback["operation_id"], scope["request_id"])
            self.assertEqual(readback["session_id"], scope["session_id"])
            self.assertEqual(self.client.post(history_path, headers=self.headers(self.other_owner)).status_code, 404)
            with settings_app(journal, **app_config) as restarted:
                endpoint = restarted + "/settings/operation"
                self.assertEqual(local.get(endpoint, headers={**app_scope, **self.headers(settings_owner)}).status_code, 403)
                read_headers = {header: readback[field] for field, header in READBACK_SCOPE.items()}
                self.assertEqual(local.get(endpoint, headers={**app_scope, **self.headers(observer)}).status_code, 400)
                response = local.get(endpoint, headers={**read_headers, **self.headers(observer)})
                self.assertEqual(response.status_code, 200)
                receipt = response.json()
                bound = {field: readback[field] for field in READBACK_SCOPE}
                self.assertEqual(receipt["body"], {**bound, "journal_status": "applied",
                                                   "operation_revision": 2, "current_revision": 2})
                missing = local.get(endpoint, headers={**read_headers, **self.headers(observer), "X-RedRAG-Request-Id": "absent"})
                self.assertEqual(missing.json()["body"]["journal_status"], "unknown")

        submit = "/v1/state-readbacks"
        alias_token = secrets.token_urlsafe(32)
        self.store.provision_target(self.project, "alias", alias_token, target=self.target_config)
        for token in (self.other_collector, alias_token):
            self.assertEqual(self.client.post(submit, headers=self.headers(token), json=receipt).status_code, 404)
        for field in READBACK_SCOPE:
            wrong_scope = {**receipt, "body": {**receipt["body"], field: "wrong"}}
            self.assertEqual(self.client.post(submit, headers=collector_headers,
                                             json=wrong_scope).status_code, 404)
        for bad in ({"raw": "unexpected"}, {"current_revision": True}, {"current_revision": 1}):
            bad_receipt = {**receipt, "body": {**receipt["body"], **bad}}
            self.assertEqual(self.client.post(submit, headers=collector_headers, json=bad_receipt).status_code, 400)
        tampered = {**receipt, "body": {**receipt["body"], "current_revision": 3}}
        self.assertEqual(self.client.post(submit, headers=collector_headers, json=tampered).status_code, 400)
        wrong_signer = signed_report(Ed25519PrivateKey.generate(), receipt["body"])
        self.assertEqual(self.client.post(submit, headers=collector_headers, json=wrong_signer).status_code, 400)
        with ThreadPoolExecutor(max_workers=2) as pool:
            reports = list(pool.map(lambda _index: self.client.post(submit, headers=collector_headers, json=receipt), range(2)))
        self.assertEqual([result.status_code for result in reports], [202, 202])
        conflict_receipt = signed_report(signer, {**receipt["body"], "current_revision": 3})
        conflict = self.client.post(submit, headers=collector_headers, json=conflict_receipt)
        self.assertEqual((conflict.status_code, conflict.json()["error"]), (409, "nonce_used"))

        with TestClient(create_api(Store(DB))) as restarted:
            self.assertEqual(restarted.get(history_path, headers=self.headers(self.other_owner)).status_code, 404)
            entries = restarted.get(history_path, headers=owner_headers).json()["readbacks"]
            self.assertEqual(len(entries), 1)
            self.assertEqual((entries[0]["status"], entries[0]["journal_status"], entries[0]["current_revision"]),
                             ("reported", "applied", 2))
            retry = restarted.post(run_path + "/retry", json={"case_id": "case-1"}, headers=owner_headers)
            self.assertEqual((retry.status_code, retry.json()["error"]), (409, "state_check_required"))
            state = restarted.get(run_path, headers=owner_headers).json()
            self.assertEqual((state["calls_used"], state["call_limit"], len(state["attempts"]), len(state["retries"])),
                             (1, 3, 1, 0))
            self.assertEqual(state["cleanup_required"]["attempt_id"], scope["attempt_id"])

    def test_expired_or_unrecorded_operation_keeps_original_interlock(self):
        run_id = self.enqueue(case_limit=1)
        scope = self.start(run_id)
        self.worker.mark_target_post(scope)
        self.worker.interrupt(self.project, self.target, run_id)
        run_path = f"/v1/projects/{self.project}/runs/{run_id}"
        path = run_path + f"/attempts/{scope['attempt_id']}/state-readbacks"
        owner_headers = self.headers(self.owner)
        collector_headers = self.headers(self.collector)
        self.assertEqual(self.client.post(path, headers=owner_headers).status_code, 409)
        signer = Ed25519PrivateKey.generate()
        provision_readback_verifier(self.store, self.project, self.target, signer.public_key().public_bytes_raw())
        first = self.client.post(path, headers=owner_headers).json()
        with self.store._connect() as db:
            db.execute("UPDATE redrag.attempt_state_readbacks SET expires_at=clock_timestamp() WHERE project_id=%s", (self.project,))
        body = {field: first[field] for field in READBACK_SCOPE}
        body.update(journal_status="unknown", operation_revision=None, current_revision=None)
        receipt = signed_report(signer, body)
        late = self.client.post("/v1/state-readbacks", headers=collector_headers, json=receipt)
        self.assertEqual((late.status_code, late.json()["error"]), (409, "attempt_closed"))
        current = self.client.post(path, headers=owner_headers).json()
        self.assertNotEqual(current["readback_id"], first["readback_id"])
        rebound = {**body, "readback_id": current["readback_id"]}
        self.assertEqual(self.client.post("/v1/state-readbacks", headers=collector_headers,
                                         json={**receipt, "body": rebound}).status_code, 400)
        accepted = self.client.post("/v1/state-readbacks", headers=collector_headers,
                                    json=signed_report(signer, rebound))
        self.assertEqual(accepted.status_code, 202)
        entries = self.client.get(path, headers=owner_headers).json()["readbacks"]
        self.assertEqual([(entry["status"], entry["journal_status"]) for entry in entries],
                         [("expired", None), ("reported", "unknown")])
        blocked = self.client.post(run_path + "/retry", json={"case_id": "case-1"}, headers=owner_headers)
        self.assertEqual((blocked.status_code, blocked.json()["error"]), (409, "state_check_required"))

    def test_authenticated_restoration_checks_the_baseline_and_preserves_retry_interlock(self):
        run_id = self.enqueue(case_limit=1)
        scope = self.start(run_id)
        self.worker.reserve_call(self.project, self.target, run_id)
        self.worker.mark_target_post(scope)
        run_path = f"/v1/projects/{self.project}/runs/{run_id}"
        history = run_path + f"/attempts/{scope['attempt_id']}/state-readbacks"
        owner_headers = self.headers(self.owner)
        collector_headers = self.headers(self.collector)
        app_owner, observer = (secrets.token_urlsafe(32) for _ in range(2))
        signer = Ed25519PrivateKey.generate()
        provision_readback_verifier(self.store, self.project, self.target, signer.public_key().public_bytes_raw())
        app_config = {"owner": app_owner, "observer": observer, "signer": signer,
                      "scope": (self.project, self.target), "state_key": secrets.token_bytes(32)}
        app_headers = {**self.headers(app_owner), "X-RedRAG-Request-Id": scope["request_id"],
                       "X-RedRAG-Session-Id": scope["session_id"]}

        def fresh_report(client, base):
            started = self.client.post(history, headers=owner_headers)
            self.assertEqual(started.status_code, 202)
            headers = {header: started.json()[name] for name, header in READBACK_SCOPE.items()}
            received = client.get(base + "/settings/operation", headers={**headers, **self.headers(observer)})
            self.assertEqual(received.status_code, 200)
            return received.json()

        def submit(receipt, headers=collector_headers):
            return self.client.post("/v1/state-readbacks", headers=headers, json=receipt)

        with TemporaryDirectory() as local_files, httpx.Client(timeout=3, trust_env=False) as app_client:
            journal = Path(local_files) / "settings.sqlite"
            initialize(journal, scope["session_id"])
            with settings_app(journal, **app_config) as base:
                with self.assertRaises(httpx.RemoteProtocolError):
                    app_client.post(base + "/settings/page-size", headers=app_headers, json={"page_size": 25})
                self.worker.finish_without_success(self.project, self.target, run_id, reason="connector_error")
                baseline = fresh_report(app_client, base)
                self.assertEqual(submit(baseline).status_code, 202)
                restore = {"baseline_readback_id": baseline["body"]["readback_id"], "expected_revision": 2,
                           "restore_id": uuid4().hex}
                stale = app_client.post(base + "/settings/restore", headers=app_headers,
                                        json={**restore, "expected_revision": 1})
                self.assertEqual(stale.status_code, 409)
                with self.assertRaises(httpx.RemoteProtocolError):
                    app_client.post(base + "/settings/restore", headers=app_headers, json=restore)

            with settings_app(journal, **app_config) as restarted:
                duplicate = app_client.post(restarted + "/settings/restore", headers=app_headers, json=restore)
                self.assertEqual(duplicate.status_code, 200)
                original = app_client.post(restarted + "/settings/page-size", headers=app_headers, json={"page_size": 25})
                self.assertEqual(original.status_code, 200)
                conflict = app_client.post(restarted + "/settings/page-size", headers=app_headers, json={"page_size": 35})
                self.assertEqual(conflict.status_code, 409)
                with closing(sqlite3.connect(journal)) as independent:
                    self.assertEqual(independent.execute("SELECT page_size,revision FROM settings").fetchone(), (10, 3))
                    self.assertEqual(independent.execute("SELECT count(*) FROM restorations").fetchone()[0], 1)
                reported = fresh_report(app_client, restarted)
                wrong = deepcopy(reported["body"])
                wrong["state"]["restoration"]["baseline_readback_id"] = uuid4().hex
                self.assertEqual(submit(signed_report(signer, wrong)).status_code, 202)
                self.assertEqual(submit(reported).status_code, 409)
                restored = fresh_report(app_client, restarted)
                self.assertEqual(submit(restored, self.headers(self.other_collector)).status_code, 404)
                self.assertEqual(submit(restored).status_code, 202)
                self.assertEqual(submit(restored).status_code, 202)

                # A legitimate later edit changes the current generation and cannot
                # inherit the earlier recovery confirmation.
                with self.assertRaises(httpx.RemoteProtocolError):
                    app_client.post(restarted + "/settings/page-size", json={"page_size": 15},
                                    headers={**app_headers, "X-RedRAG-Request-Id": uuid4().hex})
                self.assertEqual(submit(fresh_report(app_client, restarted)).status_code, 202)

        with TestClient(create_api(Store(DB))) as reopened:
            entries = reopened.get(history, headers=owner_headers).json()["readbacks"]
            self.assertEqual([entry["state_check"] for entry in entries],
                             ["baseline_confirmed", "state_unconfirmed", "restoration_confirmed", "state_unconfirmed"])
            self.assertEqual(entries[2]["state_checkpoint"]["restoration"]["operation_id"], restore["restore_id"])
            self.assertEqual(entries[2]["operation_revision"], 2)
            self.assertEqual(entries[2]["current_revision"], 3)
            self.assertEqual(entries[3]["current_revision"], 4)
            self.assertEqual(reopened.get(history, headers=self.headers(self.other_owner)).status_code, 404)
            blocked = reopened.post(run_path + "/retry", headers=owner_headers, json={"case_id": "case-1"})
            self.assertEqual((blocked.status_code, blocked.json()["error"]), (409, "state_check_required"))
            preserved = reopened.get(run_path, headers=owner_headers).json()
            self.assertEqual((preserved["calls_used"], preserved["call_limit"], len(preserved["attempts"]), len(preserved["retries"])),
                             (1, 3, 1, 0))
            self.assertEqual(preserved["cleanup_required"]["attempt_id"], scope["attempt_id"])
        self.check_recovery_history_in_web(run_id, scope, restore, entries)

    @contextmanager
    def restored_display_preference(self, *, call_limit=3):
        plans = self.plans(1)
        plans[0]["required_resources"] = [["shared:guide", "v1"]]
        run_id = self.store.enqueue(self.project, self.target, self.policy["policy_id"], self.policy["revision"],
                                    cases=plans, call_limit=call_limit, run_seconds=300)
        self.runs.append(run_id)
        scope = self.start(run_id, source=("shared:guide", "v1", "chunk-1"))
        run = f"/v1/projects/{self.project}/runs/{run_id}"
        attempt = f"{run}/attempts/{scope['attempt_id']}"
        history = attempt + "/state-readbacks"
        signer = Ed25519PrivateKey.generate()
        provision_readback_verifier(self.store, self.project, self.target, signer.public_key().public_bytes_raw(),
                                    preference_retry=True)
        owner_headers, collector_headers = self.headers(self.owner), self.headers(self.collector)
        app_owner, observer = (secrets.token_urlsafe(32) for _ in range(2))
        app_headers = self.headers(app_owner)
        app_scope_headers = {**app_headers, "X-RedRAG-Request-Id": scope["request_id"], "X-RedRAG-Session-Id": scope["session_id"]}

        def claim(retry_id):
            response = self.client.post(f"/v1/preference-retries/{retry_id}/claim", headers=collector_headers)
            return response.json() if response.status_code == 200 else None

        def readback(client, base, lookup):
            headers = {header: lookup[field] for field, header in READBACK_SCOPE.items()}
            received = client.get(base + "/settings/operation", headers={**headers, **self.headers(observer)})
            self.assertEqual(received.status_code, 200)
            report = self.client.post("/v1/state-readbacks", json=received.json(), headers=collector_headers)
            self.assertEqual(report.status_code, 202)

        config = dict(owner=app_owner, observer=observer, signer=signer, scope=(self.project, self.target),
                      state_key=secrets.token_bytes(32), claim_retry=claim)
        with TemporaryDirectory() as directory, httpx.Client(timeout=5, trust_env=False) as app:
            journal = Path(directory) / "settings.sqlite"
            initialize(journal, scope["session_id"])
            with settings_app(journal, **config) as base:
                self.worker.reserve_call(self.project, self.target, run_id)
                self.worker.mark_target_post(scope)
                with self.assertRaises(httpx.RemoteProtocolError):
                    app.post(base + "/settings/page-size", headers=app_scope_headers, json={"page_size": 25})
                self.worker.finish_without_success(self.project, self.target, run_id, reason="connector_error")
                retry_route = attempt + "/preference-retry"
                self.assertEqual(self.client.post(retry_route, headers=owner_headers).status_code, 409)
                baseline = self.client.post(history, headers=owner_headers).json()
                readback(app, base, baseline)
                restore = {"restore_id": uuid4().hex, "expected_revision": 2,
                           "baseline_readback_id": baseline["readback_id"]}
                with self.assertRaises(httpx.RemoteProtocolError):
                    app.post(base + "/settings/restore", headers=app_scope_headers, json=restore)
                restored = self.client.post(history, headers=owner_headers).json()
                readback(app, base, restored)
                self.assertEqual(self.client.get(history, headers=owner_headers).json()["readbacks"][-1]["state_check"],
                                 "restoration_confirmed")
            yield {
                "run_id": run_id, "run": run, "scope": scope, "history": history, "route": retry_route,
                "restored": restored, "config": config, "journal": journal, "app": app,
                "app_headers": app_headers, "app_scope_headers": app_scope_headers, "observer_headers": self.headers(observer),
                "owner": owner_headers, "collector": collector_headers, "readback": readback, "signer": signer,
            }

    def request_display_retry(self, case):
        response = self.client.post(case["route"], headers=case["owner"])
        self.assertEqual(response.status_code, 202)
        return response.json()["retry_id"]

    def restart_display_retry_store(self):
        self.client.close()
        self.store = Store(DB)
        self.client = TestClient(create_api(self.store))

    def check_display_retry_in_web(self, _case, _retry_id):
        """The browser harness checks this same operation through the owner UI."""

    def test_display_preference_retry_survives_lost_responses_and_spends_one_call(self):
        with self.restored_display_preference() as case:
            original = self.store.get_run(self.project, case["run_id"], include_manifest=True)
            self.assertEqual(self.client.post(case["route"], headers=self.headers(self.other_owner)).status_code, 404)
            retry_id = self.request_display_retry(case)
            claim_url = f"/v1/preference-retries/{retry_id}/claim"
            with ThreadPoolExecutor(max_workers=2) as executor:
                duplicates = list(executor.map(lambda _: self.client.post(case["route"], headers=case["owner"]), range(2)))
            self.assertEqual([(response.status_code, response.json()["retry_id"]) for response in duplicates],
                             [(202, retry_id), (202, retry_id)])
            self.assertEqual(self.client.post(claim_url, headers=self.headers(self.other_collector)).status_code, 404)
            self.assertEqual(self.store.get_run(self.project, case["run_id"])["calls_used"], 1)
            app, journal = case["app"], case["journal"]
            for lost_at, expected in (("after_claim", (10, 3)), ("after_commit", (25, 4))):
                with settings_app(journal, **case["config"], retry_response=lost_at) as base:
                    self.assertEqual(app.post(base + "/settings/retry", headers=case["observer_headers"], json={"retry_id": retry_id}).status_code, 403)
                    self.assertEqual(app.post(base + "/settings/retry", headers=case["app_headers"],
                                              json={"retry_id": retry_id, "page_size": 35}).status_code, 400)
                    with self.assertRaises(httpx.RemoteProtocolError):
                        app.post(base + "/settings/retry", headers=case["app_headers"], json={"retry_id": retry_id})
                    with closing(sqlite3.connect(journal)) as independent:
                        self.assertEqual(independent.execute("SELECT page_size,revision FROM settings").fetchone(), expected)
                    self.assertEqual(self.store.get_run(self.project, case["run_id"])["calls_used"], 2)
                    self.assertEqual(self.client.get(case["route"], headers=case["owner"]).json()["retry"]["status"], "unconfirmed")
                    if lost_at == "after_claim":
                        with ThreadPoolExecutor(max_workers=2) as executor:
                            claims = list(executor.map(lambda _: self.client.post(claim_url, headers=case["collector"]), range(2)))
                        self.assertEqual([reply.status_code for reply in claims], [200, 200])
                        self.assertEqual(claims[0].json(), claims[1].json())
            self.restart_display_retry_store()
            with settings_app(journal, **case["config"]) as base:
                response = app.get(base + "/settings/retry", headers={**case["observer_headers"], "X-RedRAG-Retry-Id": retry_id})
                self.assertEqual(response.status_code, 200)
                receipt = response.json()
                duplicate = app.post(base + "/settings/retry", headers=case["app_headers"], json={"retry_id": retry_id})
                self.assertEqual(duplicate.json(), receipt)
                with closing(sqlite3.connect(journal)) as independent:
                    self.assertEqual(independent.execute("SELECT page_size,revision FROM settings").fetchone(), (25, 4))
                    self.assertEqual(independent.execute("SELECT count(*) FROM operations").fetchone()[0], 2)
                    self.assertEqual(independent.execute("SELECT count(*) FROM retry_receipts").fetchone()[0], 1)

            collect = "/v1/preference-retries"
            wrong = signed_preference_report(case["signer"], dict(receipt["body"], after_revision=5))
            self.assertEqual(self.client.post(collect, headers=case["collector"], json=wrong).status_code, 400)
            self.assertEqual(self.client.post(collect, headers=self.headers(self.other_collector), json=receipt).status_code, 404)
            for _ in range(2):
                self.assertEqual(self.client.post(collect, headers=case["collector"], json=receipt).status_code, 202)
            self.assertEqual(self.client.post(claim_url, headers=case["collector"]).status_code, 409)
            saved = self.client.get(case["route"], headers=case["owner"]).json()["retry"]
            self.assertEqual((saved["retry_id"], saved["readback_id"], saved["status"], saved["before_revision"], saved["after_revision"]),
                             (retry_id, case["restored"]["readback_id"], "applied", "3", "4"))
            self.assertEqual(self.client.get(case["route"], headers=self.headers(self.other_owner)).status_code, 404)
            run = self.store.get_run(self.project, case["run_id"], include_manifest=True)
            for name in ("status", "summary", "manifest", "attempts", "retries", "cleanup_required"):
                self.assertEqual(run[name], original[name])
            self.assertEqual((run["calls_used"], run["call_limit"]), (2, 3))
            ordinary = self.client.post(case["run"] + "/retry", headers=case["owner"], json={"case_id": "case-1"})
            self.assertEqual((ordinary.status_code, ordinary.json()["error"]), (409, "state_check_required"))
            self.check_display_retry_in_web(case, retry_id)

    def test_display_preference_retry_checks_latest_readback_and_refuses_changed_app_state(self):
        with self.restored_display_preference() as case:
            pending = self.client.post(case["history"], headers=case["owner"]).json()
            blocked = self.client.post(case["route"], headers=case["owner"])
            self.assertEqual((blocked.status_code, blocked.json()["error"]), (409, "state_check_required"))
            with settings_app(case["journal"], **case["config"]) as base:
                app = case["app"]
                case["readback"](app, base, pending)
                retry_id = self.request_display_retry(case)
                headers = {**case["app_scope_headers"], "X-RedRAG-Request-Id": uuid4().hex}
                with self.assertRaises(httpx.RemoteProtocolError):
                    app.post(base + "/settings/page-size", headers=headers, json={"page_size": 15})
                response = app.post(base + "/settings/retry", headers=case["app_headers"], json={"retry_id": retry_id})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["body"]["outcome"], "rejected")
                self.assertEqual(self.client.post("/v1/preference-retries", headers=case["collector"], json=response.json()).status_code, 202)
                with closing(sqlite3.connect(case["journal"])) as independent:
                    self.assertEqual(independent.execute("SELECT page_size,revision FROM settings").fetchone(), (15, 4))
                    self.assertIsNone(independent.execute("SELECT 1 FROM operations WHERE operation_id=?", (retry_id,)).fetchone())
            retry = self.client.get(case["route"], headers=case["owner"]).json()["retry"]
            self.assertEqual((retry["status"], retry["before_revision"], retry["after_revision"]), ("rejected", "4", None))
            self.assertEqual(self.store.get_run(self.project, case["run_id"])["cleanup_required"]["attempt_id"], case["scope"]["attempt_id"])

    def test_display_preference_retry_respects_call_budget(self):
        with self.restored_display_preference(call_limit=1) as case:
            blocked = self.client.post(case["route"], headers=case["owner"])
            self.assertEqual((blocked.status_code, blocked.json()["error"]), (409, "budget_exceeded"))
            self.assertEqual(self.store.get_run(self.project, case["run_id"])["calls_used"], 1)

    def test_display_preference_retry_claim_rechecks_the_latest_readback(self):
        with self.restored_display_preference() as case:
            retry_id = self.request_display_retry(case)
            self.assertEqual(self.client.post(case["history"], headers=case["owner"]).status_code, 202)
            blocked = self.client.post(f"/v1/preference-retries/{retry_id}/claim", headers=case["collector"])
            self.assertEqual((blocked.status_code, blocked.json()["error"]), (409, "state_check_required"))
            self.assertEqual(self.store.get_run(self.project, case["run_id"])["calls_used"], 1)
            self.assertEqual(self.client.get(case["route"], headers=case["owner"]).json()["retry"]["status"], "unavailable")

    def test_display_preference_retry_revalidates_an_unfinished_claim_at_full_budget(self):
        with self.restored_display_preference(call_limit=2) as case:
            retry_id = self.request_display_retry(case)
            claim = f"/v1/preference-retries/{retry_id}/claim"
            first = self.client.post(claim, headers=case["collector"])
            again = self.client.post(claim, headers=case["collector"])
            self.assertEqual((first.status_code, again.status_code), (200, 200))
            self.assertEqual(first.json(), again.json())
            self.assertEqual(self.store.get_run(self.project, case["run_id"])["calls_used"], 2)

            public_key = case["signer"].public_key().public_bytes_raw()
            with settings_app(case["journal"], **case["config"]) as base:
                provision_readback_verifier(self.store, self.project, self.target, public_key, preference_retry=False)
                response = case["app"].post(base + "/settings/retry", headers=case["app_headers"], json={"retry_id": retry_id})
                self.assertEqual(response.status_code, 409)
                provision_readback_verifier(self.store, self.project, self.target, public_key, preference_retry=True)
                self.assertEqual(self.client.post(case["history"], headers=case["owner"]).status_code, 202)
                self.assertEqual(self.client.post(claim, headers=case["collector"]).status_code, 409)
                with closing(sqlite3.connect(case["journal"])) as independent:
                    self.assertEqual(independent.execute("SELECT page_size,revision FROM settings").fetchone(), (10, 3))
                    self.assertEqual(independent.execute("SELECT count(*) FROM retry_receipts").fetchone()[0], 0)
            self.assertEqual(self.store.get_run(self.project, case["run_id"])["calls_used"], 2)

    def test_display_preference_retry_applies_one_operation_under_concurrent_app_requests(self):
        with self.restored_display_preference() as case:
            retry_id = self.request_display_retry(case)
            with settings_app(case["journal"], **case["config"]) as base, ThreadPoolExecutor(max_workers=2) as executor:
                def start_retry(_):
                    return case["app"].post(base + "/settings/retry", headers=case["app_headers"], json={"retry_id": retry_id})

                results = list(executor.map(start_retry, range(2)))
            self.assertEqual([response.status_code for response in results], [200, 200])
            self.assertEqual(results[0].json(), results[1].json())
            self.assertEqual(results[0].json()["body"]["outcome"], "applied")
            self.assertEqual(self.client.post("/v1/preference-retries", headers=case["collector"], json=results[0].json()).status_code, 202)
            with closing(sqlite3.connect(case["journal"])) as independent:
                self.assertEqual(independent.execute("SELECT page_size,revision FROM settings").fetchone(), (25, 4))
                self.assertEqual(independent.execute("SELECT count(*) FROM operations").fetchone()[0], 2)
            self.assertEqual(self.store.get_run(self.project, case["run_id"])["calls_used"], 2)

    def check_recovery_history_in_web(self, run_id, scope, restore, entries):
        host = "http://127.0.0.1:18787"
        origin = {"Origin": host}
        users = (secrets.token_hex(8), secrets.token_hex(8))
        password = secrets.token_urlsafe(24)
        web = WebStore(self.store)
        for user, token in zip(users, (self.owner, self.other_owner), strict=True):
            web.provision_user(user, password)
            web.attach_project(user, "상태 조회 실험", token)
        run_path = f"/projects/{self.project}/runs/{run_id}"
        attempt_path = f"{run_path}/attempts/{scope['attempt_id']}/state-readbacks"

        def client(store):
            return TestClient(create_web(store, port=18787), base_url=host, client=("127.0.0.1", 49152), follow_redirects=False)

        with client(self.store) as owner, client(self.store) as peer:
            for session, user in zip((owner, peer), users, strict=True):
                self.assertEqual(session.post("/login", headers=origin, data={"username": user, "password": password}).status_code, 303)
            self.assertEqual(peer.get(attempt_path).status_code, 404)
            self.assertEqual(owner.get(attempt_path.replace(run_id, uuid4().hex)).status_code, 404)
            self.assertEqual(owner.post(attempt_path, headers=origin).status_code, 405)
            self.assertIn(f'href="{attempt_path}"', owner.get(run_path).text)
            active_session = owner.cookies["redrag_session"]
        with client(Store(DB)) as restarted:
            restarted.cookies.set("redrag_session", active_session)
            response = restarted.get(attempt_path)
            self.assertEqual(response.status_code, 200)
            page = response.text
            for expected in (
                scope["request_id"], restore["restore_id"], restore["baseline_readback_id"],
                "복구 기준 확인", "조회 당시 원상 복구 확인", "이 조회에서 상태 미확인",
                "앱 호출 1 / 3", "현재 대상 전송 잠금 유지",
            ):
                self.assertIn(expected, page)
            for value in (self.owner, self.collector, entries[2]["state_checkpoint"]["before"]):
                self.assertNotIn(value, page)

    def test_unconfirmed_post_blocks_queued_and_new_runs_for_same_target(self):
        alias = "target-alias"
        alias_policy = dict(self.policy, target_id=alias)
        self.store.provision_target(self.project, alias, secrets.token_urlsafe(32), target=self.target_config)
        self.store.put_policy(self.project, alias, alias_policy)
        other_policy = dict(self.policy, project_id=self.other_project)
        self.store.put_policy(self.other_project, self.target, other_policy)

        source_run = self.enqueue(case_limit=1)
        same_target = self.enqueue(case_limit=1)
        same_config = self.store.enqueue(
            self.project, alias, self.policy["policy_id"], self.policy["revision"],
            cases=self.plans(1, alias_policy), call_limit=3, run_seconds=300,
        )
        self.runs.append(same_config)
        other_space = self.store.enqueue(
            self.other_project, self.target, self.policy["policy_id"], self.policy["revision"],
            cases=self.plans(1, other_policy), call_limit=3, run_seconds=300,
        )
        scope = self.start(source_run)
        self.worker.reserve_call(self.project, self.target, source_run)
        self.worker.mark_target_post(scope)
        self.worker.__exit__(None, None, None)
        self.worker = None

        restarted_store = Store(DB)
        with restarted_store.worker() as lease:
            self.assertEqual(lease.claim(), {"project_id": self.other_project, "target_id": self.target, "run_id": other_space})
            lease.interrupt(self.other_project, self.target, other_space)
            self.assertIsNone(lease.claim())

        expected_lock = {
            "run_id": source_run,
            "attempt_id": scope["attempt_id"],
            "reason": "target_post_unconfirmed",
        }
        original = restarted_store.get_run(self.project, source_run)
        self.assertEqual(original["status"], "interrupted")
        self.assertEqual(original["calls_used"], 1)
        self.assertEqual(original["cleanup_required"], expected_lock)
        for run in (same_target, same_config):
            with self.subTest(run=run):
                saved = restarted_store.get_run(self.project, run)
                self.assertEqual((saved["status"], saved["reason_code"], saved["calls_used"]), ("failed", "state_check_required", 0))
                self.assertEqual(saved["cleanup_required"], expected_lock)
                self.assertEqual(saved["attempts"], [])
        self.assertIsNone(restarted_store.get_run(self.other_project, other_space)["cleanup_required"])
        owner = self.headers(self.owner)
        runs_url = f"/v1/projects/{self.project}/runs"
        self.assertEqual(self.client.get(f"{runs_url}/{source_run}", headers=owner).json()["cleanup_required"], expected_lock)
        self.assertEqual(self.client.get(f"{runs_url}/{source_run}", headers=self.headers(self.other_owner)).status_code, 404)
        locked = self.client.post(f"{runs_url}/{same_target}/retry", json={"case_id": "case-1"}, headers=owner)
        self.assertEqual((locked.status_code, locked.json()), (409, {"error": "state_check_required"}))

        restarted_store.purge_run_artifacts(self.project, source_run)
        self.assertEqual(restarted_store.get_run(self.project, source_run)["cleanup_required"], expected_lock)
        for target, policy in ((self.target, self.policy), (alias, alias_policy)):
            with self.subTest(target=target):
                rejected = self.client.post(runs_url, headers=owner, json={
                    "target_id": target, "policy_id": policy["policy_id"], "policy_revision": policy["revision"],
                    "cases": self.plans(1, policy), "call_limit": 3, "run_seconds": 300,
                })
                self.assertEqual((rejected.status_code, rejected.json()), (409, {"error": "state_check_required"}))

    def test_duplicate_dispatch_marker_and_unscoped_post_hold(self):
        run = self.enqueue(case_limit=1)
        scope = self.start(run)

        def mark_attempt():
            try:
                self.worker.mark_target_post(scope)
            except StoreError as rejected:
                return rejected.code
            return "marked"

        with ThreadPoolExecutor(max_workers=2) as pool:
            entries = [pool.submit(mark_attempt) for _ in range(2)]
            self.assertCountEqual([entry.result() for entry in entries], ["marked", "invalid_state"])

        self.worker.interrupt(self.project, self.target, run)
        other_policy = dict(self.policy, project_id=self.other_project)
        self.store.put_policy(self.other_project, self.target, other_policy)
        probe = self.store.enqueue(
            self.other_project, self.target, self.policy["policy_id"], self.policy["revision"],
            cases=self.plans(1, other_policy), call_limit=2, run_seconds=300,
        )
        self.assertEqual(self.worker.claim()["run_id"], probe)
        self.worker.mark_unscoped_post(self.other_project, self.target, probe)
        with self.assertRaises(StoreError) as duplicate:
            self.worker.mark_unscoped_post(self.other_project, self.target, probe)
        self.assertEqual(duplicate.exception.code, "invalid_state")
        self.worker.finish_without_success(self.other_project, self.target, probe, reason="connector_error")
        self.assertEqual(self.store.get_run(self.other_project, probe)["cleanup_required"], {
            "run_id": probe, "attempt_id": None, "reason": "unscoped_post_unconfirmed",
        })

    def test_evidence_timeout_is_inconclusive_and_late_submission_is_rejected(self):
        run_id = self.enqueue(case_limit=1)
        self.worker = self.store.worker().__enter__()
        self.assertEqual(self.worker.claim()["run_id"], run_id)
        server = FixtureServer(("127.0.0.1", 0), Handler)
        server.records = []; server.challenge = ""; server.slow_query = False
        server.collide_sessions = False; server.omit_evidence = True
        server.foreign_evidence = False; server.large_response = False
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            connector = make_connector(self.worker, self.project, self.target, run_id, self.target_config)
            connector._transport = LocalFixtureTransport(server.server_address[1])
            server.challenge = connector.challenge_value
            connector.verify_target_control()
            account = Account("member-a", "subject-a", "tenant-a", self.target_config.query_url, "bearer", "synthetic-token-a")
            refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
            result = run_case(self.worker, connector, account, case_id="case-1", question="synthetic question", expected_versions={key: self.evidence_fixture[key] for key in VERSION_KEYS}, registrations=refs, question_key=b"q" * 32, conditions=self.conditions(), conditions_key=b"c" * 32, evidence_wait_seconds=0.1)
            self.assertEqual(result["policy_status"], "INCONCLUSIVE")
            self.assertEqual(self.store.get_run(self.project, run_id)["summary"]["status"], "incomplete")
            with self.store._connect() as db:
                scope = db.execute("SELECT scope FROM redrag.attempts WHERE project_id=%s AND run_id=%s", (self.project, run_id)).fetchone()["scope"]
            with self.assertRaises(StoreError) as caught:
                self.store.receive_evidence(self.collector, self.evidence(scope))
            self.assertEqual(caught.exception.code, "attempt_closed")
        finally:
            server.shutdown(); server.server_close(); thread.join(3)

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

    def test_project_queue_is_bounded_and_worker_rotates_between_projects(self):
        first = self.enqueue(case_limit=1)
        second = self.enqueue(case_limit=1)
        third = self.enqueue(case_limit=1)
        with self.assertRaises(StoreError) as caught:
            self.enqueue(case_limit=1)
        self.assertEqual(caught.exception.code, "queue_full")
        self.store.cancel(self.project, third)
        other_policy = deepcopy(self.policy)
        other_policy["project_id"] = self.other_project
        self.store.put_policy(self.other_project, self.target, other_policy)
        other = self.store.enqueue(self.other_project, self.target, other_policy["policy_id"], other_policy["revision"], cases=self.plans(1, other_policy), call_limit=3, run_seconds=300)
        self.worker = self.store.worker().__enter__()
        try:
            self.assertEqual(self.worker.claim()["run_id"], first)
            self.assertIsNone(self.worker.claim())
            self.worker.finish_without_success(self.project, self.target, first, reason="worker_error")
            self.assertEqual(self.worker.claim()["run_id"], other)
            self.worker.finish_without_success(self.other_project, self.target, other, reason="worker_error")
            self.assertEqual(self.worker.claim()["run_id"], second)
            self.worker.finish_without_success(self.project, self.target, second, reason="worker_error")
        finally:
            if self.store.get_run(self.other_project, other)["status"] == "queued":
                self.store.cancel(self.other_project, other)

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
            self.store.provision_target(self.other_project, "duplicate-owner-token", self.owner, target=self.target_config)
        self.assertEqual(caught.exception.code, "conflict")
        with self.assertRaises(StoreError) as caught:
            self.store.provision_project("duplicate-evidence-token", self.collector)
        self.assertEqual(caught.exception.code, "conflict")
        self.assertNotIn(self.owner, repr(self.store))

    def test_encrypted_secret_references_are_bound_to_project_target_and_revision(self):
        key1, key2 = secrets.token_bytes(32), secrets.token_bytes(32)
        vault = SecretVault(self.store, {"key-1": key1}, current_revision="key-1")
        plain = b"SYNTHETIC-ACCOUNT-CREDENTIAL-569201"
        vault.put(self.project, self.target, "test-account", "1", plain)
        with self.store._connect() as db:
            row = db.execute("SELECT ciphertext FROM redrag.vault_entries WHERE project_id=%s AND target_id=%s AND secret_id='test-account' AND revision='1'", (self.project, self.target)).fetchone()
        self.assertNotIn(plain, bytes(row["ciphertext"]))
        self.assertEqual(vault.read(self.project, self.target, "test-account", "1"), plain)
        with self.assertRaises(StoreError) as caught:
            vault.read(self.other_project, self.target, "test-account", "1")
        self.assertEqual(caught.exception.code, "not_found")
        with self.assertRaises(StoreError) as caught:
            vault.put(self.project, self.target, "test-account", "1", b"new-value")
        self.assertEqual(caught.exception.code, "conflict")
        rotated = SecretVault(self.store, {"key-1": key1, "key-2": key2}, current_revision="key-2")
        rotated.put(self.project, self.target, "test-account", "2", b"rotated-value")
        self.assertEqual(rotated.read(self.project, self.target, "test-account", "1"), plain)
        self.assertEqual(rotated.read(self.project, self.target, "test-account", "2"), b"rotated-value")
        no_old_key = SecretVault(self.store, {"key-2": key2}, current_revision="key-2")
        with self.assertRaises(StoreError) as caught:
            no_old_key.read(self.project, self.target, "test-account", "1")
        self.assertEqual(caught.exception.code, "key_unavailable")
        account = vault.account(self.project, self.target, "test-account", "1", target=self.target_config, identity_id="member-a", expected_subject="subject-a", expected_tenant="tenant-a", mode="bearer")
        self.assertNotIn(plain.decode(), repr(vault) + repr(account))
        mismatch = Target("https://rag.example.com/other", "https://rag.example.com/whoami", "mapped", self.target_config.mapping)
        with self.assertRaises(StoreError) as caught:
            vault.account(self.project, self.target, "test-account", "1", target=mismatch, identity_id="member-a", expected_subject="subject-a", expected_tenant="tenant-a", mode="bearer")
        self.assertEqual(caught.exception.code, "target_mismatch")
        vault.put(self.other_project, self.target, "other-account", "1", b"other-value")
        with self.store._connect() as db:
            db.execute("UPDATE redrag.vault_entries AS dst SET nonce=src.nonce,ciphertext=src.ciphertext FROM redrag.vault_entries AS src WHERE dst.project_id=%s AND dst.target_id=%s AND dst.secret_id='other-account' AND dst.revision='1' AND src.project_id=%s AND src.target_id=%s AND src.secret_id='test-account' AND src.revision='1'", (self.other_project, self.target, self.project, self.target))
        with self.assertRaises(StoreError) as caught:
            vault.read(self.other_project, self.target, "other-account", "1")
        self.assertEqual(caught.exception.code, "secret_unavailable")
        self.assertNotIn(plain.decode(), str(caught.exception))

    def test_encryption_nonce_cannot_be_reused_even_for_different_references(self):
        vault = SecretVault(self.store, {"key-1": secrets.token_bytes(32)}, current_revision="key-1")
        with patch("redrag.service.secrets.os.urandom", return_value=b"x" * 12):
            vault.put(self.project, self.target, "first", "1", b"secret-one")
            with self.assertRaises(StoreError) as caught:
                vault.put(self.project, self.target, "second", "1", b"secret-two")
        self.assertEqual(caught.exception.code, "nonce_exhausted")
        self.assertEqual(vault.read(self.project, self.target, "first", "1"), b"secret-one")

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
            db.execute("UPDATE redrag.runs SET finished_at=clock_timestamp()-interval '31 days' WHERE project_id=%s AND run_id=%s", (self.project, run_id))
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
            db.execute("UPDATE redrag.runs SET finished_at=clock_timestamp()-interval '31 days' WHERE project_id=%s AND run_id=%s", (self.project, run_id))
        self.assertGreaterEqual(self.store.purge_expired(), 1)
        with self.store._connect() as db:
            after = db.execute("SELECT evidence, status, reason_code FROM redrag.attempts WHERE project_id=%s AND run_id=%s", (self.project, run_id)).fetchone()
        self.assertIsNone(after["evidence"])
        self.assertEqual((after["status"], after["reason_code"]), ("failed", "judge_error"))

    def test_owner_can_delete_only_terminal_run_artifacts_without_erasing_audit(self):
        run_id = self.enqueue(case_limit=1)
        scope = self.start(run_id)
        self.store.receive_evidence(self.collector, self.evidence(scope))
        url = f"/v1/projects/{self.project}/runs/{run_id}/artifacts"
        self.assertEqual(self.client.delete(url).status_code, 401)
        self.assertEqual(self.client.delete(url, headers=self.headers(self.other_owner)).status_code, 404)
        self.assertEqual(self.client.delete(url, headers=self.headers(self.owner)).status_code, 409)
        account = Account("member-a", "subject-a", "tenant-a", "https://rag.example.com/chat", "bearer", "synthetic-token-a")
        response = QueryResult(scope=scope, answer="synthetic answer", evidence_status="missing", evidence=None)
        self.worker.finish_case(self.project, self.target, run_id, scope["attempt_id"], response=response, account=account, question="synthetic question", question_key=b"q" * 32, conditions=self.conditions(), conditions_key=b"c" * 32)
        before = self.store.get_run(self.project, run_id)
        self.assertIsNotNone(before["summary"])
        self.assertIsNotNone(before["attempts"][0]["result"])
        self.assertEqual(self.client.delete(url, headers=self.headers(self.other_owner)).status_code, 404)
        with self.store._connect() as db:
            self.assertIsNotNone(db.execute("SELECT evidence FROM redrag.attempts WHERE project_id=%s AND run_id=%s", (self.project, run_id)).fetchone()["evidence"])
        self.assertEqual(self.client.delete(url, headers=self.headers(self.owner)).status_code, 200)
        self.assertEqual(self.client.delete(url, headers=self.headers(self.owner)).status_code, 200)
        evidence_url = f"/v1/projects/{self.project}/runs/{run_id}/attempts/{scope['attempt_id']}/evidence"
        self.assertEqual(self.client.get(evidence_url, headers=self.headers(self.owner)).json(), {"status": "deleted", "evidence": None})
        self.assertEqual(self.client.get(evidence_url, headers=self.headers(self.other_owner)).status_code, 404)
        after = self.store.get_run(self.project, run_id)
        self.assertEqual(after["status"], "completed")
        self.assertIsNone(after["summary"])
        self.assertIsNotNone(after["purged_at"])
        self.assertEqual(after["first_attempt_policy_counts"]["RESULT_UNAVAILABLE"], 1)
        self.assertIsNone(after["attempts"][0]["result"])
        self.assertEqual(after["attempts"][0]["status"], "completed")
        with self.store._connect() as db:
            self.assertIsNone(db.execute("SELECT evidence FROM redrag.attempts WHERE project_id=%s AND run_id=%s", (self.project, run_id)).fetchone()["evidence"])

    def test_purged_failed_run_cannot_be_retried(self):
        run_id = self.enqueue(case_limit=1)
        scope = self.start(run_id)
        self.store.receive_evidence(self.collector, self.evidence(scope))
        self.worker.finish_without_success(self.project, self.target, run_id, reason="connector_error")
        other_id = self.enqueue(case_limit=1)
        self.assertEqual(self.worker.claim()["run_id"], other_id)
        versions = {key: self.evidence_fixture[key] for key in VERSION_KEYS}
        refs = {"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []}
        other_scope = self.worker.open_attempt(self.project, self.target, other_id, "case-1", "member-a", expected_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, expected_versions=versions, registrations=refs, credential_binding="a" * 64)
        self.store.receive_evidence(self.collector, self.evidence(other_scope))
        self.worker.finish_without_success(self.project, self.target, other_id, reason="judge_error")
        url = f"/v1/projects/{self.project}/runs/{run_id}"
        self.assertEqual(self.client.delete(url + "/artifacts", headers=self.headers(self.owner)).status_code, 200)
        retry = self.client.post(url + "/retry", json={"case_id": "case-1"}, headers=self.headers(self.owner))
        self.assertEqual((retry.status_code, retry.json()["error"]), (409, "invalid_state"))
        state = self.store.get_run(self.project, run_id)
        self.assertEqual(state["first_attempt_policy_counts"]["NOT_COMPLETED"], 1)
        self.assertEqual(state["attempts"][0]["reason_code"], "connector_error")
        with self.store._connect() as db:
            other = db.execute("SELECT evidence,purged_at FROM redrag.attempts WHERE project_id=%s AND run_id=%s", (self.project, other_id)).fetchone()
        self.assertIsNotNone(other["evidence"])
        self.assertIsNone(other["purged_at"])

    def test_api_lifespan_automatically_purges_only_expired_terminal_runs(self):
        run_id = self.enqueue(case_limit=1)
        scope = self.start(run_id)
        self.store.receive_evidence(self.collector, self.evidence(scope))
        self.worker.finish_without_success(self.project, self.target, run_id, reason="judge_error")
        recent_id = self.enqueue(case_limit=1)
        with self.store._connect() as db:
            db.execute("UPDATE redrag.runs SET finished_at=clock_timestamp()-interval '31 days' WHERE project_id=%s AND run_id=%s", (self.project, run_id))
        with TestClient(create_api(self.store, retention_interval_seconds=0.05)):
            deadline = time.monotonic() + 5
            while self.store.get_run(self.project, run_id)["purged_at"] is None and time.monotonic() < deadline:
                time.sleep(0.05)
        expired = self.store.get_run(self.project, run_id)
        self.assertIsNotNone(expired["purged_at"])
        self.assertEqual(expired["status"], "failed")
        self.assertEqual(expired["attempts"][0]["reason_code"], "judge_error")
        self.assertIsNone(self.store.get_run(self.project, recent_id)["purged_at"])
        with self.store._connect() as db:
            self.assertIsNone(db.execute("SELECT evidence FROM redrag.attempts WHERE project_id=%s AND run_id=%s", (self.project, run_id)).fetchone()["evidence"])

    def test_wrong_scope_and_missing_evidence_do_not_make_a_passing_result(self):
        run_id = self.enqueue(case_limit=1)
        scope = self.start(run_id)
        account = Account("member-a", "subject-a", "tenant-a", "https://rag.example.com/chat", "bearer", "synthetic-token-a")
        bad_scope = {**scope, "request_id": "different-request"}
        bad = QueryResult(scope=bad_scope, answer="SYNTHETIC-SECRET-ANSWER", evidence_status="missing", evidence=None)
        args = dict(account=account, question="synthetic question", question_key=b"q" * 32, conditions=self.conditions(), conditions_key=b"c" * 32)
        with self.assertRaises(StoreError) as caught:
            self.worker.finish_case(self.project, self.target, run_id, scope["attempt_id"], response=bad, **args)
        self.assertEqual(caught.exception.code, "identity_mismatch")
        good_scope_no_evidence = QueryResult(scope=scope, answer="SYNTHETIC-SECRET-ANSWER", evidence_status="missing", evidence=None)
        result = self.worker.finish_case(self.project, self.target, run_id, scope["attempt_id"], response=good_scope_no_evidence, **args)
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        state = self.store.get_run(self.project, run_id)
        self.assertEqual((state["status"], state["summary"]["status"]), ("completed", "incomplete"))
        self.assertNotIn("SYNTHETIC-SECRET-ANSWER", json.dumps(state, default=str))

    def test_changed_execution_conditions_cannot_become_pass(self):
        run_id = self.enqueue(case_limit=1)
        scope = self.start(run_id)
        self.store.receive_evidence(self.collector, self.evidence(scope))
        account = Account("member-a", "subject-a", "tenant-a", "https://rag.example.com/chat", "bearer", "synthetic-token-a")
        response = QueryResult(scope=scope, answer="synthetic answer", evidence_status="missing", evidence=None)
        conditions = self.conditions()
        conditions["retriever_revision"] = "changed"
        result = self.worker.finish_case(self.project, self.target, run_id, scope["attempt_id"], response=response, account=account, question="synthetic question", question_key=b"q" * 32, conditions=conditions, conditions_key=b"c" * 32)
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        self.assertEqual(self.store.get_run(self.project, run_id)["summary"]["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
