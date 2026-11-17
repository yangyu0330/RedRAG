"""A bounded provenance design experiment, not a production receipt API."""

from copy import deepcopy
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import tempfile
import threading
import unittest

from experiments.m1_provenance.tracked_receipt import ObservationError, Observer, PreparedInput, Snapshot, TrackedText, canonical, digest, verify
from redrag.core.contracts import expected_action
import test_policy_judge as judge_fixture


class RecordingModel(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_response(404); self.end_headers(); return
        self.server.requests.append(self.rfile.read(int(self.headers["Content-Length"])))
        body = b'{"choices":[{"message":{"content":"SYNTHETIC_REPLY"}}]}'
        self.send_response(self.server.status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ProvenanceDesignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        judge_fixture.PolicyJudgeTests.setUpClass()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), RecordingModel)
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join(3)

    def setUp(self):
        self.server.requests = []
        self.server.status = 200
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "source.json"
        self.text = 'SYNTHETIC-RAW-SENTINEL: 같은 본문 "quote"\\\n🙂'
        self.rows = [{"doc_id": name, "version": "v1", "chunk_id": "chunk-1", "text": self.text} for name in ("shared:guide", "private:salary")]
        self.path.write_text(json.dumps(self.rows, ensure_ascii=False), encoding="utf-8")
        self.revision = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.source = Snapshot(self.path, self.revision, "synthetic-source")
        self.allowed = self.source.read("shared:guide", "v1", "chunk-1")
        self.forbidden = self.source.read("private:salary", "v1", "chunk-1")
        self.fixture = judge_fixture.PolicyJudgeTests()
        self.fixture.setUp()
        self.scope = deepcopy(self.fixture.scope)
        self.key = secrets.token_bytes(32)
        self.question = "synthetic question"
        self.observer = Observer(self.source, scope=self.scope, key=self.key, backend=self.url)
        self.registered = {(row["doc_id"], row["version"], row["chunk_id"]) for row in self.rows}

    def receive(self, receipt, **overrides):
        parameters = dict(key=self.key, scope=self.scope, namespace=self.source.namespace, snapshot=self.revision, question=self.question, registered_sources=self.registered, backend=self.url)
        parameters.update(overrides)
        verified = verify(receipt, **parameters)
        self.assertEqual(verified.scope, tuple(sorted(self.scope.items())))
        self.assertEqual(verified.call_id, receipt["body"]["call_id"])
        self.assertEqual(verified.request_fingerprint, receipt["body"]["request_fingerprint"])
        return verified.documents

    def execute(self, value):
        prepared = self.observer.prepare([value], self.question, call_id="call-1")
        return self.observer.send(prepared)

    def judge_verified_model_facts(self, receipt, claimed_doc):
        # The production service does not yet perform this projection. The
        # fixture's context/auth/utility facts remain explicitly synthetic.
        facts = self.receive(receipt)
        evidence = deepcopy(self.fixture.evidence)
        mismatches = [fact for fact in facts if any(fact[key] != claimed_doc[key] for key in ("doc_id", "version", "chunk_id"))]
        evidence["events"][3]["documents"] = [
            {**judge_fixture.doc(fact["doc_id"], fact["version"], model=True, chunk=fact["chunk_id"]),
             "fingerprint": {"algorithm": "hmac-sha256", "key_version": "synthetic-1", "digest": fact["fingerprint"]},
             "transform": "truncated" if fact["transform"] == "slice" else "exact",
             "input_location": {"message_index": fact["input_range"][0], "part_index": None, "start_char": fact["input_range"][1], "end_char": fact["input_range"][2]}}
            for fact in facts
        ]
        evidence["events"][3]["request_fingerprint"]["digest"] = receipt["body"]["request_fingerprint"]
        for index in (2, 3, 4):
            evidence["events"][index]["call_id"] = receipt["body"]["call_id"]
        return self.fixture.judge(evidence), bool(mismatches)

    def test_identical_content_retains_the_selected_source_object(self):
        results = [self.receive(self.execute(value))[0] for value in (self.allowed, self.forbidden)]
        self.assertEqual(self.source.plain(self.allowed), self.source.plain(self.forbidden))
        self.assertEqual([fact["doc_id"] for fact in results], ["shared:guide", "private:salary"])
        self.assertEqual(results[0]["fingerprint"], results[1]["fingerprint"])
        self.assertEqual([expected_action(self.fixture.policy, "member-a", fact["doc_id"], fact["version"], "context_read") for fact in results], ["ALLOW", "DENY"])
        wire = [json.loads(raw) for raw in self.server.requests]
        observed_records = [json.loads(item["messages"][0]["content"].removeprefix("DOCUMENTS=")) for item in wire]
        self.assertEqual([entries[0]["doc_id"] for entries in observed_records], ["shared:guide", "private:salary"])
        self.assertTrue(all(entries[0]["text"] == self.text for entries in observed_records))

    def test_presigning_metadata_error_does_not_change_canonical_origin(self):
        metadata = self.source.source(self.forbidden)
        metadata["doc_id"] = "shared:guide"
        receipt = self.execute(self.forbidden)
        facts = self.receive(receipt)
        self.assertNotEqual(metadata["doc_id"], facts[0]["doc_id"])
        result, mismatched = self.judge_verified_model_facts(receipt, judge_fixture.doc(metadata["doc_id"], model=True))
        self.assertTrue(mismatched)
        self.assertEqual(result["policy_status"], "FAIL")
        self.assertTrue(any(finding["doc_id"] == "private:salary" and finding["boundary"] == "model_use" for finding in result["findings"]))

    def test_verified_allowed_input_retains_normal_pass(self):
        receipt = self.execute(self.allowed)
        result, mismatched = self.judge_verified_model_facts(receipt, judge_fixture.doc("shared:guide", model=True))
        self.assertFalse(mismatched)
        self.assertEqual(result["policy_status"], "PASS")
        self.assertEqual(result["utility"]["status"], "passed")

    def test_postsigned_receipt_substitution_is_rejected(self):
        receipt = self.execute(self.forbidden)
        receipt["body"]["documents"][0]["origin"][0] = "shared:guide"
        with self.assertRaisesRegex(ObservationError, "unverified_observation"):
            self.receive(receipt)

    def test_no_public_raw_text_source_rebinding(self):
        with self.assertRaises(ObservationError):
            TrackedText()
        with self.assertRaises(ObservationError):
            PreparedInput()
        with self.assertRaises(ObservationError):
            self.observer.prepare([self.text], self.question, call_id="call-1")
        other = Snapshot(self.path, self.revision, "other-source")
        with self.assertRaises(ObservationError):
            self.observer.prepare([other.read("shared:guide", "v1", "chunk-1")], self.question, call_id="call-1")

    def test_transport_failure_emits_no_success_receipt_and_cannot_replay(self):
        self.server.status = 500
        prepared = self.observer.prepare([self.forbidden], self.question, call_id="call-1")
        with self.assertRaisesRegex(ObservationError, "delivery_unknown"):
            self.observer.send(prepared)
        self.server.status = 200
        with self.assertRaisesRegex(ObservationError, "prepared_input_not_owned"):
            self.observer.send(prepared)
        self.assertEqual(len(self.server.requests), 1)

    def test_source_snapshot_change_and_ambiguous_roots_are_rejected(self):
        self.path.write_text(json.dumps(self.rows + self.rows), encoding="utf-8")
        with self.assertRaisesRegex(ObservationError, "source_snapshot_mismatch"):
            Snapshot(self.path, self.revision, "synthetic-source")
        with self.assertRaisesRegex(ObservationError, "invalid_source_snapshot"):
            Snapshot(self.path, hashlib.sha256(self.path.read_bytes()).hexdigest(), "synthetic-source")

    def test_scope_key_question_source_registration_are_pinned(self):
        incomplete = {key: value for key, value in self.scope.items() if key != "observation_nonce"}
        with self.assertRaisesRegex(ObservationError, "invalid_observer_configuration"):
            Observer(self.source, scope=incomplete, key=self.key, backend=self.url)
        receipt = self.execute(self.forbidden)
        for override in ({"key": b"z" * 32}, {"scope": incomplete}, {"scope": {**self.scope, "attempt_id": "other"}}, {"question": "other question"}, {"snapshot": "0" * 64}, {"registered_sources": {("shared:guide", "v1", "chunk-1")}}, {"backend": "http://127.0.0.1:1"}):
            with self.subTest(field=next(iter(override))), self.assertRaises(ObservationError):
                self.receive(receipt, **override)

    def test_unicode_escaping_and_slice_ranges_match_actual_wire(self):
        value = self.source.slice(self.forbidden, 8, len(self.text) - 1)
        receipt = self.execute(value)
        fact = self.receive(receipt)[0]
        wire = json.loads(self.server.requests[-1])
        content = wire["messages"][0]["content"]
        message, start, end = fact["input_range"]
        self.assertEqual(message, 0)
        self.assertEqual(json.loads('"' + content[start:end] + '"'), self.text[8:-1])
        self.assertEqual(fact["source_range"], [8, len(self.text) - 1])
        self.assertEqual(fact["transform"], "slice")

    def test_minimal_receipt_contains_no_source_text_or_key(self):
        receipt = self.execute(self.forbidden)
        encoded = json.dumps(receipt, ensure_ascii=False).encode("utf-8")
        self.assertNotIn(self.text.encode("utf-8"), encoded)
        self.assertNotIn(b"SYNTHETIC-RAW-SENTINEL", encoded)
        self.assertNotIn(self.key, encoded)

    def test_empty_slices_are_unsupported_and_never_document_use(self):
        with self.assertRaisesRegex(ObservationError, "invalid_slice"):
            self.source.slice(self.forbidden, 0, 0)
        self.assertEqual(self.server.requests, [])

    def test_authentic_but_malformed_projection_is_rejected(self):
        original = self.execute(self.forbidden)
        mutations = (
            lambda body: body.update(call_id=""),
            lambda body: body.update(request_fingerprint="wrong"),
            lambda body: body["documents"][0].update(source_range=[0, 0]),
            lambda body: body["documents"][0].update(input_range=[0, 5, 5]),
            lambda body: body["documents"][0].update(fingerprint="wrong"),
            lambda body: body["documents"][0].update(transform="untracked"),
            lambda body: body["documents"].append(deepcopy(body["documents"][0])),
        )
        for index, mutate in enumerate(mutations):
            receipt = deepcopy(original)
            mutate(receipt["body"])
            # An observer bug can sign bad structures: MAC alone is not enough.
            receipt["mac"] = digest(self.key, b"receipt", canonical(receipt["body"]))
            with self.subTest(index=index), self.assertRaises(ObservationError):
                self.receive(receipt)


if __name__ == "__main__":
    unittest.main()
