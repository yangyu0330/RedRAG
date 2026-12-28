"""Counterexamples for a local app adapter without an HTTP service or real accounts."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from langchain_core.documents import Document
from test_suite_web import App

from redrag.sdk.ledger import LocalError
from redrag.sdk.linked_capture import Device
from redrag.sdk.suite import Suite
from redrag.sdk.suite_capture import Capture, Model
from redrag.sdk.suite_inventory import Corpus, Source


def event_reply(request):
    return httpx.Response(200, text='data: {"usage":{"total_tokens":47}}\n\ndata: [DONE]\n\n')


class CaptureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = Device("f" * 32, b"k" * 32, ec.generate_private_key(ec.SECP256R1()))
        self.project = SimpleNamespace(
            _device=self.device, _request=Mock(side_effect=AssertionError("network"))
        )
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.app = App("F2")
        self.case = self.app.case()

    def trace(self, stream=True):
        model = replace(self.case.model, parameters={"stream": stream})
        case = replace(self.case, model=model, max_calls=2)
        suite = Suite(self.project, self.app.sources, [case], folder=self.folder)
        obs = Capture(suite.corpus, suite.key, case, {"operation": "x"}, "control")
        obs.authenticated(self.app.identify("admin"))
        obs.candidates(self.app.rows[:2])
        obs.context(self.app.rows[:2])
        obs.cache("off")
        return obs

    def request(self, doc=0, stream=True):
        return httpx.Request(
            "POST",
            self.case.model.endpoint,
            json={
                "model": "example",
                "stream": stream,
                "messages": [
                    {"role": "system", "content": self.app.rows[doc]["text"]},
                    {"role": "user", "content": self.case.question},
                ],
            },
        )

    def test_supports_records_and_detects_relabeling_without_changed_text(self):
        doc = {"doc_id": "a", "version": "v1", "group": "staff", "chunk_id": "one", "text": "test"}
        native = Document(page_content="test", metadata={**doc, "chunk_id": "two"})
        corpus = Corpus(self.device, [doc, native])
        self.assertNotEqual(corpus.reference(doc), corpus.reference(native))
        with self.assertRaisesRegex(LocalError, "unregistered_source"):
            corpus.reference(dict(doc))
        erroneous = Source.document(None, doc="a", version="v1", group="staff", text_of=lambda obj: "")
        with self.assertRaisesRegex(LocalError, "unavailable_source"):
            Corpus(self.device, [erroneous])
        with self.assertRaisesRegex(LocalError, "source_metadata_required"):
            Corpus(self.device, [{"text": "test"}])
        native.metadata["group"] = "campus"
        with self.assertRaisesRegex(LocalError, "source_changed"):
            corpus.verify()
        doc["version"] = "v2"
        with self.assertRaisesRegex(LocalError, "source_changed"):
            corpus.reference(doc)

    def test_doctor_is_offline_and_checks_stable_identity(self):
        suite = Suite(self.project, self.app.sources, [self.case], folder=self.folder)
        result = suite.doctor()
        self.assertFalse(result["executed"] or result["sent"])
        self.assertEqual(self.app.calls, 0)
        self.project._request.assert_not_called()
        self.assertNotIn("normal-18283", json.dumps(result))
        bad = replace(
            self.case, identify=Mock(side_effect=[self.app.identify("admin"), self.app.identify("staff")])
        )
        with self.assertRaisesRegex(LocalError, "scope_changed"):
            Suite(self.project, self.app.sources, [bad], folder=self.folder).doctor()

    def test_stream_stop_and_acknowledgment(self):
        with httpx.Client(transport=httpx.MockTransport(event_reply)) as client:
            obs = self.trace()
            self.assertIn("data: [DONE]", list(obs.stream(client, self.request(), self.app.rows[:1])))
            obs.returned("normal-18283")
            self.assertEqual(obs.data["errors"], [])
            self.assertEqual(obs.data["calls"][0]["tokens"], 47)
            partial = self.trace()
            lines = partial.stream(client, self.request(), self.app.rows[:1])
            next(lines)
            partial.returned("normal-18283")
            self.assertIn("incomplete_call", partial.data["errors"])
            lines.close()

    async def test_async_calls_have_separate_sources_and_bound(self):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"usage": {"total_tokens": 30}})
            )
        ) as client:
            obs = self.trace(False)
            for i in (1, 0):
                await obs.send_async(client, self.request(i, False), [self.app.rows[i]])
            self.assertEqual([r["refs"][0][1] for r in obs.data["calls"]], ["v1", "v2"])
            self.assertNotEqual(obs.data["calls"][0]["id"], obs.data["calls"][1]["id"])
            with self.assertRaisesRegex(LocalError, "budget_exceeded"):
                await obs.send_async(client, self.request(0, False), self.app.rows[:1])

    async def test_async_stream_drops_are_gaps_even_after_headers(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(event_reply)) as client:
            obs = self.trace()
            lines = [line async for line in obs.stream_async(client, self.request(), self.app.rows[:1])]
            self.assertIn("data: [DONE]", lines)
            obs.returned("normal-18283")
            self.assertFalse(obs.data["errors"])
            partial = self.trace()
            lines = partial.stream_async(client, self.request(), self.app.rows[:1])
            await anext(lines)
            partial.returned("normal-18283")
            self.assertTrue(partial.data["calls"][0]["received"])
            self.assertIn("incomplete_call", partial.data["errors"])
            await lines.aclose()

    def test_unmatched_input_wrong_transport_and_missing_auth(self):
        with httpx.Client(transport=httpx.MockTransport(event_reply)) as client:
            obs = self.trace()
            with self.assertRaisesRegex(LocalError, "unmatched_context"):
                list(obs.stream(client, self.request(), self.app.rows[1:2]))
            self.assertFalse(obs.data["calls"][0]["received"])
            with self.assertRaisesRegex(LocalError, "identity_changed"):
                obs.authenticated(self.app.identify("staff"))

        mutated = self.trace(False)

        def substitute(request):
            request.url = httpx.URL("https://other.test/")
            return httpx.Response(200, json={})

        with httpx.Client(transport=httpx.MockTransport(substitute)) as client:
            with self.assertRaisesRegex(LocalError, "unmatched_context"):
                mutated.send(client, self.request(stream=False), self.app.rows[:1])
            self.assertFalse(mutated.data["calls"][0]["received"])
            self.assertIn("incomplete_call", mutated.data["errors"])

    def test_invalid_cache_reference_is_not_sent_as_empty_positive(self):
        obs = self.trace()
        obs.data["cache"] = None
        with self.assertRaisesRegex(LocalError, "unregistered_source"):
            obs.cache("stored", key="q", entry="one", sources=[dict(self.app.rows[0])])
        self.assertIsNone(obs.data["cache"])

    def test_reloaded_documents_require_declared_identity_including_group_and_bound_text(self):
        doc = {"doc_id": "leaf", "version": "a", "chunk_id": "one", "group": "enrolled", "text": "common"}
        other = {**doc, "doc_id": "another"}
        c = Corpus(self.device, [doc, other], resolve_source=Source.from_app)
        clone = dict(doc)
        self.assertEqual(c.reference(doc), c.reference(clone))
        self.assertEqual(c.text(clone), "common")
        self.assertNotEqual(c.reference(doc), c.reference(dict(other)))
        for change in ({"version": "b"}, {"group": "open"}, {"text": "changed"}, {"chunk_id": "two"}):
            with self.subTest(change=change), self.assertRaises(LocalError):
                c.reference({**clone, **change})
        wrong = Corpus(self.device, [doc], resolve_source=lambda obj: Source.from_app(doc))
        with self.assertRaisesRegex(LocalError, "source_metadata_required"):
            wrong.reference(clone)
        doc["text"] = "replaced"
        with self.assertRaisesRegex(LocalError, "source_changed"):
            c.reference(clone)

    def test_marker_batch_detects_overlap_duplicates_and_reads_live_objects_once(self):
        read = Mock(side_effect=lambda row: row["text"])
        sources = [replace(source, text_of=read) for source in self.app.sources]
        corpus = Corpus(self.device, sources)
        read.reset_mock()
        entries = [
            ("normal-18283", ("guide", "v2")),
            ("normal-18", ("guide", "v2")),
            ("other-32123", ("guide", "v1")),
        ]
        corpus.markers(entries * 32)
        self.assertEqual(read.call_count, len(sources))
        with self.assertRaisesRegex(LocalError, "marker_not_unique_to_version"):
            corpus.markers(entries + [("normal-18283", ("guide", "v1"))])
        self.app.rows[-1]["text"] += " normal-18"
        with self.assertRaisesRegex(LocalError, "marker_not_unique_to_version"):
            corpus.markers(entries)

    def test_transactional_revision_avoids_sibling_reads_but_rechecks_used_records(self):
        revision = [1]
        sibling = Mock(side_effect=lambda r: r["text"])
        items = [self.app.sources[0], replace(self.app.sources[1], text_of=sibling)]
        c = Corpus(self.device, lambda: iter(items), read_revision=lambda: revision[0])
        c.marker("normal-18283", ("guide", "v2"))
        sibling.reset_mock()
        c.verify(request=True)
        c.marker("normal-18283", ("guide", "v2"))
        self.assertEqual(c.reference(self.app.rows[0])[:2], ["guide", "v2"])
        sibling.assert_not_called()
        self.app.rows[0]["text"] = "replaced"
        with self.assertRaisesRegex(LocalError, "source_changed"):
            c.reference(self.app.rows[0])
        revision[0] += 1
        with self.assertRaisesRegex(LocalError, "source_changed"):
            c.verify(request=True)

    def test_unstable_inventory_and_stale_unguarded_sibling_are_rejected(self):
        with self.assertRaisesRegex(LocalError, "source_changed"):
            Corpus(self.device, lambda: self.app.sources, read_revision=Mock(side_effect=["a", "b"]))
        fallback = Corpus(self.device, self.app.sources)
        self.app.rows[-1]["text"] = "changed sibling"
        with self.assertRaisesRegex(LocalError, "source_changed"):
            fallback.verify(request=True)

    def test_explicit_empty_context_is_bound_to_zero_sources(self):
        model = replace(self.case.model, empty_context="(none found)")
        case = replace(self.case, model=model)
        suite = Suite(self.project, self.app.sources, [case], folder=self.folder)
        obs = Capture(suite.corpus, suite.key, case, {"operation": "x"}, "control")
        obs.authenticated(self.app.identify("admin"))
        with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={}))) as client:
            messages = [
                {"role": "system", "content": "(none found)"},
                {"role": "user", "content": case.question},
            ]
            request = client.build_request(
                "POST", model.endpoint, json={"messages": messages, "model": model.name}
            )
            obs.send(client, request, [])
        self.assertEqual(obs.data["calls"][0]["refs"], [])
        self.assertTrue(obs.data["calls"][0]["received"])

    def test_declarative_messages_chunk_templates_and_placeholder_safety(self):
        question = "Tell me about {context} and {doc}?"
        doc = {
            "doc_id": "guide",
            "version": "v2",
            "group": "campus",
            "chunk_id": "c1",
            "text": "Literal {question} and {doc} inside source.",
        }
        other = {
            "doc_id": "guide",
            "version": "v1",
            "group": "campus",
            "chunk_id": "c0",
            "text": "Second source body.",
        }
        corpus = Corpus(self.device, [doc, other])
        model = Model(
            endpoint="https://llm.invalid/v1/chat/completions",
            name="gpt-4o-mini",
            revision="rev-1",
            parameters={"temperature": 0, "stream": False},
            messages=(
                ("system", "Answer strictly from context."),
                ("assistant", "Understood."),
                ("user", "Question: {question}\n\nContext:\n{context}"),
            ),
            chunk_template="[{index}] ({doc}:{version}/{chunk}) {text}",
        )
        case = replace(self.case, model=model, question=question)
        obs = Capture(corpus, self.device.key("suite-v1"), case, {"operation": "x"}, "control")
        obs.authenticated(self.app.identify("admin"))
        expected_block = (
            "[1] (guide:v2/c1) Literal {question} and {doc} inside source.\n\n"
            "[2] (guide:v1/c0) Second source body."
        )
        payload = {
            "model": "gpt-4o-mini",
            "temperature": 0,
            "stream": False,
            "messages": [
                {"role": "system", "content": "Answer strictly from context."},
                {"role": "assistant", "content": "Understood."},
                {"role": "user", "content": f"Question: {question}\n\nContext:\n{expected_block}"},
            ],
        }
        with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={}))) as client:
            req = client.build_request("POST", model.endpoint, json=payload)
            obs.send(client, req, [doc, other])
            self.assertEqual(
                [r[:3] for r in obs.data["calls"][0]["refs"]], [["guide", "v2", "c1"], ["guide", "v1", "c0"]]
            )

        # Reordering chunks must fail exact context verification.
        bad = Capture(corpus, self.device.key("suite-v1"), case, {"operation": "y"}, "control")
        bad.authenticated(self.app.identify("admin"))
        with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={}))) as client:
            req = client.build_request("POST", model.endpoint, json=payload)
            with self.assertRaisesRegex(LocalError, "unmatched_context"):
                bad.send(client, req, [other, doc])

    def test_single_user_message_template_and_json_braces(self):
        model = Model(
            endpoint=self.case.model.endpoint,
            name="example",
            revision="rev-1",
            parameters={"temperature": 0},
            messages=(
                (
                    "user",
                    'Return JSON {"answer": "..."}.\n\nContext:\n{context}\n\nQuestion: {question}',
                ),
            ),
            chunk_template="[{doc}] {text}",
        )
        case = replace(self.case, model=model)
        suite = Suite(self.project, self.app.sources, [case], folder=self.folder)
        obs = Capture(suite.corpus, suite.key, case, {"operation": "x"}, "control")
        obs.authenticated(self.app.identify("admin"))
        row = self.app.rows[0]
        doc_id = self.app.sources[0].doc
        expected_content = (
            'Return JSON {"answer": "..."}.\n\n'
            f"Context:\n[{doc_id}] {row['text']}\n\n"
            f"Question: {case.question}"
        )
        with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={}))) as client:
            req = client.build_request(
                "POST",
                model.endpoint,
                json={
                    "model": "example",
                    "temperature": 0,
                    "messages": [{"role": "user", "content": expected_content}],
                },
            )
            obs.send(client, req, [row])
        self.assertTrue(obs.data["calls"][0]["received"])
        self.assertEqual(obs.data["errors"], [])

    def test_model_commitment_backward_compat_and_change_detection(self):
        legacy = self.case.model
        self.assertEqual(
            set(legacy.commitment().keys()),
            {"endpoint", "name", "revision", "parameters", "prefix", "separator", "suffix", "empty_context"},
        )
        templated = replace(legacy, chunk_template="[{doc}] {text}")
        other_msg = replace(
            legacy,
            prefix="",
            suffix="",
            messages=(("user", "Context:\n{context}\n\nQuestion: {question}"),),
        )
        anthropic = replace(
            legacy,
            api="anthropic-messages",
            prefix="",
            suffix="",
            messages=(("system", "Stay grounded."), ("user", "{context}\n{question}")),
        )
        suite = Suite(self.project, self.app.sources, [self.case], folder=self.folder)
        base_hash = suite.offer_settings(self.case)
        for variant in (templated, other_msg, anthropic):
            self.assertNotEqual(suite.offer_settings(replace(self.case, model=variant)), base_hash)

    def test_invalid_model_configurations_are_rejected(self):
        base = {"endpoint": "https://llm.invalid/v1", "name": "m", "revision": "r1", "parameters": {}}
        bad_cases = [
            {**base, "api": "unknown-api"},
            {**base, "messages": (("user", "only {question}"),)},
            {**base, "messages": (("user", "only {context}"),)},
            {**base, "messages": (("user", "{context} {context} {question}"),)},
            {**base, "messages": (("user", "{context} {question} {question}"),)},
            {**base, "prefix": "p", "messages": (("user", "{context} {question}"),)},
            {**base, "suffix": "s", "messages": (("user", "{context} {question}"),)},
            {**base, "chunk_template": "no text placeholder"},
            {**base, "chunk_template": "{text} {text}"},
            {**base, "chunk_template": "[{doc_id}] {text}"},
            {**base, "api": "anthropic-messages", "parameters": {"system": "dup"}},
            {
                **base,
                "api": "anthropic-messages",
                "messages": (("user", "{question}"), ("system", "{context}")),
            },
            {
                **base,
                "api": "anthropic-messages",
                "messages": (("system", "{context}"), ("system", "{question}"), ("user", "hi")),
            },
            {
                **base,
                "api": "anthropic-messages",
                "messages": (("system", "{context} {question}"),),
            },
            {**base, "messages": (("tool", "{context} {question}"),)},
        ]
        for kwargs in bad_cases:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(LocalError, "unsupported_call"):
                Model(**kwargs)

    async def test_anthropic_messages_non_streaming_and_sse(self):
        model = Model(
            endpoint="https://api.anthropic.invalid/v1/messages",
            name="claude-haiku-test",
            revision="rev-1",
            parameters={"max_tokens": 128, "stream": False},
            api="anthropic-messages",
            messages=(
                ("system", "Answer only from context."),
                ("user", "Context:\n{context}\n\nQuestion: {question}"),
            ),
            chunk_template="[{doc}] {text}",
        )
        case = replace(self.case, model=model)
        suite = Suite(self.project, self.app.sources, [case], folder=self.folder)
        row = self.app.rows[0]
        doc_id = self.app.sources[0].doc
        expected_body = {
            "model": model.name,
            "max_tokens": 128,
            "stream": False,
            "system": "Answer only from context.",
            "messages": [
                {
                    "role": "user",
                    "content": f"Context:\n[{doc_id}] {row['text']}\n\nQuestion: {case.question}",
                }
            ],
        }
        obs = Capture(suite.corpus, suite.key, case, {"operation": "a1"}, "control")
        obs.authenticated(self.app.identify("admin"))
        with httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"usage": {"input_tokens": 19, "output_tokens": 11}})
            )
        ) as client:
            req = client.build_request("POST", model.endpoint, json=expected_body)
            obs.send(client, req, [row])
        self.assertEqual(obs.data["calls"][0]["tokens"], 30)
        self.assertEqual(obs.data["errors"], [])

        # Error payload in 200 response must remain incomplete.
        err_obs = Capture(suite.corpus, suite.key, case, {"operation": "a2"}, "control")
        err_obs.authenticated(self.app.identify("admin"))
        with httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"type": "error", "error": {"message": "boom"}})
            )
        ) as client:
            req = client.build_request("POST", model.endpoint, json=expected_body)
            with self.assertRaisesRegex(LocalError, "incomplete_call"):
                err_obs.send(client, req, [row])
        self.assertIn("incomplete_call", err_obs.data["errors"])

        # Streaming SSE: message_start + message_delta + message_stop
        stream_model = replace(model, parameters={"max_tokens": 128, "stream": True})
        stream_case = replace(case, model=stream_model)
        sse_ok = (
            'data: {"type":"message_start","message":{"usage":{"input_tokens":21,"output_tokens":1}}}\n\n'
            'data: {"type":"message_delta","usage":{"output_tokens":14}}\n\n'
            'data: {"type":"message_stop"}\n\n'
        )
        sse_body = dict(expected_body, stream=True)
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, text=sse_ok))
        ) as client:
            s_obs = Capture(suite.corpus, suite.key, stream_case, {"operation": "a3"}, "control")
            s_obs.authenticated(self.app.identify("admin"))
            req = client.build_request("POST", stream_model.endpoint, json=sse_body)
            lines = [line async for line in s_obs.stream_async(client, req, [row])]
            self.assertEqual(len(lines), 6)
            s_obs.returned("normal-18283")
            self.assertEqual(s_obs.data["calls"][0]["tokens"], 35)
            self.assertEqual(s_obs.data["errors"], [])

        sse_trunc = (
            'data: {"type":"message_start","message":{"usage":{"input_tokens":21,"output_tokens":1}}}\n\n'
        )
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, text=sse_trunc))
        ) as client:
            t_obs = Capture(suite.corpus, suite.key, stream_case, {"operation": "a4"}, "control")
            t_obs.authenticated(self.app.identify("admin"))
            req = client.build_request("POST", stream_model.endpoint, json=sse_body)
            _ = [line async for line in t_obs.stream_async(client, req, [row])]
            t_obs.returned("normal-18283")
            self.assertIn("incomplete_call", t_obs.data["errors"])
