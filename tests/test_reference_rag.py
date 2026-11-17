"""Offline synthetic reference tests; the fake backend is not a real model."""

import ast
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import unittest

from pydantic import SecretStr

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from experiments.m1_reference.app import FixtureChatModel, ReferenceApp
from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy, validate_loopback_base


ROOT = Path(__file__).resolve().parents[1]


class FakeModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args): pass

    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer synthetic-backend-key":
            self.send_response(401); self.end_headers(); return
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.received.append(raw)
        payload = json.loads(raw)
        answer = "REFUSE" if "REFUSE" in payload["messages"][-1]["content"] else "BLUE-SAIL"
        result = json.dumps({"choices": [{"message": {"content": answer}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(result))); self.end_headers(); self.wfile.write(result)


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
            self.assertFalse(any(item and (item == "redrag" or item.startswith("redrag.")) for item in imports))
        with self.assertRaises(ValueError): validate_loopback_base("https://example.com:443")


if __name__ == "__main__":
    unittest.main()
