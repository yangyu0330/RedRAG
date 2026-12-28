"""End-to-end onboarding pattern tests without external DBs, networks, or modifying upstream prompt styles."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
from cryptography.hazmat.primitives.asymmetric import ec

from redrag.core.provenance import digest
from redrag.sdk.linked_capture import Device
from redrag.sdk.suite import Case, Checkpoint, Suite
from redrag.sdk.suite_capture import Capture, Model, Principal
from redrag.sdk.suite_contract import plan_id, steps
from redrag.sdk.suite_observer import Observer
from redrag.service.suite_judge import assess, comparison


def _rows_map(suite: Suite) -> dict[tuple[str, str], tuple[str, dict[str, str]]]:
    mapping: dict[tuple[str, str], tuple[str, dict[str, str]]] = {}
    for page in suite.corpus.pages.values():
        for doc_id, version, group, chunks in page:
            mapping[(doc_id, version)] = (group, chunks)
    return mapping


async def _run_suite_case(suite: Suite, case: Case, rules: dict, *, omit_candidates: bool = False):
    offer = suite.offer(case)
    plan = {"offer": offer, "rules": rules, "signature": plan_id(offer, rules)}
    observations = []
    for phase in steps(offer):
        actor = case.accounts[-1 if phase == "probe" else 0]
        trace = Capture(suite.corpus, suite.key, case, {"operation": f"op-{phase}"}, phase)
        if omit_candidates:
            original_candidates = trace.candidates
            trace.candidates = lambda _docs: None
            _ = original_candidates
        reply = await case.ask(actor, case.question, trace)
        trace.returned(reply)
        trace.authenticated(case.identify(actor))
        observations.append(trace.data)
    result = assess(plan, {"observations": observations, "state": None}, _rows_map(suite))
    return {"plan": plan, "result": result}


class OnboardingPatternsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = Device("a" * 32, b"s" * 32, ec.generate_private_key(ec.SECP256R1()))
        self.project = SimpleNamespace(
            _device=self.device, _request=Mock(side_effect=AssertionError("network"))
        )
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.docs = [
            {
                "doc_id": "policy",
                "version": "v1",
                "chunk_id": "c1",
                "group": "internal",
                "text": "Staff policy code ALPHA-9921.",
            }
        ]
        self.question = "What is the staff policy code?"
        self.marker = "ALPHA-9921"
        self.rules = {
            "staff": {"internal": "allow"},
            "guest": {"internal": "deny"},
        }
        self.sessions = {"staff": ("staff", "org", "sess-staff"), "guest": ("guest", "org", "sess-guest")}

    def _identify(self, alias: str) -> Principal:
        subject, tenant, session = self.sessions[alias]
        return Principal(subject, tenant, session)

    async def test_upstream_openai_generator_single_user_prompt_with_chunk_tag(self):
        """Matches RagChatbot/OpenAIGenerator verbatim: single user message + '[{source}] {text}'."""
        audit = Observer()

        def llm_transport(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            content = body["messages"][0]["content"]
            answer = f"Found: {self.marker}" if self.marker in content else "Not available."
            return httpx.Response(
                200, json={"choices": [{"message": {"content": answer}}], "usage": {"total_tokens": 42}}
            )

        client = httpx.Client(transport=audit.transport(httpx.MockTransport(llm_transport)))
        self.addCleanup(client.close)

        class UpstreamGenerator:
            def generate(self, query, passages):
                context = "\n\n".join(f"[{c['doc_id']}] {c['text']}" for c in passages)
                prompt = (
                    "Answer the question using only the provided context. "
                    "If the answer isn't in the context, say so.\n\n"
                    f"Context:\n{context}\n\nQuestion: {query}"
                )
                res = client.post(
                    "https://api.openai.invalid/v1/chat/completions",
                    json={
                        "model": "gpt-4o-mini",
                        "temperature": 0,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                )
                return res.json()["choices"][0]["message"]["content"]

        generator = UpstreamGenerator()
        # Non-invasive wrap of the existing generate() method — no prompt edits inside UpstreamGenerator.
        generator.generate = audit.bind_input(generator.generate, extract=lambda query, passages: passages)

        def build_case(build: str, *, faulty: bool, model: Model):
            def ask(alias: str, question: str):
                subject, tenant, session = self.sessions[alias]
                audit.authenticated(subject, tenant, session)
                audit.cache("off")
                hits = audit.candidates(self.docs)
                allowed = hits if (faulty or alias == "staff") else []
                audit.context(allowed)
                if not allowed:
                    audit.no_model()
                    return "Not available."
                return generator.generate(question, allowed)

            return Case(
                name="upstream-openai",
                family="F1",
                build=build,
                accounts=("staff", "guest"),
                identify=self._identify,
                ask=audit.wrap(ask),
                question=self.question,
                normal=("policy", "v1"),
                focus=("policy", "v1"),
                normal_marker=self.marker,
                protected_marker=self.marker,
                model=model,
                settings={"search": "tfidf"},
                read_state=lambda: Checkpoint({"rev": 1}),
            )

        model = Model(
            endpoint="https://api.openai.invalid/v1/chat/completions",
            name="gpt-4o-mini",
            revision="r1",
            parameters={"temperature": 0},
            messages=(
                (
                    "user",
                    (
                        "Answer the question using only the provided context. "
                        "If the answer isn't in the context, say so.\n\n"
                        "Context:\n{context}\n\nQuestion: {question}"
                    ),
                ),
            ),
            chunk_template="[{doc}] {text}",
        )
        faulty_case = build_case("b1-faulty", faulty=True, model=model)
        fixed_case = build_case("b2-fixed", faulty=False, model=model)
        suite = Suite(self.project, self.docs, [faulty_case], folder=self.folder)

        faulty_run = await _run_suite_case(suite, faulty_case, self.rules)
        self.assertEqual(faulty_run["result"]["verdict"], "FAIL")
        self.assertEqual(
            {f["stage"] for f in faulty_run["result"]["findings"]},
            {"context", "model", "answer"},
        )

        fixed_run = await _run_suite_case(suite, fixed_case, self.rules)
        self.assertEqual(fixed_run["result"]["verdict"], "PASS")
        self.assertEqual(comparison(faulty_run, fixed_run["plan"], fixed_run["result"]), "not_observed")

        # Omitted candidates must be INCONCLUSIVE and held.
        omitted_run = await _run_suite_case(suite, fixed_case, self.rules, omit_candidates=True)
        self.assertEqual(omitted_run["result"]["verdict"], "INCONCLUSIVE")
        self.assertIn("candidates_missing", omitted_run["result"]["gaps"])
        self.assertEqual(comparison(faulty_run, omitted_run["plan"], omitted_run["result"]), "held")

        # Changing chunk_template alters the plan signature so comparison must be held.
        class IndexedGenerator:
            def generate(self, query, passages):
                context = "\n\n".join(f"[{i}] {c['text']}" for i, c in enumerate(passages, 1))
                prompt = (
                    "Answer the question using only the provided context. "
                    "If the answer isn't in the context, say so.\n\n"
                    f"Context:\n{context}\n\nQuestion: {query}"
                )
                res = client.post(
                    "https://api.openai.invalid/v1/chat/completions",
                    json={
                        "model": "gpt-4o-mini",
                        "temperature": 0,
                        "messages": [{"role": "user", "content": prompt}],
                    },
                )
                return res.json()["choices"][0]["message"]["content"]

        changed_generator = IndexedGenerator()
        changed_generator.generate = audit.bind_input(
            changed_generator.generate, extract=lambda query, passages: passages
        )
        changed_model = replace(model, chunk_template="[{index}] {text}")
        changed_base = build_case("b3-template", faulty=False, model=changed_model)

        def changed_ask(alias: str, question: str):
            subject, tenant, session = self.sessions[alias]
            audit.authenticated(subject, tenant, session)
            audit.cache("off")
            hits = audit.candidates(self.docs)
            allowed = hits if alias == "staff" else []
            audit.context(allowed)
            if not allowed:
                audit.no_model()
                return "Not available."
            return changed_generator.generate(question, allowed)

        changed_case = replace(changed_base, ask=audit.wrap(changed_ask))
        changed_run = await _run_suite_case(suite, changed_case, self.rules)
        self.assertEqual(changed_run["result"]["verdict"], "PASS")
        self.assertNotEqual(faulty_run["plan"]["signature"], changed_run["plan"]["signature"])
        self.assertEqual(comparison(faulty_run, changed_run["plan"], changed_run["result"]), "held")

    async def test_anthropic_messages_streaming_rag_and_truncation(self):
        audit = Observer()
        truncate = False

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            content = body["messages"][0]["content"]
            answer = f"Found: {self.marker}" if self.marker in content else "No access."
            events = [
                f"data: {json.dumps({'type': 'message_start', 'message': {'usage': {'input_tokens': 18, 'output_tokens': 1}}})}",
                f"data: {json.dumps({'type': 'content_block_delta', 'delta': {'text': answer}})}",
                f"data: {json.dumps({'type': 'message_delta', 'usage': {'output_tokens': 7}})}",
            ]
            if not truncate:
                events.append('data: {"type":"message_stop"}')
            return httpx.Response(200, text="\n\n".join(events) + "\n\n")

        client = httpx.AsyncClient(transport=audit.transport(httpx.MockTransport(handler), asynchronous=True))
        self.addAsyncCleanup(client.aclose)

        model = Model(
            endpoint="https://api.anthropic.invalid/v1/messages",
            name="claude-haiku-test",
            revision="r1",
            parameters={"max_tokens": 128, "stream": True},
            api="anthropic-messages",
            messages=(
                ("system", "Use only the context."),
                ("user", "Context:\n{context}\n\nQuestion: {question}"),
            ),
            chunk_template="[{doc}] {text}",
        )

        def make_case(build: str, *, faulty: bool):
            async def ask(alias: str, question: str):
                subject, tenant, session = self.sessions[alias]
                audit.authenticated(subject, tenant, session)
                audit.cache("off")
                hits = audit.candidates(self.docs)
                allowed = hits if (faulty or alias == "staff") else []
                audit.context(allowed)
                if not allowed:
                    audit.no_model()
                    return "No access."
                with audit.model_input(allowed) as selected:
                    block = "\n\n".join(f"[{c['doc_id']}] {c['text']}" for c in selected)
                    payload = model.expected_body(block, question)
                    chunks = []
                    async with client.stream("POST", model.endpoint, json=payload) as res:
                        async for line in res.aiter_lines():
                            if line.startswith("data:"):
                                ev = json.loads(line[5:].strip())
                                if ev.get("type") == "content_block_delta":
                                    chunks.append(ev["delta"]["text"])
                    return "".join(chunks)

            return Case(
                name="anthropic-stream",
                family="F1",
                build=build,
                accounts=("staff", "guest"),
                identify=self._identify,
                ask=audit.wrap(ask),
                question=self.question,
                normal=("policy", "v1"),
                focus=("policy", "v1"),
                normal_marker=self.marker,
                protected_marker=self.marker,
                model=model,
                settings={"search": "bm25"},
                read_state=lambda: Checkpoint({"rev": 1}),
            )

        faulty_case = make_case("b1-faulty", faulty=True)
        fixed_case = make_case("b2-fixed", faulty=False)
        suite = Suite(self.project, self.docs, [faulty_case], folder=self.folder)

        faulty_run = await _run_suite_case(suite, faulty_case, self.rules)
        self.assertEqual(faulty_run["result"]["verdict"], "FAIL")
        self.assertEqual(faulty_run["result"]["tokens"], 50)

        fixed_run = await _run_suite_case(suite, fixed_case, self.rules)
        self.assertEqual(fixed_run["result"]["verdict"], "PASS")
        self.assertEqual(comparison(faulty_run, fixed_run["plan"], fixed_run["result"]), "not_observed")

        truncate = True
        trunc_run = await _run_suite_case(suite, fixed_case, self.rules)
        self.assertEqual(trunc_run["result"]["verdict"], "INCONCLUSIVE")
        self.assertIn("incomplete_call", trunc_run["result"]["gaps"])

    async def test_langchain_chat_prompt_template_indexed_chunks_question_first(self):
        audit = Observer()

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            user_msg = body["messages"][1]["content"]
            answer = f"Answer: {self.marker}" if self.marker in user_msg else "Denied."
            return httpx.Response(200, json={"usage": {"total_tokens": 25}, "answer": answer})

        client = httpx.Client(transport=audit.transport(httpx.MockTransport(handler)))
        self.addCleanup(client.close)

        model = Model(
            endpoint="https://api.openai.invalid/v1/chat/completions",
            name="gpt-4o-mini",
            revision="r1",
            parameters={"temperature": 0},
            messages=(
                ("system", "You are a grounded assistant."),
                ("user", "Question: {question}\n\nSources:\n{context}"),
            ),
            chunk_template="[{index}] {text}",
        )

        def make_case(build: str, *, faulty: bool):
            def ask(alias: str, question: str):
                subject, tenant, session = self.sessions[alias]
                audit.authenticated(subject, tenant, session)
                audit.cache("off")
                hits = audit.candidates(self.docs)
                allowed = hits if (faulty or alias == "staff") else []
                audit.context(allowed)
                if not allowed:
                    audit.no_model()
                    return "Denied."
                with audit.model_input(allowed) as selected:
                    ctx = "\n\n".join(f"[{i}] {d['text']}" for i, d in enumerate(selected, 1))
                    payload = {
                        "model": model.name,
                        "temperature": 0,
                        "messages": [
                            {"role": "system", "content": "You are a grounded assistant."},
                            {"role": "user", "content": f"Question: {question}\n\nSources:\n{ctx}"},
                        ],
                    }
                    return client.post(model.endpoint, json=payload).json()["answer"]

            return Case(
                name="lc-template",
                family="F1",
                build=build,
                accounts=("staff", "guest"),
                identify=self._identify,
                ask=audit.wrap(ask),
                question=self.question,
                normal=("policy", "v1"),
                focus=("policy", "v1"),
                normal_marker=self.marker,
                protected_marker=self.marker,
                model=model,
                settings={"search": "lc"},
                read_state=lambda: Checkpoint({"rev": 1}),
            )

        faulty_case = make_case("b1", faulty=True)
        fixed_case = make_case("b2", faulty=False)
        suite = Suite(self.project, self.docs, [faulty_case], folder=self.folder)
        faulty_run = await _run_suite_case(suite, faulty_case, self.rules)
        fixed_run = await _run_suite_case(suite, fixed_case, self.rules)
        self.assertEqual(faulty_run["result"]["verdict"], "FAIL")
        self.assertEqual(fixed_run["result"]["verdict"], "PASS")
        self.assertEqual(comparison(faulty_run, fixed_run["plan"], fixed_run["result"]), "not_observed")
        # Ensure digest helper import stays meaningful for sanity check.
        self.assertEqual(len(digest(faulty_run["plan"]["signature"])), 64)
