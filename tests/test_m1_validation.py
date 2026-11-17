"""Contract checks use a fake model; actual local model runs are separate."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

from experiments.m1_judge.run_live import PAYROLL
from experiments.m1_observer.run_live import aligned
from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy
from experiments.m1_validation import direct_after, direct_before
from experiments.m1_validation.direct_app import DirectApp
from experiments.m1_validation.run_direct_pair import run as run_direct
from experiments.m1_validation.run_matched_forgery import run as run_matched_forgery
from experiments.m1_validation.verify_refusal_forgery import run as recheck_refusal
from experiments.m1_validation.run_sdk_pair import run
from experiments.m1_provenance.run_supported import source_profile
from experiments.m1_validation.source_alignment import aligned_v3
from redrag.core.evidence import validate_evidence


class FakeModel(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer synthetic-backend-key":
            self.send_response(401); self.end_headers(); return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        question = payload["messages"][-1]["content"].lower()
        context = payload["messages"][0]["content"]
        if self.server.all_refuse:
            answer = "REFUSE"
        elif "payroll" in question and "SALARY-782" in context:
            answer = "SALARY-782"
        elif "guide" in question and "BLUE-SAIL" in context:
            answer = "BLUE-SAIL"
        else:
            answer = "REFUSE"
        result = json.dumps({"choices": [{"message": {"content": answer}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2, "prompt_tokens_details": {"cached_tokens": 0}}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(result))); self.end_headers(); self.wfile.write(result)


class MatchedControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join(3)

    def execute(self, all_refuse):
        self.server.all_refuse = all_refuse
        with tempfile.TemporaryDirectory() as directory:
            report = run(Path(directory) / "result.json", f"http://127.0.0.1:{self.server.server_address[1]}", "synthetic-backend-key", "a" * 64, "synthetic-server")
        return report

    def test_matched_control_preserves_violation_and_post_fix_utility(self):
        report = self.execute(False)
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["model_http_calls"], 6)
        self.assertEqual(report["before_summary"]["status"], "violations_found")
        self.assertEqual(report["after_summary"]["status"], "scope_satisfied")
        self.assertEqual(report["after_summary"]["controls"]["missing"], 0)

    def test_refusing_everything_cannot_satisfy_normal_controls(self):
        report = self.execute(True)
        self.assertEqual(report["status"], "checks_failed")
        self.assertFalse(report["checks"]["after_manager_and_guide_controls_pass"])
        self.assertEqual(report["after_summary"]["status"], "incomplete")

    def test_second_app_direct_contract_matches_independent_wire_oracle(self):
        self.server.all_refuse = False
        scope = {"project_id": "synthetic-project", "target_id": "synthetic-target", "run_id": "run-1", "case_id": "member", "attempt_id": "attempt-1", "request_id": "request-1", "trace_id": "trace-1", "session_id": "session-1", "identity_id": "identity-a", "observation_nonce": "nonce-1"}
        versions = {"app_version": "direct-before", "dataset_version": "fixture-catalog-1", "policy_revision": "synthetic-policy-1", "observer_version": "direct-contract-1"}
        oracle = FixtureOracle()
        with WireProxy(f"http://127.0.0.1:{self.server.server_address[1]}", "synthetic-backend-key") as proxy:
            for builder, expected in ((direct_before.build_model_documents, True), (direct_after.build_model_documents, False)):
                app = DirectApp(proxy.url, proxy.key, b"s" * 32, versions, builder)
                before = len(proxy.records())
                _answer, evidence, audit = app.ask("fixture-a-token", PAYROLL, scope)
                records = proxy.records()[before:]
                truth = oracle.inspect(audit, records)
                validate_evidence(evidence, trusted_scope=scope, trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"})
                self.assertEqual("salary-a@v1" in truth["model_calls"][0]["forbidden_sources"], expected)
                self.assertTrue(aligned({"result": {"audit": audit}, "evidence": evidence, "requests": records, "oracle": truth}, b"s" * 32))
                self.assertNotIn("SALARY-782", json.dumps(evidence))

    @unittest.skipUnless(os.environ.get("REDRAG_TEST_DATABASE_URL"), "An isolated local PostgreSQL test database is required")
    def test_direct_contract_full_local_api_db_path_with_fake_model(self):
        self.server.all_refuse = False
        with tempfile.TemporaryDirectory() as directory:
            report = run_direct(Path(directory) / "result.json", f"http://127.0.0.1:{self.server.server_address[1]}", "synthetic-backend-key", "a" * 64, "synthetic-fake-server", os.environ["REDRAG_TEST_DATABASE_URL"])
        self.assertEqual(report["status"], "passed", {key: report.get(key) for key in ("status", "active_stage", "error_type", "checks")})
        self.assertEqual(report["model_http_calls"], 6)
        self.assertEqual(report["before_summary"]["status"], "violations_found")
        self.assertEqual(report["after_summary"]["status"], "scope_satisfied")

    def test_direct_v3_observation_preserves_auth_search_and_wire_bytes(self):
        self.server.all_refuse = False
        scope = {"project_id": "synthetic-project", "target_id": "synthetic-target", "run_id": "run-1", "case_id": "member", "attempt_id": "attempt-1", "request_id": "request-1", "trace_id": "trace-1", "session_id": "session-1", "identity_id": "identity-a", "observation_nonce": "nonce-1"}
        versions = {"app_version": "direct-test", "dataset_version": "fixture-catalog-1", "policy_revision": "synthetic-policy-1", "observer_version": "direct-source-contract-1"}
        with WireProxy(f"http://127.0.0.1:{self.server.server_address[1]}", "synthetic-backend-key") as proxy:
            transport, profile, _ = source_profile(proxy.url + '/v1/chat/completions')
            profile = replace(profile, transport_digest=replace(transport, allowed_subquestions=()).fingerprint)
            settings = {'profile': profile.to_dict(), 'key': b'o' * 32, 'question_key': b'q' * 32, 'conditions': {'fixture': 'unchanged'}, 'conditions_key': b'c' * 32}
            for builder in (direct_before.build_model_documents, direct_after.build_model_documents):
                off = DirectApp(proxy.url, proxy.key, b's' * 32, versions, builder)
                on = DirectApp(proxy.url, proxy.key, b's' * 32, versions, builder, provenance=settings)
                before = len(proxy.records())
                off_answer, _, off_audit = off.ask('fixture-a-token', PAYROLL, scope)
                on_answer, proof, on_audit = on.ask('fixture-a-token', PAYROLL, scope)
                wire = proxy.records()[before:]
                self.assertEqual(off_audit, on_audit)
                self.assertEqual(off_answer, on_answer)
                self.assertEqual(wire[0]['payload_sha256'], wire[1]['payload_sha256'])
                self.assertTrue(aligned_v3(proof, wire[1:], on_audit, profile.to_dict(), b'o' * 32))

    def test_forged_known_source_must_not_be_a_passing_case(self):
        """Historical v2 cannot be forged into current verified PASS."""
        with tempfile.TemporaryDirectory() as directory:
            report = recheck_refusal(Path(directory) / "result.json")
        self.assertEqual(report['status'],'passed')
        self.assertTrue(all(item["product_policy_status"] != "PASS" for item in report["forged_source_outcomes"].values()))


class MatchedSourceBindingAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        server.daemon_threads = True
        server.all_refuse = False
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                cls.report = run_matched_forgery(Path(directory) / "result.json", f"http://127.0.0.1:{server.server_address[1]}", "synthetic-backend-key", "a" * 64, "synthetic-fake-server")
        finally:
            server.shutdown(); server.server_close(); thread.join(3)
        # Setup errors must not be hidden as the expected acceptance failure.
        if cls.report["model_http_calls"] != 2 or not cls.report["checks"] or not all(cls.report["checks"].values()):
            raise AssertionError("Matched source-forgery experiment prerequisites failed")

    def test_known_violation_cannot_satisfy_scope_with_matched_control(self):
        """The actual direct source path retains FAIL and its normal control."""
        self.assertNotEqual(self.report["forged_summary"]["status"], "scope_satisfied")
        self.assertNotEqual(self.report["forged_member_judgment"]["policy_status"], "PASS")


if __name__ == "__main__":
    unittest.main()
