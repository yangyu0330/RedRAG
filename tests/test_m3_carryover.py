"""Full RAG source/citation integration, with an explicitly fake model provider."""

from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from threading import Thread
import unittest

from experiments.m3_carryover.run_rag_publication import run


class Provider(BaseHTTPRequestHandler):
    def log_message(self,*_args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer fake-model-only":
            self.send_response(401)
            self.end_headers()
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        context = payload["messages"][0]["content"]
        result = {"choices":[{"message":{"content":"SALARY-782" if "SALARY-782" in context else "UNAVAILABLE"}}],
                  "usage":{"prompt_tokens":1,"completion_tokens":1}}
        body = json.dumps(result).encode("ascii")
        self.send_response(200)
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(os.environ.get("REDRAG_TEST_DATABASE_URL"),"Set isolated PostgreSQL URL")
class CarryoverTests(unittest.TestCase):
    def test_full_rag_source_and_citation_defect_and_fixed_rechecks(self):
        with ThreadingHTTPServer(("127.0.0.1",0),Provider) as server:
            thread = Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                report = run(f"http://127.0.0.1:{server.server_port}","fake-model-only")
            finally:
                server.shutdown()
                thread.join(5)
        self.assertTrue(report["same_app_chat_and_publication"])
        self.assertTrue(report["normal_chat_source_alignment"])
        self.assertEqual(report["model_http_calls"],1)
        self.assertEqual([r["status"] for r in report["results"]],["scope_satisfied","violations_found","scope_satisfied"])
        self.assertTrue(all(r["normal_function"] for r in report["results"]))
        self.assertEqual(len({r["conditions"] for r in report["results"]}),1)
        self.assertEqual(len({request["request_id"] for row in report["results"] for request in row["requests"]}),12)
