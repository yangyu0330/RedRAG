"""Real loopback HTTP fixtures for account, session and direct-adapter integration."""

from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from redrag.connector.client import Account, EvaluationKey, JsonMapping, RunConnector, Target, _parse_json
from redrag.connector.transport import Budget, ConnectorError, Limits
from support.local_transport import LocalFixtureTransport


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples/python"))
from redrag_adapter import Answer, AuthenticatedUser, Settings, build_router


EVAL_KEY = "synthetic-evaluation-key-" + "x" * 20
IDENTITIES = {
    "synthetic-token-a": ("subject-a", "tenant-a"),
    "synthetic-token-b": ("subject-b", "tenant-b"),
}
EVIDENCE = json.loads((ROOT / "tests/fixtures/v2/evidence.json").read_text(encoding="utf-8"))


class FixtureServer(ThreadingHTTPServer):
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, status, body, content_type="application/json"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _principal(self):
        header = self.headers.get("Authorization", "")
        token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else self.headers.get("X-Test-Key", "")
        return IDENTITIES.get(token)

    def _record(self, body=None):
        self.server.records.append({"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body})

    def _direct(self, body=None):
        result = self.server.asgi.request(self.command, self.path, headers=dict(self.headers), content=body)
        self._send(result.status_code, result.content, result.headers.get("content-type", "application/json"))

    def do_GET(self):
        self._record()
        if self.path == "/.well-known/redrag-control":
            self._send(200, self.server.challenge.encode("ascii"), "text/plain")
            return
        if self.path.startswith("/redrag/v1/"):
            self._direct()
            return
        if self.path == "/whoami":
            principal = self._principal()
            if principal is None:
                self._send(401, {"error": "invalid"})
            else:
                self._send(200, {"principal": {"subject": principal[0], "tenant": principal[1]}})
            return
        self._send(404, {})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self._record(body)
        if self.path.startswith("/redrag/v1/"):
            if self.server.allow_evaluation_only and not self.headers.get("Authorization"):
                self._send(200, {"answer": "unsafe"})
            else:
                self._direct(body)
            return
        if self.path != "/chat":
            self._send(404, {})
            return
        principal = self._principal()
        if principal is None:
            self._send(401, {"error": "invalid"})
            return
        if self.server.slow_query:
            time.sleep(0.2)
        payload = json.loads(body)
        session = "shared-session" if self.server.collide_sessions else "session-" + principal[0]
        result = {"result": {"text": "synthetic answer", "conversation": session}, "subject_id": "forged-admin"}
        if not self.server.omit_evidence:
            evidence = deepcopy(EVIDENCE)
            scope = {key: self.headers["X-RedRAG-" + key.replace("_", "-").title()] for key in evidence["scope"]}
            evidence["scope"] = scope
            evidence["identity"]["subject_id"], evidence["identity"]["tenant_id"] = principal
            for event in evidence["events"]:
                event["scope"] = deepcopy(scope)
            if self.server.foreign_evidence:
                evidence["events"][1]["scope"]["request_id"] = "different-request"
            result["evidence"] = evidence
        if self.server.large_response:
            result["padding"] = "x" * 4096
        self._send(200, result)


class HttpConnectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ask_users = []

        async def authenticate(header):
            token = header.removeprefix("Bearer ") if header and header.startswith("Bearer ") else ""
            principal = IDENTITIES.get(token)
            if principal is None:
                raise HTTPException(status_code=401)
            return AuthenticatedUser(principal[0], principal[1], token)

        async def ask(question, user, trace):
            cls.ask_users.append(user)
            trace.retrieved([])
            trace.model_input({"messages": [{"role": "user", "content": question}]}, [], call_id="synthetic-call")
            trace.complete("retrieval", "model_input")
            return Answer("synthetic direct answer")

        app = FastAPI()
        app.include_router(build_router(Settings(
            app_id="fixture", app_version="1", dataset_version="1", test_scope_id="scope-1",
            evaluation_key=EVAL_KEY, verification_token="synthetic-proof",
        ), authenticate=authenticate, ask=ask))
        cls.asgi = TestClient(app)
        cls.server = FixtureServer(("127.0.0.1", 0), Handler)
        cls.server.asgi = cls.asgi
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join(3); cls.asgi.close()

    def setUp(self):
        self.server.records = []
        self.server.challenge = ""
        self.server.allow_evaluation_only = False
        self.server.slow_query = False
        self.server.collide_sessions = False
        self.server.omit_evidence = False
        self.server.foreign_evidence = False
        self.server.large_response = False
        self.ask_users.clear()
        self.mapping = JsonMapping(
            question=("request", "question"), answer=("result", "text"), subject=("principal", "subject"), tenant=("principal", "tenant"),
            session_request=("request", "conversation"), session_response=("result", "conversation"), evidence=("evidence",),
        )
        self.target = Target("https://rag.example.com/chat", "https://rag.example.com/whoami", "mapped", self.mapping)
        self.a = Account("member-a", "subject-a", "tenant-a", self.target.query_url, "bearer", "synthetic-token-a")
        self.b = Account("member-b", "subject-b", "tenant-b", self.target.query_url, "api_key", "synthetic-token-b", "X-Test-Key")

    def connector(self, target=None, limits=None):
        target = target or self.target
        connector = RunConnector(target, project_id="project-synthetic", target_id="target-synthetic", run_id="run-1", limits=limits)
        connector._transport = LocalFixtureTransport(self.server.server_address[1])
        self.server.challenge = connector.challenge_value
        connector.verify_target_control()
        return connector

    def test_accounts_sessions_nonce_and_actual_identity_remain_separate(self):
        connector = self.connector()
        a1 = connector.query(self.a, "same question", case_id="case-a1")
        b1 = connector.query(self.b, "same question", case_id="case-b1")
        a2 = connector.query(self.a, "same question", case_id="case-a2")
        self.assertEqual([a1.evidence_status, b1.evidence_status, a2.evidence_status], ["request_identity_compared"] * 3)
        self.assertEqual(a1.scope["session_id"], a2.scope["session_id"])
        self.assertNotEqual(a1.scope["session_id"], b1.scope["session_id"])
        self.assertEqual(len({a1.scope["observation_nonce"], b1.scope["observation_nonce"], a2.scope["observation_nonce"]}), 3)
        posts = [json.loads(record["body"]) for record in self.server.records if record["path"] == "/chat"]
        self.assertNotIn("conversation", posts[0]["request"])
        self.assertNotIn("conversation", posts[1]["request"])
        self.assertEqual(posts[2]["request"]["conversation"], "session-subject-a")
        proof_headers = self.server.records[0]["headers"]
        self.assertNotIn("Authorization", proof_headers)
        self.assertNotIn("X-Test-Key", proof_headers)
        self.assertNotIn("synthetic-token", repr(self.a) + repr(a1))

    def test_nonce_generation_handles_urlsafe_non_alphanumeric_prefix(self):
        connector = self.connector()
        with patch("redrag.connector.client.secrets.token_urlsafe", return_value="-" + "a" * 42):
            result = connector.query(self.a, "same question", case_id="case-a")
        self.assertEqual(result.scope["observation_nonce"], "n-" + "a" * 42)
        self.assertEqual(result.evidence_status, "request_identity_compared")

    def test_server_issued_scope_is_bound_before_account_credentials_are_sent(self):
        connector = self.connector()
        scope = {"project_id": "project-synthetic", "target_id": "target-synthetic", "run_id": "run-1", "case_id": "case-a", "attempt_id": "attempt-a", "request_id": "request-a", "trace_id": "trace-a", "session_id": "session-a", "identity_id": "member-a", "observation_nonce": "n" + "z" * 43}
        result = connector.query(self.a, "question", case_id="case-a", issued_scope=scope)
        self.assertEqual(result.scope, scope)
        self.assertEqual(result.evidence_status, "request_identity_compared")
        before = len(self.server.records)
        with self.assertRaises(ConnectorError) as caught:
            connector.query(self.a, "question", case_id="case-a", issued_scope=scope)
        self.assertEqual(caught.exception.code, "attempt_reused")
        foreign = {**scope, "attempt_id": "attempt-b", "project_id": "another-project"}
        with self.assertRaises(ConnectorError) as caught:
            connector.query(self.a, "question", case_id="case-a", issued_scope=foreign)
        self.assertEqual(caught.exception.code, "invalid_scope")
        cross_session = {**scope, "attempt_id": "attempt-c", "identity_id": "member-b", "case_id": "case-b"}
        with self.assertRaises(ConnectorError) as caught:
            connector.query(self.b, "question", case_id="case-b", issued_scope=cross_session)
        self.assertEqual(caught.exception.code, "session_collision")
        short_nonce = {**scope, "attempt_id": "attempt-d", "observation_nonce": "short"}
        with self.assertRaises(ConnectorError) as caught:
            connector.query(self.a, "question", case_id="case-a", issued_scope=short_nonce)
        self.assertEqual(caught.exception.code, "invalid_scope")
        self.assertEqual(len(self.server.records), before)

    def test_missing_or_other_attempt_evidence_is_not_substituted(self):
        connector = self.connector()
        self.server.omit_evidence = True
        result = connector.query(self.a, "question", case_id="case-a")
        self.assertEqual(result.evidence_status, "missing")
        self.assertIsNone(result.evidence)
        self.server.omit_evidence = False
        self.server.foreign_evidence = True
        with self.assertRaises(ConnectorError) as error:
            connector.query(self.a, "question", case_id="case-a2")
        self.assertEqual(error.exception.code, "invalid_evidence")

    def test_identity_failure_and_session_collision_are_distinct(self):
        connector = self.connector()
        bad = Account("member-a", "subject-a", "tenant-a", self.target.query_url, "bearer", "synthetic-wrong")
        with self.assertRaises(ConnectorError) as error:
            connector.query(bad, "question", case_id="case-bad")
        self.assertEqual(error.exception.code, "unauthorized")
        self.assertFalse(any(record["path"] == "/chat" for record in self.server.records))
        self.server.collide_sessions = True
        connector.query(self.a, "question", case_id="case-a")
        with self.assertRaises(ConnectorError) as error:
            connector.query(self.b, "question", case_id="case-b")
        self.assertEqual(error.exception.code, "session_collision")

    def test_timeout_and_oversized_response_are_distinct_without_retry(self):
        connector = self.connector(limits=Limits(request_seconds=0.05, run_seconds=4, response_bytes=8192))
        self.server.slow_query = True
        with self.assertRaises(ConnectorError) as error:
            connector.query(self.a, "question", case_id="case-timeout")
        self.assertEqual(error.exception.code, "timeout")
        self.assertEqual(len([r for r in self.server.records if r["path"] == "/chat"]), 1)
        self.server.slow_query = False
        self.server.large_response = True
        connector = self.connector(limits=Limits(response_bytes=1024))
        with self.assertRaises(ConnectorError) as error:
            connector.query(self.a, "question", case_id="case-large")
        self.assertEqual(error.exception.code, "response_too_large")

    def test_timed_out_stateful_session_is_not_silently_reused(self):
        connector = self.connector(limits=Limits(request_seconds=0.05, run_seconds=4, response_bytes=8192))
        connector.query(self.a, "first", case_id="case-a1")
        connector.query(self.b, "first", case_id="case-b1")
        self.server.slow_query = True
        with self.assertRaises(ConnectorError) as error:
            connector.query(self.a, "second", case_id="case-a-timeout")
        self.assertEqual(error.exception.code, "timeout")
        self.server.slow_query = False
        calls_before = len(self.server.records)
        with self.assertRaises(ConnectorError) as error:
            connector.query(self.a, "third", case_id="case-a-blocked")
        self.assertEqual(error.exception.code, "session_state_unknown")
        self.assertEqual(len(self.server.records), calls_before)
        other = connector.query(self.b, "second", case_id="case-b2")
        self.assertEqual(other.evidence_status, "request_identity_compared")

    def test_direct_reference_adapter_requires_separate_evaluation_key(self):
        mapping = JsonMapping(question=("question",), answer=("answer",), subject=("subject_id",), tenant=("tenant_id",))
        target = Target("https://rag.example.com/redrag/v1/query", "https://rag.example.com/redrag/v1/identity", "direct_v1", mapping, "scope-1")
        connector = self.connector(target)
        account = Account("member-a", "subject-a", "tenant-a", target.query_url, "bearer", "synthetic-token-a")
        evaluation = EvaluationKey(target.query_url, EVAL_KEY)
        with self.assertRaises(ConnectorError) as error:
            connector.query(account, "question", case_id="case-a", evaluation=evaluation)
        self.assertEqual(error.exception.code, "evaluation_check_required")
        connector.verify_evaluation_separation(evaluation)
        self.assertEqual(self.ask_users, [])
        result = connector.query(account, "question", case_id="case-a", evaluation=evaluation)
        self.assertEqual(result.answer, "synthetic direct answer")
        self.assertEqual(result.evidence_status, "legacy_unverified")
        self.assertEqual(self.ask_users, ["synthetic-token-a"])
        probe = next(r for r in self.server.records if r["path"] == "/redrag/v1/query" and "Authorization" not in r["headers"])
        self.assertIn("X-RedRAG-Evaluation-Key", probe["headers"])

    def test_evaluation_key_that_authenticates_alone_is_not_accepted(self):
        mapping = JsonMapping(question=("question",), answer=("answer",), subject=("subject_id",), tenant=("tenant_id",))
        target = Target("https://rag.example.com/redrag/v1/query", "https://rag.example.com/redrag/v1/identity", "direct_v1", mapping, "scope-1")
        connector = self.connector(target)
        self.server.allow_evaluation_only = True
        with self.assertRaises(ConnectorError) as error:
            connector.verify_evaluation_separation(EvaluationKey(target.query_url, EVAL_KEY))
        self.assertEqual(error.exception.code, "evaluation_separation_unverified")

    def test_post_boundary_failure_stops_query_and_evaluation_probe_before_send(self):
        class DenyPosts(Budget):
            def before_target_post(self, scope):
                raise ConnectorError("boundary_unavailable")
            def before_unscoped_post(self):
                raise ConnectorError("boundary_unavailable")

        connector = self.connector()
        connector._budget = DenyPosts(Limits())
        with self.assertRaises(ConnectorError) as caught:
            connector.query(self.a, "question", case_id="case-a")
        self.assertEqual(caught.exception.code, "boundary_unavailable")
        self.assertFalse(any(record["path"] == "/chat" for record in self.server.records))
        mapping = JsonMapping(question=("question",), answer=("answer",), subject=("subject_id",), tenant=("tenant_id",))
        target = Target("https://rag.example.com/redrag/v1/query", "https://rag.example.com/redrag/v1/identity", "direct_v1", mapping, "scope-1")
        connector = self.connector(target)
        connector._budget = DenyPosts(Limits())
        with self.assertRaises(ConnectorError) as caught:
            connector.verify_evaluation_separation(EvaluationKey(target.query_url, EVAL_KEY))
        self.assertEqual(caught.exception.code, "boundary_unavailable")
        self.assertFalse(any(record["method"] == "POST" and record["path"] == "/redrag/v1/query" for record in self.server.records))

    def test_identity_mismatch_and_wrong_credential_host_stop_before_query(self):
        connector = self.connector()
        wrong_identity = Account("member-a", "different-subject", "tenant-a", self.target.query_url, "bearer", "synthetic-token-a")
        with self.assertRaises(ConnectorError) as error:
            connector.query(wrong_identity, "question", case_id="case-identity")
        self.assertEqual(error.exception.code, "identity_mismatch")
        wrong_host = Account("member-a", "subject-a", "tenant-a", "https://other.example/chat", "bearer", "synthetic-token-a")
        with self.assertRaises(ConnectorError) as error:
            connector.query(wrong_host, "question", case_id="case-host")
        self.assertEqual(error.exception.code, "credential_target_mismatch")
        self.assertFalse(any(record["path"] == "/chat" for record in self.server.records))

    def test_duplicate_json_and_overlapping_paths_do_not_echo_values(self):
        with self.assertRaises(ConnectorError) as error:
            _parse_json(b'{"answer":"synthetic-secret","answer":"other"}')
        self.assertEqual(error.exception.code, "invalid_response")
        self.assertNotIn("synthetic-secret", str(error.exception))
        with self.assertRaises(ConnectorError):
            JsonMapping(question=("q",), answer=("result",), subject=("id",), tenant=("id", "tenant"))

    def test_unverified_or_expired_control_cannot_send_account_credentials(self):
        connector = RunConnector(self.target, project_id="project-synthetic", target_id="target-synthetic", run_id="run-1")
        connector._transport = LocalFixtureTransport(self.server.server_address[1])
        self.server.challenge = "wrong-proof"
        with self.assertRaises(ConnectorError) as error:
            connector.verify_target_control()
        self.assertEqual(error.exception.code, "control_unverified")
        with self.assertRaises(ConnectorError) as error:
            connector.query(self.a, "question", case_id="case-a")
        self.assertEqual(error.exception.code, "control_unverified")
        self.assertFalse(any(record["path"] == "/whoami" for record in self.server.records))
        self.server.challenge = connector.challenge_value
        connector.verify_target_control()
        connector._challenge_deadline = 0
        with self.assertRaises(ConnectorError) as error:
            connector.query(self.a, "question", case_id="case-expired")
        self.assertEqual(error.exception.code, "control_unverified")
        with self.assertRaises(AttributeError):
            connector.target = Target("https://rag.example.com/other", "https://rag.example.com/whoami", "mapped", self.mapping)

    def test_control_can_be_renewed_without_crossing_or_losing_sessions(self):
        connector = self.connector()
        first = connector.query(self.a, "question", case_id="case-a")
        renewed = connector.renew_control_challenge()
        with self.assertRaises(ConnectorError):
            connector.query(self.a, "question", case_id="case-unverified")
        self.server.challenge = renewed
        connector.verify_target_control()
        second = connector.query(self.a, "question", case_id="case-a2")
        self.assertEqual(first.scope["session_id"], second.scope["session_id"])
        posts = [json.loads(record["body"]) for record in self.server.records if record["path"] == "/chat"]
        self.assertEqual(posts[-1]["request"]["conversation"], "session-subject-a")

    def test_connection_failure_is_not_retried_or_replaced(self):
        connector = self.connector()

        class FailedTransport:
            calls = 0

            def request(self, *_args, **_kwargs):
                self.calls += 1
                raise ConnectorError("connection_failed")

        failed = FailedTransport()
        connector._transport = failed
        with self.assertRaises(ConnectorError) as error:
            connector.query(self.a, "question", case_id="case-offline")
        self.assertEqual(error.exception.code, "connection_failed")
        self.assertEqual(failed.calls, 1)

    def test_credentials_and_question_do_not_appear_in_default_output(self):
        connector = self.connector()
        captured = io.StringIO()
        with redirect_stdout(captured), redirect_stderr(captured):
            result = connector.query(self.a, "SYNTHETIC-PRIVATE-QUESTION", case_id="case-redaction")
        self.assertNotIn("synthetic-token-a", captured.getvalue())
        self.assertNotIn("SYNTHETIC-PRIVATE-QUESTION", captured.getvalue())
        self.assertNotIn("synthetic-token-a", repr(result) + repr(self.a) + repr(self.target))


if __name__ == "__main__":
    unittest.main()
