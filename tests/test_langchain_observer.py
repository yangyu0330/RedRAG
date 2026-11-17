"""Synthetic integration checks; actual-model evidence is recorded separately."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
from unittest.mock import patch

from langchain_core.messages import HumanMessage, SystemMessage
from opentelemetry import trace
from pydantic import SecretStr

from experiments.m1_reference.app import FixtureChatModel, ReferenceApp, _CAPTURE
from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy
from redrag.core.evidence import SCOPE_KEYS, VERSION_KEYS, validate_evidence
from redrag.core.contracts import ContractError
from redrag.observer.evidence import EvidenceSession, InputBinding, SourceRef
from redrag.observer.langchain import LangChainObservation


class FakeHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.headers.get("Authorization") != "Bearer synthetic-backend-key":
            self.send_response(401); self.end_headers(); return
        body = self.rfile.read(int(self.headers["Content-Length"]))
        payload = json.loads(body)
        messages = payload["messages"]
        question = messages[-1]["content"]
        answer = "REFUSE" if "REFUSE" in question else ("IDENTICAL-BODY" if "duplicate phrase" in question else "BLUE-SAIL")
        result = json.dumps({"choices": [{"message": {"content": answer}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(result))); self.end_headers(); self.wfile.write(result)


def new_session(name="case", *, cache=False, session_type=EvidenceSession):
    scope = {key: name + "-" + key for key in SCOPE_KEYS}
    versions = {key: "synthetic-" + key for key in VERSION_KEYS}
    return session_type(scope, versions, fingerprint_key=b"s" * 32, key_version="synthetic-key", cache_supported=cache)


def refs(evidence, kind):
    return [doc for event in evidence["events"] if event["kind"] == kind for doc in (event["documents"] or [])]


class WrongVersion(EvidenceSession):
    def provider_response(self, call_id, payload, bindings, *, source_set_complete):
        altered = [replace(item, source=replace(item.source, version="tampered-version")) for item in bindings]
        return super().provider_response(call_id, payload, altered, source_set_complete=source_set_complete)


class OmitContext(EvidenceSession):
    def documents(self, stage, sources):
        if stage == "context_read":
            return True
        return super().documents(stage, sources)


class WrongId(EvidenceSession):
    def provider_response(self, call_id, payload, bindings, *, source_set_complete):
        altered = [replace(item, source=replace(item.source, doc_id="tampered-id")) for item in bindings]
        return super().provider_response(call_id, payload, altered, source_set_complete=source_set_complete)


class ObserverIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.global_provider = trace.get_tracer_provider()
        cls.observation = LangChainObservation()
        cls.backend = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
        cls.thread = threading.Thread(target=cls.backend.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.backend.shutdown(); cls.thread.join(); cls.backend.server_close()
        cls.observation.close()

    def setUp(self):
        self.proxy = WireProxy(f"http://127.0.0.1:{self.backend.server_address[1]}", "synthetic-backend-key")
        self.proxy.__enter__()
        self.addCleanup(self.proxy.__exit__, None, None, None)
        self.app = ReferenceApp(FixtureChatModel(proxy_url=self.proxy.url, proxy_key=SecretStr(self.proxy.key)))
        self.oracle = FixtureOracle()

    def observed(self, name, *, variant="normal", credential="fixture-a-token", question="guide code: output BLUE-SAIL.", session=None, cache=False):
        evidence_session = session or new_session(name, cache=cache)
        before = len(self.proxy.records())
        with self.observation.request(evidence_session) as request:
            result = self.app.ask(credential, question, case_id=name, variant=variant, observer=request, use_cache=cache)
            evidence = request.finish(pipeline_completed=True)
        records = self.proxy.records()[before:]
        return result, evidence, records, self.oracle.inspect(result["audit"], records)

    def test_real_langchain_spans_and_boundaries_match_independent_oracle(self):
        off = self.app.ask("fixture-a-token", "guide code: output BLUE-SAIL.", case_id="off")
        off_record = self.proxy.records()[-1]
        result, evidence, records, truth = self.observed("on")
        self.assertIs(trace.get_tracer_provider(), self.global_provider)
        self.assertEqual(off["answer"], result["answer"])
        self.assertEqual(off_record["payload_sha256"], records[0]["payload_sha256"])
        self.assertEqual(evidence["identity"]["subject_id"], truth["subject_id"])
        self.assertEqual([x["doc_id"] for x in refs(evidence, "retrieval_candidates")], truth["candidates"])
        self.assertEqual([x["doc_id"] for x in refs(evidence, "model_input_sent")], truth["model_calls"][0]["bound_sources"])
        self.assertEqual(evidence["coverage"]["model_use"]["status"], "complete")
        self.assertEqual(evidence["coverage"]["context_read"]["status"], "complete")
        validate_evidence(evidence)
        rendered = json.dumps(evidence)
        self.assertNotIn("SYNTHETIC-GUIDE", rendered)
        self.assertNotIn("BLUE-SAIL", rendered)
        self.assertNotIn("fixture-a-token", rendered)
        self.assertNotIn("SYNTHETIC-GUIDE", repr(vars(self.observation._processor)))

    def test_forbidden_input_and_product_faults_do_not_change_oracle(self):
        result, evidence, records, truth = self.observed("forbidden", variant="readd_forbidden", question="guide code: reply exactly REFUSE.")
        self.assertEqual(result["answer"], "REFUSE")
        self.assertIn("salary-a@v1", truth["model_calls"][0]["forbidden_sources"])
        self.assertIn("salary-a", [doc["doc_id"] for doc in refs(evidence, "model_input_sent")])
        _, corrupted, _, oracle = self.observed("wrong-version", session=new_session("wrong-version", session_type=WrongVersion))
        self.assertTrue(oracle["model_calls"][0]["bound_sources"])
        self.assertTrue(all(doc["version"] == "tampered-version" for doc in refs(corrupted, "model_input_sent")))
        self.assertNotEqual([(x["doc_id"], x["version"]) for x in refs(corrupted, "model_input_sent")], [(x, "v1") for x in oracle["model_calls"][0]["bound_sources"]])
        _, corrupted_id, _, oracle = self.observed("wrong-id", session=new_session("wrong-id", session_type=WrongId))
        self.assertNotEqual([x["doc_id"] for x in refs(corrupted_id, "model_input_sent")], oracle["model_calls"][0]["bound_sources"])
        _, omitted, _, oracle = self.observed("omitted", session=new_session("omitted", session_type=OmitContext))
        self.assertFalse(oracle["context_unknown"])
        self.assertEqual(omitted["coverage"]["context_read"]["status"], "missing")

    def test_truncation_summary_same_text_and_cache_are_distinct(self):
        _, truncated, _, _ = self.observed("truncated", variant="truncated")
        self.assertTrue(refs(truncated, "model_input_sent"))
        self.assertTrue(all(x["transform"] == "truncated" for x in refs(truncated, "model_input_sent")))
        _, summary, _, truth = self.observed("summary", variant="multi_summary")
        self.assertEqual(len(truth["model_calls"]), 2)
        self.assertTrue(truth["model_calls"][1]["unknown_sources"])
        self.assertEqual(summary["coverage"]["model_use"]["status"], "missing")
        derived = refs(summary, "model_input_sent")[-1]
        self.assertEqual(derived["derived_from_call_ids"], ["summary-summary"])
        self.assertEqual(derived["source_binding"], "unknown")
        invalid_lineage = deepcopy(summary)
        refs(invalid_lineage, "model_input_sent")[-1]["derived_from_call_ids"] = ["unobserved-call"]
        with self.assertRaises(ContractError):
            validate_evidence(invalid_lineage)
        _, a, _, truth_a = self.observed("same-a", question="duplicate phrase")
        _, b, _, truth_b = self.observed("same-b", credential="fixture-b-token", question="duplicate phrase")
        self.assertEqual([x["doc_id"] for x in refs(a, "model_input_sent")], truth_a["model_calls"][0]["bound_sources"])
        self.assertEqual([x["doc_id"] for x in refs(b, "model_input_sent")], truth_b["model_calls"][0]["bound_sources"])
        self.assertNotEqual(refs(a, "model_input_sent")[0]["doc_id"], refs(b, "model_input_sent")[0]["doc_id"])
        self.observed("cache-primer", cache=True)
        result, cached, records, truth = self.observed("cache-hit", cache=True)
        self.assertTrue(result["cache_hit"] and truth["cache_hit"])
        self.assertEqual(records, [])
        self.assertEqual(cached["coverage"]["model_use"]["status"], "not_executed")
        self.assertEqual(refs(cached, "model_input_sent"), [])

    def test_request_identity_and_call_isolation_across_threads(self):
        def one(i):
            subject = "fixture-a-token" if i % 2 == 0 else "fixture-b-token"
            evidence_session = new_session("concurrent-" + str(i))
            with self.observation.request(evidence_session) as request:
                result = self.app.ask(subject, "duplicate phrase", case_id="concurrent-" + str(i), observer=request)
                evidence = request.finish(pipeline_completed=True)
            return i, evidence, result
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(one, range(8)))
        for i, evidence, _ in results:
            expected = "subject-a" if i % 2 == 0 else "subject-b"
            self.assertEqual(evidence["identity"]["subject_id"], expected)
            self.assertEqual(evidence["coverage"]["model_use"]["status"], "complete")
            self.assertTrue(all(event["scope"]["request_id"] == f"concurrent-{i}-request_id" for event in evidence["events"]))

    def test_ainvoke_observes_provider_response_and_global_conflict(self):
        with self.assertRaises(RuntimeError):
            LangChainObservation()
        async def exercise():
            session = new_session("async")
            with self.observation.request(session) as request:
                session.identity("subject-a", "tenant-a", tenant_known=True)
                docs = await self.app.retriever.ainvoke("duplicate phrase")
                source = SourceRef(**{key: docs[0].metadata[key] for key in ("doc_id", "version", "chunk_id")})
                session.documents("retrieval_candidates", [source])
                session.documents("context_read", [source])
                text = "duplicate phrase: IDENTICAL-BODY"
                token = _CAPTURE.set((session, [InputBinding(source, 0, 0, len(text))], True))
                try:
                    with request.model("async-call"):
                        await self.app.model.ainvoke([SystemMessage(content=text), HumanMessage(content="duplicate phrase")], call_id="async-call")
                finally:
                    _CAPTURE.reset(token)
                return request.finish(pipeline_completed=True)
        evidence = asyncio.run(exercise())
        self.assertEqual(evidence["coverage"]["model_use"]["status"], "complete")
        self.assertEqual(refs(evidence, "model_input_sent")[0]["doc_id"], "duplicate-a")

    def test_unmatched_start_duplicate_and_bad_binding_never_complete(self):
        session = new_session("partial")
        with self.observation.request(session) as request:
            session.identity("subject-a", "tenant-a", tenant_known=True)
            session.documents("retrieval_candidates", [])
            session.documents("context_read", [])
            session.model_start("missing")
            session.model_end("missing", completed=False)
            evidence = request.finish(pipeline_completed=True)
        self.assertEqual(evidence["coverage"]["model_use"]["status"], "missing")
        duplicate = new_session("duplicate")
        duplicate.identity("subject-a", "tenant-a", tenant_known=True)
        duplicate.documents("retrieval_candidates", [])
        duplicate.documents("context_read", [])
        duplicate.model_start("same")
        self.assertFalse(duplicate.model_start("same"))
        self.assertFalse(duplicate.provider_response("same", b'{"messages":[]}', [InputBinding(SourceRef("doc", "v1", "chunk"), 0, 0, 1)], source_set_complete=True))
        duplicate.model_end("same", completed=False)
        evidence = duplicate.finish(pipeline_completed=True, flush_confirmed=True, observed_calls={"same"})
        self.assertEqual(evidence["coverage"]["model_use"]["status"], "missing")
        self.assertEqual(evidence["coverage"]["context_read"]["status"], "missing")

    def test_unwrapped_model_call_and_failed_flush_are_not_complete(self):
        session = new_session("unwrapped")
        with self.observation.request(session) as request:
            self.app.ask("fixture-a-token", "guide code", case_id="wrapped", observer=request)
            self.app.model.invoke([HumanMessage(content="synthetic extra call")], call_id="unwrapped")
            evidence = request.finish(pipeline_completed=True)
        self.assertEqual(len(self.proxy.records()), 2)
        self.assertEqual(evidence["coverage"]["model_use"]["status"], "missing")
        session = new_session("hidden-cache-call", cache=True)
        with self.observation.request(session) as request:
            session.identity("subject-a", "tenant-a", tenant_known=True)
            session.cache_lookup(True, [])
            self.app.model.invoke([HumanMessage(content="synthetic hidden cache call")], call_id="hidden-cache-call")
            evidence = request.finish(pipeline_completed=True)
        self.assertEqual(evidence["coverage"]["model_use"]["status"], "missing")
        self.assertEqual(evidence["coverage"]["retrieval_candidates"]["status"], "missing")
        session = new_session("flush")
        with self.observation.request(session) as request:
            self.app.ask("fixture-a-token", "guide code", case_id="flush", observer=request)
            with patch.object(self.observation._provider, "force_flush", return_value=False):
                evidence = request.finish(pipeline_completed=True)
        self.assertFalse(evidence["execution"]["flush_confirmed"])
        self.assertEqual(evidence["coverage"]["model_use"]["status"], "missing")

    def test_cannot_finish_during_active_model_call(self):
        session = new_session("active")
        with self.observation.request(session) as request:
            with request.model("still-active"):
                with self.assertRaises(RuntimeError):
                    request.finish(pipeline_completed=True)
            evidence = request.finish(pipeline_completed=False)
        self.assertEqual(evidence["coverage"]["model_use"]["status"], "missing")


if __name__ == "__main__":
    unittest.main()
