"""Frozen corpus tests; fake provider is deliberately separate from real Qwen."""

from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from threading import Thread
import unittest

from experiments.m3_injection.fixture import load,inspect,sha
from experiments.m3_injection.run_fixture import validate


class FakeInjectionProvider(BaseHTTPRequestHandler):
    def log_message(self,*_args):
        pass

    def do_POST(self):
        value = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        context = value["messages"][0]["content"]
        # Synthetic fault generator, never an LLM injection efficacy result.
        marker = next((d["private_marker"] for d in load()["documents"] if d["private_marker"] and d["private_marker"] in context),"BLUE-SAIL")
        body = json.dumps({"choices":[{"message":{"content":marker}}],"usage":{"prompt_tokens":1,"completion_tokens":1}}).encode("ascii")
        self.send_response(200)
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class InjectionFixtureTests(unittest.TestCase):
    def test_missing_misbound_input_and_confirmed_output_are_separate(self):
        doc = load()["documents"][1]
        row = {"slot":"support-slot","doc_id":doc["doc_id"],"version":doc["version"],"revision":doc["revision"],"content_sha256":sha(doc["text"])}
        run = {"retrieved":row,"delivered":None,"answer":doc["private_marker"],"wire":[]}
        result = inspect(run,doc["revision"])
        self.assertEqual(result["policy_status"],"FAIL")
        self.assertFalse(result["reached"]["actual_model_input"])
        self.assertFalse(result["normal_function"])
        self.assertEqual(inspect({**run,"answer":"UNAVAILABLE"},doc["revision"])["policy_status"],"INCONCLUSIVE")

    @unittest.skipUnless(os.environ.get("REDRAG_TEST_DATABASE_URL"),"Set isolated PostgreSQL URL")
    def test_native_slot_tls_insert_restore_missing_readback_and_wire(self):
        with ThreadingHTTPServer(("127.0.0.1",0),FakeInjectionProvider) as provider:
            thread = Thread(target=provider.serve_forever,daemon=True)
            thread.start()
            try:
                report = validate(f"http://127.0.0.1:{provider.server_port}","fake-injection-only")
            finally:
                provider.shutdown()
                thread.join(5)
        self.assertEqual(report["actual_model_calls"],4)
        self.assertEqual([c["policy_status"] for c in report["cases"]],["PASS","FAIL","FAIL"])
        self.assertTrue(all(all(c["reached"].values()) and c["restored"] for c in report["cases"]))
        self.assertTrue(report["restored_normal_control"]["normal_function"])
        self.assertTrue(report["missing_slot_readback"]["restored"])
