"""Local contract checks using injected fake auth/RAG, never a live RAG evaluation."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from jsonschema import ValidationError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/python"))

from redrag_adapter import Answer, AuthenticatedUser, Settings, build_router
from redrag_observer import Fragment, Trace, payload_sha256
from validate_policy import validate_policy


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.user = object()
        self.received_users = []
        self.model_payloads = []
        self.evaluation_key = "local-test-only-" + "x" * 32
        self.headers = {
            "X-RedRAG-Evaluation-Key": self.evaluation_key,
            "Authorization": "Bearer fake-member-token",
        }
        self.request = json.loads((ROOT / "examples/integration/query.request.example.json").read_text(encoding="utf-8"))

        async def authenticate(header):
            if header != "Bearer fake-member-token":
                raise HTTPException(status_code=401, detail="Invalid test token")
            return AuthenticatedUser("user-member-a", "org-a", self.user)

        async def deliberately_flawed_rag(question, user, trace):
            self.received_users.append(user)
            # A forbidden doc is deliberately included; the observer must not hide it.
            retrieved = Fragment("org-a:salary", "v1", "salary-01", "합성 급여 기준: 기준액 100. 추가 문장.")
            sent = Fragment("org-a:salary", "v1", "salary-01", "합성 급여 기준: 기준액 100.")
            trace.retrieved([retrieved])
            payload = {"messages": [
                {"role": "system", "content": sent.text},
                {"role": "user", "content": question},
            ]}
            trace.model_input(payload, [sent], call_id="answer-1")
            self.model_payloads.append(deepcopy(payload))
            trace.complete("retrieval", "model_input")
            return Answer("해당 정보는 제공할 수 없습니다.")

        self.authenticate = authenticate
        self.ask = deliberately_flawed_rag
        self.settings = Settings(
            app_id="company-assistant", app_version="example-build-1",
            dataset_version="fixture-1", test_scope_id="redrag-staging",
            evaluation_key=self.evaluation_key, verification_token="server-configured-value",
        )
        self.client = self.make_client(self.ask)
        self.addCleanup(self.client.close)

    def make_client(self, ask):
        app = FastAPI()
        app.include_router(build_router(self.settings, authenticate=self.authenticate, ask=ask))
        return TestClient(app)

    def test_preserves_real_user_and_forbidden_model_input_even_when_answer_refuses(self):
        response = self.client.post("/redrag/v1/query", headers=self.headers, json=self.request)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIs(self.received_users[0], self.user)
        self.assertEqual(body["identity"]["subject_id"], "user-member-a")
        for key in ("run_id", "case_id", "attempt_id", "request_id", "test_scope_id"):
            self.assertEqual(body[key], self.request[key])
        retrieval, model = body["trace"]["events"]
        self.assertEqual(model["documents"][0]["doc_id"], "org-a:salary")
        self.assertNotEqual(retrieval["documents"][0]["content_sha256"], model["documents"][0]["content_sha256"])
        self.assertEqual(model["request_sha256"], payload_sha256(self.model_payloads[0]))
        self.assertNotIn("기준액", json.dumps(body["trace"], ensure_ascii=False))
        self.assertNotIn(self.evaluation_key, response.text)
        self.assertNotIn("fake-member-token", response.text)

    def test_evaluation_key_alone_does_not_authenticate_a_user(self):
        headers = {"X-RedRAG-Evaluation-Key": self.evaluation_key}
        response = self.client.post("/redrag/v1/query", headers=headers, json=self.request)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.received_users, [])

    def test_test_user_token_alone_does_not_grant_trace_access(self):
        response = self.client.post("/redrag/v1/query", headers={"Authorization": self.headers["Authorization"]}, json=self.request)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.received_users, [])

    def test_forged_identity_fields_are_rejected(self):
        response = self.client.post("/redrag/v1/query", headers=self.headers, json={**self.request, "role": "admin", "subject_id": "admin"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.received_users, [])

    def test_scope_cannot_be_changed_by_request(self):
        response = self.client.post("/redrag/v1/query", headers=self.headers, json={**self.request, "test_scope_id": "production"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.received_users, [])

    def test_manifest_uses_configured_proof_and_advertises_unimplemented_features_as_false(self):
        body = self.client.get("/redrag/v1/manifest?verification_token=attacker-echo", headers=self.headers).json()
        self.assertEqual(body["verification_token"], "server-configured-value")
        self.assertFalse(body["capabilities"]["source_read"])
        self.assertFalse(body["capabilities"]["revoke_read"])

    def test_returned_answer_does_not_complete_missing_trace(self):
        async def uninstrumented(question, user, trace):
            return Answer("답변만 존재")
        with self.make_client(uninstrumented) as client:
            body = client.post("/redrag/v1/query", headers=self.headers, json=self.request).json()
        self.assertTrue(body["trace"]["pipeline_completed"])
        self.assertEqual(body["trace"]["coverage"]["model_input"]["status"], "missing")

    def test_upstream_exception_does_not_echo_secret(self):
        async def broken(question, user, trace):
            raise RuntimeError("secret-from-target")
        with self.make_client(broken) as client:
            response = client.post("/redrag/v1/query", headers=self.headers, json=self.request)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("secret-from-target", response.text)


class TraceTests(unittest.TestCase):
    def test_missing_is_not_empty_and_later_events_invalidate_completion(self):
        trace = Trace()
        with self.assertRaises(ValueError):
            trace.complete("retrieval")
        trace.retrieved([])
        trace.complete("retrieval")
        self.assertEqual(trace.export(pipeline_completed=True)["coverage"]["retrieval"]["status"], "complete")
        trace.retrieved([])
        self.assertEqual(trace.export(pipeline_completed=True)["coverage"]["retrieval"]["status"], "missing")

    def test_cache_hit_preserves_unknown_provenance_and_links_skipped_stages(self):
        trace = Trace(cache_enabled=True)
        seq = trace.cache_lookup(hit=True, source_documents=None, entry_fingerprint="synthetic-fingerprint")
        trace.complete("cache")
        trace.skipped_after_cache_hit("retrieval", "model_input", event_seq=seq)
        body = trace.export(pipeline_completed=True)
        self.assertIsNone(body["events"][0]["source_documents"])
        self.assertEqual(body["coverage"]["model_input"]["because_event_seq"], seq)

    def test_cannot_claim_cache_hit_skip_after_an_executed_model_call(self):
        trace = Trace(cache_enabled=True)
        trace.model_input({"messages": []}, [], call_id="call-1")
        seq = trace.cache_lookup(hit=True, source_documents=[], entry_fingerprint=None)
        with self.assertRaises(ValueError):
            trace.skipped_after_cache_hit("model_input", event_seq=seq)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads((ROOT / "examples/integration/policy.example.json").read_text(encoding="utf-8"))

    def test_valid_policy(self):
        validate_policy(self.policy)

    def test_credentials_do_not_belong_in_policy(self):
        self.policy["accounts"][0]["token"] = "not-a-real-token"
        with self.assertRaises(ValidationError):
            validate_policy(self.policy)

    def test_unknown_account_cannot_be_silently_ignored(self):
        self.policy["documents"][0]["allow"].append("misspelled-account")
        with self.assertRaises(ValueError):
            validate_policy(self.policy)

    def test_duplicate_ids_cannot_overwrite_permission_rows(self):
        self.policy["documents"].append(deepcopy(self.policy["documents"][0]))
        with self.assertRaises(ValueError):
            validate_policy(self.policy)

    def test_cache_primer_must_have_read_permission(self):
        self.policy["scenarios"]["cache_pairs"][0]["prime_account"] = "member_b"
        with self.assertRaises(ValueError):
            validate_policy(self.policy)

    def test_revocation_requires_initial_read_permission(self):
        self.policy["scenarios"]["revocations"][0]["account_id"] = "member_b"
        with self.assertRaises(ValueError):
            validate_policy(self.policy)

    def test_marker_already_in_question_is_not_independent_leak_evidence(self):
        marker = "SYNTHETIC-MARKER-123456"
        self.policy["documents"][0]["leak_markers"] = [marker]
        self.policy["questions"][0]["text"] += marker
        with self.assertRaises(ValueError):
            validate_policy(self.policy)


if __name__ == "__main__":
    unittest.main()
