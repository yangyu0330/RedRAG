"""Synthetic privacy boundary tests; no deployed service is implied."""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import threading
import traceback
import unittest
from contextlib import redirect_stderr, redirect_stdout

from pydantic import SecretStr
from experiments.m1_reference.app import FixtureChatModel, ReferenceApp
from experiments.m1_reference.proxy import WireProxy
from redrag.core.evidence import SCOPE_KEYS, VERSION_KEYS
from redrag.observer.evidence import EvidenceSession, InputBinding, SourceRef
from redrag.observer.export import EvidenceExporter, ExportError, ExportPolicy, normalize_evidence
from redrag.observer.langchain import LangChainObservation


ROOT = Path(__file__).resolve().parent
AUTH = "SYNTHETIC-AUTH-SECRET-786214"
PROMPT = "SYNTHETIC-PROMPT-SECRET-841062"
DOCUMENT = "SYNTHETIC-DOCUMENT-SECRET-411795"
EXCEPTION = "SYNTHETIC-EXCEPTION-SECRET-119704"
ANSWER = "SYNTHETIC-ANSWER-SECRET-537208"
SECRETS = (AUTH, PROMPT, DOCUMENT, EXCEPTION, ANSWER)


class MemorySink:
    def __init__(self, fail=False):
        self.payloads = []
        self.fail = fail

    def send(self, payload):
        if self.fail:
            raise RuntimeError(EXCEPTION)
        self.payloads.append(payload)


class LoopbackHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.auth_ok = self.headers.get("Authorization") == "Bearer " + AUTH
        self.server.payload = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(204)
        self.end_headers()


class LoopbackSink:
    """Test-only transport; the public HTTPS sink is exercised separately."""

    def __init__(self, port):
        self.port = port

    def send(self, payload):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            connection.request("POST", "/evidence", body=payload, headers={"Authorization": "Bearer " + AUTH, "Content-Type": "application/json"})
            if connection.getresponse().status != 204:
                raise RuntimeError("synthetic transport error")
        finally:
            connection.close()


class FakeModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.auth_ok = self.headers.get("Authorization") == "Bearer " + AUTH
        self.server.payload = self.rfile.read(int(self.headers["Content-Length"]))
        result = json.dumps({"choices": [{"message": {"content": ANSWER}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(result))); self.end_headers(); self.wfile.write(result)


class EvidenceExportTests(unittest.TestCase):
    def setUp(self):
        self.evidence = json.loads((ROOT / "fixtures/v2/evidence.json").read_text(encoding="utf-8"))
        self.policy = self.make_policy()

    def make_policy(self, *, sources=None, calls=None, keys=None, markers=(), forbidden=SECRETS):
        return ExportPolicy(
            trusted_scope=dict(self.evidence["scope"]),
            trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"},
            trusted_versions={key: self.evidence[key] for key in VERSION_KEYS},
            registered_sources=sources if sources is not None else {("private:salary", "v1", "chunk-1")},
            registered_calls=calls if calls is not None else {"call-1"},
            registered_key_versions=keys if keys is not None else {"synthetic-1"},
            registered_markers=markers, forbidden_values=forbidden,
        )

    def rejected_without_send(self, evidence, policy=None):
        sink = MemorySink()
        with self.assertRaises(ExportError) as caught:
            EvidenceExporter(policy or self.policy, sink).export(evidence)
        self.assertEqual(sink.payloads, [])
        for secret in SECRETS:
            self.assertNotIn(secret, str(caught.exception))
        return caught.exception.code

    def test_valid_minimal_evidence_preserves_references_and_scope(self):
        sink = MemorySink()
        exporter = EvidenceExporter(self.policy, sink)
        self.assertEqual(exporter.export(self.evidence), "handed_to_sink")
        body = json.loads(sink.payloads[0])
        self.assertEqual(body, self.evidence)
        self.assertEqual(body["scope"]["observation_nonce"], "nonce-1")
        self.assertEqual(body["events"][0]["documents"][0]["doc_id"], "private:salary")
        self.assertEqual(body["events"][3]["request_fingerprint"]["key_version"], "synthetic-1")
        with self.assertRaises(ExportError) as caught:
            exporter.export(self.evidence)
        self.assertEqual(caught.exception.code, "already_attempted")
        self.assertEqual(len(sink.payloads), 1)

    def test_extra_fields_and_secrets_are_rejected_without_raw_fallback(self):
        variants = []
        item = deepcopy(self.evidence); item["headers"] = {"Authorization": AUTH}; variants.append(item)
        item = deepcopy(self.evidence); item["events"][3]["prompt"] = PROMPT; variants.append(item)
        item = deepcopy(self.evidence); item["events"][0]["documents"][0]["text"] = DOCUMENT; variants.append(item)
        item = deepcopy(self.evidence); item["events"][0]["documents"][0]["metadata"] = {"nested": {"private": AUTH}}; variants.append(item)
        item = deepcopy(self.evidence); item["exception"] = EXCEPTION; variants.append(item)
        item = deepcopy(self.evidence); item["unexpected"] = "not registered"; variants.append(item)
        for value in variants:
            with self.subTest(index=variants.index(value)):
                self.rejected_without_send(value)
        secret_as_id = deepcopy(self.evidence)
        secret_as_id["events"][0]["documents"][0]["doc_id"] = AUTH
        policy = self.make_policy(sources={(AUTH, "v1", "chunk-1")})
        self.assertEqual(self.rejected_without_send(secret_as_id, policy), "sensitive_value")

    def test_scope_identity_nonce_versions_and_registries_are_bound(self):
        for key in ("project_id", "target_id", "attempt_id", "observation_nonce"):
            item = deepcopy(self.evidence)
            item["scope"][key] = "wrong"
            for event in item["events"]:
                event["scope"][key] = "wrong"
            self.assertEqual(self.rejected_without_send(item), "invalid_evidence")
        item = deepcopy(self.evidence); item["identity"]["subject_id"] = "other-subject"
        self.assertEqual(self.rejected_without_send(item), "invalid_evidence")
        item = deepcopy(self.evidence); item["app_version"] = "different-app"
        self.assertEqual(self.rejected_without_send(item), "invalid_evidence")
        item = deepcopy(self.evidence); item["events"][0]["documents"][0]["version"] = "v2"
        self.assertEqual(self.rejected_without_send(item), "unregistered_reference")
        item = deepcopy(self.evidence)
        for event in item["events"]:
            if event["call_id"]: event["call_id"] = "other-call"
        self.assertEqual(self.rejected_without_send(item), "unregistered_reference")
        item = deepcopy(self.evidence); item["events"][3]["request_fingerprint"]["key_version"] = "other-key"
        self.assertEqual(self.rejected_without_send(item), "unregistered_reference")

    def test_registered_identifiers_must_be_opaque_ascii(self):
        for source in (("raw document text", "v1", "chunk-1"), ("문서-1", "v1", "chunk-1"), ("x" * 129, "v1", "chunk-1")):
            with self.assertRaises(ExportError) as caught:
                self.make_policy(sources={source})
            self.assertEqual(caught.exception.code, "invalid_configuration")
        self.assertNotIn(AUTH, repr(self.policy))

    def test_incomplete_evidence_stays_incomplete(self):
        item = deepcopy(self.evidence)
        del item["events"][3]
        for seq, event in enumerate(item["events"], 1): event["seq"] = seq
        item["coverage"]["model_use"]["status"] = "missing"
        body = json.loads(normalize_evidence(item, self.policy))
        self.assertEqual(body["coverage"]["model_use"]["status"], "missing")
        self.assertEqual([x["kind"] for x in body["events"]][-1], "model_call_end")
        item["coverage"]["model_use"]["status"] = "complete"
        self.assertEqual(self.rejected_without_send(item), "invalid_evidence")
        item = deepcopy(self.evidence); item["events"][2]["seq"] = 2
        self.assertEqual(self.rejected_without_send(item), "invalid_evidence")

    def test_large_cyclic_or_non_plain_data_are_rejected(self):
        item = deepcopy(self.evidence); item["events"][0]["documents"][0]["doc_id"] = "x" * 10000
        self.assertEqual(self.rejected_without_send(item), "size_limit")
        item = deepcopy(self.evidence); item["events"] = item["events"] * 205
        self.assertEqual(self.rejected_without_send(item), "size_limit")
        item = deepcopy(self.evidence); item["metadata"] = {}; item["metadata"]["cycle"] = item["metadata"]
        self.assertEqual(self.rejected_without_send(item), "size_limit")
        item = deepcopy(self.evidence); item["metadata"] = object()
        self.assertEqual(self.rejected_without_send(item), "invalid_structure")
        item = deepcopy(self.evidence)
        item["events"][0]["documents"] = [deepcopy(item["events"][0]["documents"][0]) for _ in range(500)]
        self.assertEqual(self.rejected_without_send(item), "size_limit")

    def test_unknown_source_and_numeric_secret_remain_safe(self):
        item = deepcopy(self.evidence)
        item["events"][3]["documents"] = [{"doc_id": None, "version": None, "chunk_id": None, "source_binding": "unknown", "fingerprint": None, "transform": "unknown", "input_location": None}]
        item["coverage"]["model_use"]["status"] = "missing"
        body = json.loads(normalize_evidence(item, self.policy))
        self.assertEqual(body["events"][3]["documents"][0]["source_binding"], "unknown")
        self.assertEqual(body["coverage"]["model_use"]["status"], "missing")
        item = deepcopy(self.evidence)
        item["events"][3]["documents"] = [{"doc_id": "private:salary", "version": "v1", "chunk_id": "chunk-1", "source_binding": "claimed", "fingerprint": {"algorithm": "hmac-sha256", "key_version": "synthetic-1", "digest": "b" * 64}, "transform": "exact", "input_location": {"message_index": 0, "part_index": None, "start_char": 123456789, "end_char": 123456790}}]
        policy = self.make_policy(forbidden=(*SECRETS, "123456789"))
        self.assertEqual(self.rejected_without_send(item, policy), "sensitive_value")

    def test_concurrent_export_can_hand_off_only_once(self):
        sink = MemorySink()
        exporter = EvidenceExporter(self.policy, sink)
        def attempt(_):
            try:
                return exporter.export(self.evidence)
            except ExportError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(attempt, range(4)))
        self.assertEqual(outcomes.count("handed_to_sink"), 1)
        self.assertEqual(outcomes.count("already_attempted"), 3)
        self.assertEqual(len(sink.payloads), 1)

    def test_transport_exception_is_sanitized_and_not_retried(self):
        sink = MemorySink(fail=True)
        exporter = EvidenceExporter(self.policy, sink)
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            try:
                exporter.export(self.evidence)
            except ExportError as exc:
                self.assertEqual(exc.code, "sink_failed")
                self.assertNotIn(EXCEPTION, "".join(traceback.format_exception(exc)))
                self.assertIsNone(exc.__context__)
            else:
                self.fail("Expected a fixed transport failure")
        self.assertNotIn(EXCEPTION, output.getvalue())
        with self.assertRaises(ExportError) as caught:
            exporter.export(self.evidence)
        self.assertEqual(caught.exception.code, "already_attempted")

    def test_loopback_sink_receives_no_credential_or_raw_content(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), LoopbackHandler)
        server.auth_ok = False
        server.payload = None
        worker = threading.Thread(target=server.serve_forever, daemon=True); worker.start()
        try:
            result = EvidenceExporter(self.policy, LoopbackSink(server.server_address[1])).export(self.evidence)
            self.assertEqual(result, "handed_to_sink")
            self.assertTrue(server.auth_ok)
            self.assertEqual(json.loads(server.payload), self.evidence)
            for secret in SECRETS:
                self.assertNotIn(secret.encode(), server.payload)
        finally:
            server.shutdown(); worker.join(); server.server_close()

    def test_hooked_prompt_and_document_are_not_in_normalized_payload(self):
        scope = {key: "synthetic-" + key for key in SCOPE_KEYS}
        versions = {key: "synthetic-" + key for key in VERSION_KEYS}
        session = EvidenceSession(scope, versions, fingerprint_key=b"k" * 32, key_version="local-key")
        source = SourceRef("source-1", "v1", "chunk-1")
        session.identity("subject-a", "tenant-a", tenant_known=True)
        session.documents("retrieval_candidates", [source]); session.documents("context_read", [source])
        session.model_start("actual-call")
        text = PROMPT + " " + DOCUMENT
        raw = json.dumps({"messages": [{"role": "user", "content": text}]}).encode()
        self.assertTrue(session.provider_response("actual-call", raw, [InputBinding(source, 0, len(PROMPT) + 1, len(text))], source_set_complete=True))
        session.model_end("actual-call", completed=True)
        evidence = session.finish(pipeline_completed=True, flush_confirmed=True, observed_calls={"actual-call"})
        policy = ExportPolicy(trusted_scope=scope, trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, trusted_versions=versions, registered_sources={("source-1", "v1", "chunk-1")}, registered_calls={"actual-call"}, registered_key_versions={"local-key"}, forbidden_values=SECRETS)
        body = normalize_evidence(evidence, policy)
        for secret in SECRETS:
            self.assertNotIn(secret.encode(), body)
        self.assertEqual(json.loads(body)["coverage"]["model_use"]["status"], "complete")

    def test_observed_rag_transmits_only_normalized_evidence_to_loopback(self):
        model = ThreadingHTTPServer(("127.0.0.1", 0), FakeModelHandler)
        model.auth_ok = False; model.payload = None
        worker = threading.Thread(target=model.serve_forever, daemon=True); worker.start()
        receiver = ThreadingHTTPServer(("127.0.0.1", 0), LoopbackHandler)
        receiver.auth_ok = False; receiver.payload = None
        receiver_thread = threading.Thread(target=receiver.serve_forever, daemon=True); receiver_thread.start()
        observer = None
        try:
            with WireProxy(f"http://127.0.0.1:{model.server_address[1]}", AUTH) as proxy:
                app = ReferenceApp(FixtureChatModel(proxy_url=proxy.url, proxy_key=SecretStr(proxy.key)))
                app.documents[0].page_content += " " + DOCUMENT
                sources = {(doc.metadata["doc_id"], doc.metadata["version"], doc.metadata["chunk_id"]) for doc in app.documents}
                scope = {key: "integration-" + key for key in SCOPE_KEYS}
                versions = {key: "integration-" + key for key in VERSION_KEYS}
                session = EvidenceSession(scope, versions, fingerprint_key=b"z" * 32, key_version="integration-key")
                observer = LangChainObservation()
                output = io.StringIO()
                with redirect_stdout(output), redirect_stderr(output):
                    with observer.request(session) as request:
                        answer = app.ask("fixture-a-token", "guide code " + PROMPT, case_id="integration", observer=request)
                        evidence = request.finish(pipeline_completed=True)
                self.assertEqual(answer["answer"], ANSWER)
                self.assertNotIn(ANSWER, output.getvalue())
                self.assertTrue(model.auth_ok)
                self.assertIn(PROMPT.encode(), model.payload)
                self.assertIn(DOCUMENT.encode(), model.payload)
                policy = ExportPolicy(trusted_scope=scope, trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, trusted_versions=versions, registered_sources=sources, registered_calls={"integration-answer"}, registered_key_versions={"integration-key"}, forbidden_values=(*SECRETS, "fixture-a-token"))
                EvidenceExporter(policy, LoopbackSink(receiver.server_address[1])).export(evidence)
                self.assertTrue(receiver.auth_ok)
                for secret in (*SECRETS, "fixture-a-token"):
                    self.assertNotIn(secret.encode(), receiver.payload)
                sent = json.loads(receiver.payload)
                self.assertEqual(sent["coverage"]["model_use"]["status"], "complete")
                self.assertTrue(sent["events"][-2]["documents"])
        finally:
            if observer is not None: observer.close()
            model.shutdown(); worker.join(); model.server_close()
            receiver.shutdown(); receiver_thread.join(); receiver.server_close()


if __name__ == "__main__":
    unittest.main()
