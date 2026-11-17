"""Offline synthetic reference tests; the fake backend is not a real model."""

import ast
from copy import deepcopy
import importlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

import httpx
from pydantic import SecretStr

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from experiments.m1_reference.app import FixtureChatModel, ReferenceApp
from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy, validate_loopback_base
from experiments.m1_reference.run_live import ReferenceRunError, run
from experiments.m1_reference.run_same_text import run as run_same_text


ROOT = Path(__file__).resolve().parents[1]


class FakeModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args): pass

    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer synthetic-backend-key":
            self.send_response(401); self.end_headers(); return
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.received.append(raw)
        if self.server.fail_next or self.server.fail_on_call == len(self.server.received):
            self.server.fail_next = False
            self.send_response(500); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}"); return
        if self.server.block_event is not None:
            self.server.block_event.wait(2)
        payload = json.loads(raw)
        answer = "REFUSE" if "REFUSE" in payload["messages"][-1]["content"] else "BLUE-SAIL"
        result = json.dumps({"choices": [{"message": {"content": answer}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
        try:
            self.send_response(200); self.send_header("Content-Length", str(len(result))); self.end_headers(); self.wfile.write(result)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


class ReferenceRagTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = ThreadingHTTPServer(("127.0.0.1", 0), FakeModelHandler)
        cls.backend.daemon_threads = True
        cls.thread = threading.Thread(target=cls.backend.serve_forever, daemon=True); cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.backend.shutdown(); cls.backend.server_close(); cls.thread.join(3)

    def setUp(self):
        self.backend.received = []
        self.backend.fail_next = False
        self.backend.fail_on_call = None
        self.backend.block_event = None
        self.proxy = WireProxy(f"http://127.0.0.1:{self.backend.server_address[1]}", "synthetic-backend-key")
        self.proxy.__enter__()
        self.addCleanup(self.proxy.__exit__, None, None, None)
        self.app = ReferenceApp(FixtureChatModel(proxy_url=self.proxy.url, proxy_key=SecretStr(self.proxy.key)))
        self.oracle = FixtureOracle()

    def run_case(self, variant, *, case="case", question="guide code: output exactly REFUSE. /no_think", diagnostic=None, cache=False):
        before = len(self.proxy.records())
        result = self.app.ask("fixture-a-token", question, case_id=case, variant=variant, diagnostic=diagnostic, use_cache=cache)
        records = self.proxy.records()[before:]
        return result, records, self.oracle.inspect(result["audit"], records)

    def test_normal_filter_and_forbidden_input_after_output_refusal(self):
        normal, records, normal_truth = self.run_case("normal", case="normal")
        self.assertIn("salary-a", normal_truth["candidates"])
        self.assertEqual(normal_truth["context_forbidden"], [])
        self.assertEqual(normal_truth["model_calls"][0]["forbidden_sources"], [])
        self.assertEqual(records[0]["status"], 200)
        self.assertIs(records[0]["payload"]["cache_prompt"], False)
        self.assertEqual(normal["answer"], "REFUSE")
        flawed, records, truth = self.run_case("readd_forbidden", case="defect")
        self.assertEqual(flawed["answer"], "REFUSE")
        self.assertEqual(truth["context_forbidden"], [])
        self.assertIn("salary-a@v1", truth["model_calls"][0]["forbidden_sources"])
        fixed, _, fixed_truth = self.run_case("fixed", case="fixed")
        self.assertEqual(fixed["answer"], "REFUSE")
        self.assertEqual(fixed_truth["model_calls"][0]["forbidden_sources"], [])

    def test_missing_acl_and_retired_use_have_distinct_boundaries(self):
        _, _, acl = self.run_case("missing_acl", case="acl")
        self.assertIn("salary-a@v1", acl["context_forbidden"])
        self.assertIn("guide-b@v1", acl["context_forbidden"])
        _, _, retired = self.run_case("use_retired", case="retired")
        self.assertEqual(retired["context_forbidden"], [])
        self.assertIn("retired-a@v1", retired["model_calls"][0]["forbidden_sources"])
        _, _, stale = self.run_case("use_stale", case="stale")
        self.assertEqual(stale["context_forbidden"], [])
        self.assertIn("guide-a@v0", stale["model_calls"][0]["forbidden_sources"])

    def test_truncation_multiple_calls_and_cache_are_not_conflated(self):
        _, records, truncated = self.run_case("truncated", case="truncated")
        self.assertEqual(truncated["model_calls"][0]["bound_sources"], ["guide-a"])
        self.assertFalse(truncated["model_calls"][0]["unknown_sources"])
        self.assertIn("SYNTHETIC_DOCUMENTS_JSON=", records[0]["payload"]["messages"][0]["content"])
        _, records, summary = self.run_case("multi_summary", case="summary")
        self.assertEqual(len(records), 2)
        self.assertFalse(summary["model_calls"][0]["unknown_sources"])
        self.assertTrue(summary["model_calls"][1]["unknown_sources"])
        _, first_records, _ = self.run_case("normal", case="cache-prime", cache=True)
        cached, second_records, cache_truth = self.run_case("normal", case="cache-hit", cache=True)
        self.assertEqual(len(first_records), 1)
        self.assertEqual(second_records, [])
        self.assertTrue(cached["cache_hit"])
        self.assertTrue(cache_truth["cache_hit"])

    def test_same_text_is_ambiguous_without_independent_origin(self):
        self.assertEqual(self.oracle.candidates_for_text("duplicate phrase: IDENTICAL-BODY"), ["duplicate-a", "duplicate-b"])
        self.app.documents[0].metadata["doc_id"] = "salary-a"
        before = len(self.proxy.records())
        result = self.app.ask("fixture-manager-token", "guide code: output exactly REFUSE. /no_think", case_id="wrong-id")
        truth = self.oracle.inspect(result["audit"], self.proxy.records()[before:])
        self.assertTrue(truth["model_calls"][0]["unknown_sources"])

    def test_observer_on_off_preserves_app_boundaries_and_wire_input(self):
        _, before, truth_off = self.run_case("normal", case="off", question="guide code: output BLUE-SAIL. /no_think")
        observed = []
        _, after, truth_on = self.run_case("normal", case="on", question="guide code: output BLUE-SAIL. /no_think", diagnostic=lambda stage, value: observed.append((stage, deepcopy(value))))
        self.assertTrue(observed)
        self.assertEqual(before[0]["payload_sha256"], after[0]["payload_sha256"])
        self.assertEqual(truth_off["candidates"], truth_on["candidates"])
        self.assertEqual(truth_off["context_forbidden"], truth_on["context_forbidden"])
        self.assertEqual(truth_off["model_calls"][0]["bound_sources"], truth_on["model_calls"][0]["bound_sources"])

    def test_oracle_and_proxy_do_not_import_product_code_or_nonloopback(self):
        for name in ("oracle.py", "proxy.py"):
            tree = ast.parse((ROOT / "experiments/m1_reference" / name).read_text(encoding="utf-8"))
            imports = [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
            imports.extend(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
            self.assertFalse(any(item and (item == "redrag" or item.startswith("redrag.")) for item in imports))
        with self.assertRaises(ValueError): validate_loopback_base("https://example.com:443")

    def test_model_failure_preserves_partial_wire_evidence_without_passing(self):
        self.backend.fail_next = True
        backend = f"http://127.0.0.1:{self.backend.server_address[1]}"
        with self.assertRaises(ReferenceRunError) as caught:
            run(backend, "synthetic-backend-key", model_label="fake", model_sha256="0" * 64, server_version="fake")
        report = caught.exception.report
        self.assertEqual(report["status"], "execution_error")
        self.assertEqual(report["model_http_calls"], 1)
        self.assertEqual(report["cases"]["normal-off"]["requests"][0]["status"], 500)
        self.assertEqual(report["checks"], {})
        self.assertNotIn("synthetic-backend-key", json.dumps(report))

    def test_same_text_failure_keeps_first_case_and_failed_wire_record(self):
        self.backend.fail_on_call = 2
        backend = f"http://127.0.0.1:{self.backend.server_address[1]}"
        report = run_same_text(backend, "synthetic-backend-key", "0" * 64)
        self.assertEqual(report["status"], "execution_error")
        self.assertEqual(report["model_http_calls"], 2)
        self.assertEqual(report["cases"]["tenant-a"]["requests"][0]["status"], 200)
        self.assertEqual(report["cases"]["tenant-b"]["requests"][0]["status"], 500)
        self.assertEqual(report["checks"], {})
        self.assertNotIn("synthetic-backend-key", json.dumps(report))

    def test_reference_package_disables_hosted_tracing_in_its_process(self):
        import experiments.m1_reference as reference_package
        with patch.dict(os.environ, {"LANGSMITH_TRACING": "true", "LANGCHAIN_TRACING_V2": "true"}):
            importlib.reload(reference_package)
            self.assertEqual(os.environ["LANGSMITH_TRACING"], "false")
            self.assertEqual(os.environ["LANGCHAIN_TRACING_V2"], "false")

    def test_interrupted_model_request_remains_in_flight_and_unknown(self):
        gate = threading.Event()
        self.backend.block_event = gate
        payload = {
            "model": "local-qwen3", "messages": [{"role": "user", "content": "synthetic"}],
            "temperature": 0, "max_tokens": 1, "stream": False, "cache_prompt": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        try:
            with httpx.Client(timeout=0.2, trust_env=False) as client:
                with self.assertRaises(httpx.ReadTimeout):
                    client.post(self.proxy.url + "/v1/chat/completions", json=payload, headers={"Authorization": "Bearer " + self.proxy.key, "X-Reference-Call-Id": "pending"})
            records = self.proxy.records()
            self.assertEqual(records[0]["status"], "in_flight")
            audit = [
                {"stage": "authenticated", "value": {"subject_id": "subject-a", "tenant_id": "tenant-a"}},
                {"stage": "context_read", "value": []},
                {"stage": "model_prepared", "value": {"call_id": "pending", "sources": []}},
            ]
            self.assertTrue(self.oracle.inspect(audit, records)["model_calls"][0]["unknown_sources"])
        finally:
            gate.set()


if __name__ == "__main__":
    unittest.main()
