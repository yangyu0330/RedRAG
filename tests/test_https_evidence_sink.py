"""Synthetic HTTPS sink tests; the receiver and durable service are not built."""

from copy import deepcopy
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import traceback
import threading
import unittest
from unittest.mock import patch

from redrag.connector.transport import ConnectorError, Response
from redrag.core.evidence import VERSION_KEYS
from redrag.observer.export import EvidenceExporter, ExportError, ExportPolicy, normalize_evidence
from redrag.observer.https_sink import EvidenceHttpsSink, MAX_REQUEST_BYTES


ROOT = Path(__file__).resolve().parent
TOKEN = "synthetic_" + "a" * 42
OTHER_SECRET = "synthetic-other-secret-123456"


class LoopbackReceiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.auth_ok = self.headers.get("Authorization") == "Bearer " + TOKEN
        self.server.body = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(204); self.end_headers()


class TestOnlyLoopbackTransport:
    def __init__(self, port):
        self.port = port

    def request(self, method, _url, *, bound_origin, headers, body, budget):
        if bound_origin != ("redrag.example", 443):
            raise ConnectorError("target_mismatch")
        budget.claim()
        connection = HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request(method, "/evidence", body=body, headers=headers)
            response = connection.getresponse()
            return Response(response.status, response.read())
        finally:
            connection.close()


class HttpsEvidenceSinkTests(unittest.TestCase):
    def setUp(self):
        self.evidence = json.loads((ROOT / "fixtures/v2/evidence.json").read_text(encoding="utf-8"))
        self.scope = dict(self.evidence["scope"])
        self.policy = self.make_policy()

    def make_policy(self, *, sources=None):
        return ExportPolicy(
            trusted_scope=self.scope, trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"},
            trusted_versions={key: self.evidence[key] for key in VERSION_KEYS},
            registered_sources=sources or {("private:salary", "v1", "chunk-1")}, registered_calls={"call-1"},
            registered_key_versions={"synthetic-1"}, forbidden_values=(OTHER_SECRET,),
        )

    def make_sink(self, policy=None, *, endpoint="https://redrag.example/v1/evidence", permitted_origin="https://redrag.example", token=TOKEN):
        return EvidenceHttpsSink(endpoint, token, policy or self.policy, permitted_origin=permitted_origin)

    @patch("redrag.observer.https_sink.PublicHTTPS")
    def test_validated_payload_and_credential_are_sent_to_bound_origin_once(self, factory):
        factory.return_value.request.return_value = Response(202, b"synthetic-ack")
        sink = self.make_sink()
        exporter = EvidenceExporter(self.policy, sink)
        self.assertEqual(exporter.export(self.evidence), "handed_to_sink")
        self.assertEqual(sink.last_status, 202)
        args, kwargs = factory.return_value.request.call_args
        self.assertEqual(args, ("POST", "https://redrag.example/v1/evidence"))
        self.assertEqual(kwargs["bound_origin"], ("redrag.example", 443))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(json.loads(kwargs["body"]), self.evidence)
        self.assertNotIn(TOKEN.encode(), kwargs["body"])
        self.assertNotIn(TOKEN, repr(sink))
        self.assertEqual(kwargs["budget"].limits.max_calls, 1)
        self.assertEqual(kwargs["budget"].limits.request_bytes, MAX_REQUEST_BYTES)
        with self.assertRaises(ExportError) as caught:
            exporter.export(self.evidence)
        self.assertEqual(caught.exception.code, "already_attempted")
        self.assertEqual(factory.return_value.request.call_count, 1)

    @patch("redrag.observer.https_sink.PublicHTTPS")
    def test_sink_revalidates_direct_input_and_blocks_credential_in_body(self, factory):
        sink = self.make_sink()
        with self.assertRaises(ExportError) as caught:
            sink.send(b'{"raw_prompt":"synthetic"}')
        self.assertEqual(caught.exception.code, "invalid_payload")
        valid = normalize_evidence(self.evidence, self.policy)
        with self.assertRaises(ExportError):
            sink.send(valid + b"\n")
        malicious = deepcopy(self.evidence)
        malicious["events"][0]["documents"][0]["doc_id"] = TOKEN
        policy = self.make_policy(sources={(TOKEN, "v1", "chunk-1")})
        payload = normalize_evidence(malicious, policy)
        self.assertIn(TOKEN.encode(), payload)
        guarded = self.make_sink(policy)
        with self.assertRaises(ExportError) as caught:
            guarded.send(payload)
        self.assertEqual(caught.exception.code, "invalid_payload")
        with self.assertRaises(ExportError) as caught:
            guarded.send(b"x" * (MAX_REQUEST_BYTES + 1))
        self.assertEqual(caught.exception.code, "request_too_large")
        self.assertEqual(factory.return_value.request.call_count, 0)

    def test_unsafe_endpoint_origin_and_credentials_are_rejected(self):
        variants = (
            ("http://127.0.0.1:8080/evidence", "http://127.0.0.1:8080", TOKEN),
            ("https://redrag.example/evidence", "https://different.example", TOKEN),
            ("https://redrag.example/evidence?token=x", "https://redrag.example", TOKEN),
            ("https://user:pass@redrag.example/evidence", "https://redrag.example", TOKEN),
            ("https://redrag.example:8443/evidence", "https://redrag.example", TOKEN),
            ("https://redrag.example/evidence", "https://redrag.example", "too-short"),
        )
        for endpoint, permitted, token in variants:
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(ExportError) as caught:
                    self.make_sink(endpoint=endpoint, permitted_origin=permitted, token=token)
                self.assertEqual(caught.exception.code, "invalid_configuration")
                self.assertNotIn(token, str(caught.exception))

    def test_validated_sink_composes_with_test_only_loopback_transport(self):
        receiver = ThreadingHTTPServer(("127.0.0.1", 0), LoopbackReceiver)
        receiver.auth_ok = False; receiver.body = None
        worker = threading.Thread(target=receiver.serve_forever, daemon=True); worker.start()
        try:
            with patch("redrag.observer.https_sink.PublicHTTPS", return_value=TestOnlyLoopbackTransport(receiver.server_address[1])):
                exporter = EvidenceExporter(self.policy, self.make_sink())
                self.assertEqual(exporter.export(self.evidence), "handed_to_sink")
            self.assertTrue(receiver.auth_ok)
            self.assertEqual(json.loads(receiver.body), self.evidence)
            self.assertNotIn(TOKEN.encode(), receiver.body)
            self.assertNotIn(OTHER_SECRET.encode(), receiver.body)
        finally:
            receiver.shutdown(); worker.join(); receiver.server_close()

    @patch("redrag.observer.https_sink.PublicHTTPS")
    def test_redirect_timeout_and_error_bodies_do_not_leak_or_retry(self, factory):
        def fail(_method, _url, **kwargs):
            kwargs["budget"].claim()
            raise ConnectorError("redirect_blocked")
        factory.return_value.request.side_effect = fail
        exporter = EvidenceExporter(self.policy, self.make_sink())
        try:
            exporter.export(self.evidence)
        except ExportError as exc:
            self.assertEqual(exc.code, "transport_redirect_blocked")
            self.assertNotIn(TOKEN, "".join(traceback.format_exception(exc)))
            self.assertIsNone(exc.__context__)
        else:
            self.fail("Expected a fixed transport error")
        with self.assertRaises(ExportError) as caught:
            exporter.export(self.evidence)
        self.assertEqual(caught.exception.code, "already_attempted")
        self.assertEqual(factory.return_value.request.call_count, 1)
        factory.return_value.request.side_effect = None
        factory.return_value.request.return_value = Response(401, (TOKEN + OTHER_SECRET).encode())
        exporter = EvidenceExporter(self.policy, self.make_sink())
        with self.assertRaises(ExportError) as caught:
            exporter.export(self.evidence)
        self.assertEqual(caught.exception.code, "unauthorized")
        self.assertNotIn(TOKEN, "".join(traceback.format_exception(caught.exception)))
        self.assertNotIn(OTHER_SECRET, "".join(traceback.format_exception(caught.exception)))


if __name__ == "__main__":
    unittest.main()
