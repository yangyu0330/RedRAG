"""A model client's existing request path, with request-local policy evidence."""

import asyncio
import json
import unittest
from dataclasses import replace
from types import SimpleNamespace

import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from test_suite_web import App

from redrag.sdk.ledger import LocalError
from redrag.sdk.linked_capture import Device
from redrag.sdk.suite_capture import Capture
from redrag.sdk.suite_inventory import Corpus
from redrag.sdk.suite_observer import Observer


class ObserverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.device = Device("f" * 32, b"k" * 32, ec.generate_private_key(ec.SECP256R1()))
        self.app = App("F1")
        self.corpus = Corpus(self.device, self.app.sources)
        self.case = self.app.case()
        self.observer = Observer()
        self.wire = []

    def trace(self, stream=False):
        model = replace(self.case.model, parameters={"stream": stream})
        case = replace(self.case, model=model, max_calls=2)
        return Capture(self.corpus, self.device.key("suite-v1"), case, {"operation": "fake"}, "control")

    def service(self, request):
        self.wire.append(request.content)
        if json.loads(request.content)["stream"]:
            return httpx.Response(200, text='data: {"usage":{"total_tokens":96}}\n\ndata: [DONE]\n\n')
        return httpx.Response(200, json={"answer": "normal-18283", "usage": {"total_tokens": 100}})

    def payload(self, docs, stream=False):
        return {
            "model": "example",
            "stream": stream,
            "messages": [
                {"role": "system", "content": "\n\n".join(s["text"] for s in docs)},
                {"role": "user", "content": self.case.question},
            ],
        }

    def select(self, actor):
        audit = self.observer
        audit.authenticated(actor, "example", actor)
        rows = audit.candidates(self.app.rows)
        audit.cache("off")
        self.assertIs(self.app.rows, rows)
        return audit.context(rows[:2])

    async def test_normal_traffic_is_unchanged_and_reordered_calls_are_bound_per_ordinal(self):
        audit = self.observer
        captured = []
        previous = {"response": [lambda response: captured.append(response.status_code)]}
        with httpx.Client(
            transport=httpx.MockTransport(self.service), event_hooks=audit.hooks(existing=previous)
        ) as client:

            def ask(actor, question):
                rows = self.select(actor)
                for docs in (rows[::-1], rows[:1]):
                    with audit.model_input(docs) as selected:
                        response = client.post(self.case.model.endpoint, json=self.payload(selected))
                return response.json()["answer"]

            original = ask("admin", self.case.question)
            trace = self.trace()
            result = await audit.wrap(ask)("admin", self.case.question, trace)
            trace.returned(result)
            self.assertEqual(original, result)
            self.assertFalse(trace.data["errors"])
            calls = trace.data["calls"]
            self.assertEqual([c["tokens"] for c in calls], [100, 100])
            self.assertEqual([[row[1] for row in x["refs"]] for x in calls], [["v1", "v2"], ["v2"]])
            self.assertEqual(self.wire[:2], self.wire[2:])
            self.assertEqual(captured, [200] * 4)
            self.assertEqual(len(previous["response"]), 1)
            client.post(self.case.model.endpoint, json=self.payload([]))
            self.assertEqual(len(trace.data["calls"]), 2)

    async def test_missing_input_and_substituted_source_do_not_send_or_get_retried(self):
        audit = self.observer
        with httpx.Client(transport=httpx.MockTransport(self.service), event_hooks=audit.hooks()) as client:

            def missing(actor, question):
                rows = self.select(actor)
                client.post(self.case.model.endpoint, json=self.payload(rows))

            def mismatch(actor, question):
                rows = self.select(actor)
                with audit.model_input(rows[:1]):
                    client.post(self.case.model.endpoint, json=self.payload(rows[1:]))

            for ask, code in ((missing, "unobserved_request"), (mismatch, "unmatched_context")):
                trace = self.trace()
                with self.assertRaisesRegex(LocalError, code):
                    await audit.wrap(ask)("admin", "q", trace)
                self.assertIn(code, trace.data["errors"])
            self.assertFalse(self.wire)

    async def test_concurrent_client_calls_never_share_boundaries_or_consume_other_responses(self):
        audit = self.observer
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(self.service), event_hooks=audit.hooks(asynchronous=True)
        ) as client:

            async def ask(actor, question):
                docs = self.select(actor)[int(actor) : int(actor) + 1]
                with audit.model_input(docs) as sources:
                    await asyncio.sleep(0)
                    response = await client.post(self.case.model.endpoint, json=self.payload(sources))
                return response.json()["answer"]

            traces = [self.trace(), self.trace()]
            await asyncio.gather(*(audit.wrap(ask)(str(i), "q", t) for i, t in enumerate(traces)))
            self.assertEqual([t.data["calls"][0]["refs"][0][1] for t in traces], ["v2", "v1"])
            self.assertNotEqual(traces[0].data["session"], traces[1].data["session"])

    async def test_partial_stream_and_error_caught_by_the_app_stay_incomplete(self):
        audit = self.observer
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(self.service), event_hooks=audit.hooks(asynchronous=True)
        ) as client:

            async def ask(actor, question):
                docs = self.select(actor)
                with audit.model_input(docs) as sources:
                    async with client.stream(
                        "POST", self.case.model.endpoint, json=self.payload(sources, True)
                    ) as res:
                        async for line in audit.async_lines(res):
                            if question == "interrupt" and line:
                                break
                return "normal-18283"

            for question in ("ok", "interrupt"):
                trace = self.trace(True)
                trace.returned(await audit.wrap(ask)("admin", question, trace))
                self.assertEqual("incomplete_call" in trace.data["errors"], question == "interrupt")
                self.assertEqual(trace.data["calls"][0]["tokens"], 96)

        def fail(req):
            return httpx.Response(503)

        with httpx.Client(transport=httpx.MockTransport(fail), event_hooks=audit.hooks()) as client:

            def recover(actor, question):
                with audit.model_input(self.select(actor)) as rows:
                    try:
                        client.post(self.case.model.endpoint, json=self.payload(rows))
                    except LocalError:
                        return "fallback"

            trace = self.trace()
            trace.returned(await audit.wrap(recover)("admin", "test", trace))
            self.assertIn("incomplete_call", trace.data["errors"])
            self.assertFalse(trace.data["calls"][0]["received"])

    async def test_deferred_task_cannot_send_a_model_request_after_return(self):
        audit = self.observer
        gate = asyncio.Event()
        state = SimpleNamespace()
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(self.service), event_hooks=audit.hooks(asynchronous=True)
        ) as client:

            async def ask(actor, question):
                self.select(actor)

                async def later():
                    await gate.wait()
                    await client.post(self.case.model.endpoint, json=self.payload([]))

                state.task = asyncio.create_task(later())
                return "early"

            trace = self.trace()
            await audit.wrap(ask)("admin", "test", trace)
            gate.set()
            with self.assertRaisesRegex(LocalError, "unobserved_request"):
                await state.task
        self.assertFalse(self.wire)
        self.assertIsNone(trace.data["calls"])

    async def test_transport_sync_and_async_handle_json_and_sse_without_lines_helper(self):
        audit = self.observer
        wrapped_sync = audit.transport(httpx.MockTransport(self.service))
        with httpx.Client(transport=wrapped_sync) as client:

            def ask_sync(actor, question):
                rows = self.select(actor)
                with audit.model_input(rows[:1]) as selected:
                    res = client.post(self.case.model.endpoint, json=self.payload(selected))
                return res.json()["answer"]

            # Normal traffic outside wrap is unchanged.
            plain = client.post(self.case.model.endpoint, json=self.payload([]))
            self.assertEqual(plain.status_code, 200)
            trace = self.trace(False)
            out = await audit.wrap(ask_sync)("admin", self.case.question, trace)
            trace.returned(out)
            self.assertEqual(trace.data["errors"], [])
            self.assertEqual(trace.data["calls"][0]["tokens"], 100)
            self.assertEqual(trace.data["calls"][0]["refs"][0][1], "v2")

        wrapped_async = audit.transport(httpx.MockTransport(self.service), asynchronous=True)
        async with httpx.AsyncClient(transport=wrapped_async) as client:

            async def ask_stream(actor, question):
                rows = self.select(actor)
                with audit.model_input(rows[:1]) as selected:
                    async with client.stream(
                        "POST", self.case.model.endpoint, json=self.payload(selected, True)
                    ) as res:
                        async for line in res.aiter_lines():
                            if question == "cut" and line:
                                break
                return "normal-18283"

            ok_trace = self.trace(True)
            ok_trace.returned(await audit.wrap(ask_stream)("admin", "ok", ok_trace))
            self.assertEqual(ok_trace.data["errors"], [])
            self.assertEqual(ok_trace.data["calls"][0]["tokens"], 96)

            cut_trace = self.trace(True)
            cut_trace.returned(await audit.wrap(ask_stream)("admin", "cut", cut_trace))
            self.assertIn("incomplete_call", cut_trace.data["errors"])

    async def test_transport_anthropic_sse_records_tokens_and_rejects_truncation(self):
        from redrag.sdk.suite_capture import Model

        audit = self.observer
        sse = (
            'data: {"type":"message_start","message":{"usage":{"input_tokens":12,"output_tokens":1}}}\n\n'
            'data: {"type":"message_delta","usage":{"output_tokens":9}}\n\n'
            'data: {"type":"message_stop"}\n\n'
        )
        truncated = (
            'data: {"type":"message_start","message":{"usage":{"input_tokens":12,"output_tokens":1}}}\n\n'
        )
        model = Model(
            endpoint=self.case.model.endpoint,
            name="claude-test",
            revision="r1",
            parameters={"max_tokens": 64, "stream": True},
            api="anthropic-messages",
            messages=(("system", "Stay grounded."), ("user", "{context}\n{question}")),
        )
        case = replace(self.case, model=model)
        calls = 0

        def handler(request):
            nonlocal calls
            calls += 1
            return httpx.Response(200, text=sse if calls == 1 else truncated)

        async with httpx.AsyncClient(
            transport=audit.transport(httpx.MockTransport(handler), asynchronous=True)
        ) as client:

            async def ask(actor, question):
                rows = self.select(actor)
                with audit.model_input(rows[:1]) as selected:
                    payload = model.expected_body(selected[0]["text"], question)
                    async with client.stream("POST", model.endpoint, json=payload) as res:
                        _ = [line async for line in res.aiter_lines()]
                return "normal-18283"

            t1 = Capture(self.corpus, self.device.key("suite-v1"), case, {"operation": "ok"}, "control")
            t1.returned(await audit.wrap(ask)("admin", case.question, t1))
            self.assertEqual(t1.data["errors"], [])
            self.assertEqual(t1.data["calls"][0]["tokens"], 21)

            t2 = Capture(self.corpus, self.device.key("suite-v1"), case, {"operation": "bad"}, "control")
            t2.returned(await audit.wrap(ask)("admin", case.question, t2))
            self.assertIn("incomplete_call", t2.data["errors"])

    async def test_transport_rejects_missing_input_mismatch_double_instrumentation_and_deferred_task(self):
        audit = self.observer
        self.wire.clear()
        with httpx.Client(transport=audit.transport(httpx.MockTransport(self.service))) as client:

            def missing(actor, question):
                self.select(actor)
                client.post(self.case.model.endpoint, json=self.payload(self.app.rows[:1]))

            def mismatch(actor, question):
                rows = self.select(actor)
                with audit.model_input(rows[:1]):
                    client.post(self.case.model.endpoint, json=self.payload(rows[1:]))

            for ask, code in ((missing, "unobserved_request"), (mismatch, "unmatched_context")):
                trace = self.trace(False)
                with self.assertRaisesRegex(LocalError, code):
                    await audit.wrap(ask)("admin", "q", trace)
                self.assertIn(code, trace.data["errors"])
            self.assertFalse(self.wire)

        # Combining hooks() and transport() on the same client must be rejected.
        with httpx.Client(
            transport=audit.transport(httpx.MockTransport(self.service)),
            event_hooks=audit.hooks(),
        ) as client:

            def doubled(actor, question):
                rows = self.select(actor)
                with audit.model_input(rows[:1]) as selected:
                    client.post(self.case.model.endpoint, json=self.payload(selected))

            trace = self.trace(False)
            with self.assertRaisesRegex(LocalError, "unobserved_request"):
                await audit.wrap(doubled)("admin", "q", trace)
            self.assertFalse(self.wire)

        # Deferred background task after ask returns must fail before sending.
        gate = asyncio.Event()
        holder = SimpleNamespace()
        async with httpx.AsyncClient(
            transport=audit.transport(httpx.MockTransport(self.service), asynchronous=True)
        ) as client:

            async def deferred(actor, question):
                self.select(actor)

                async def later():
                    await gate.wait()
                    await client.post(self.case.model.endpoint, json=self.payload([]))

                holder.task = asyncio.create_task(later())
                return "early"

            trace = self.trace(False)
            await audit.wrap(deferred)("admin", "q", trace)
            gate.set()
            with self.assertRaisesRegex(LocalError, "unobserved_request"):
                await holder.task
        self.assertFalse(self.wire)

    async def test_bind_input_wraps_sync_and_async_generators_without_touching_normal_traffic(self):
        audit = self.observer
        extract_calls = 0

        def extract(query, docs):
            nonlocal extract_calls
            extract_calls += 1
            return docs

        with httpx.Client(transport=audit.transport(httpx.MockTransport(self.service))) as client:
            raw_sync = lambda q, docs: client.post(self.case.model.endpoint, json=self.payload(docs)).json()[
                "answer"
            ]
            bound_sync = audit.bind_input(raw_sync, extract=extract)

            # Outside wrap: extract is never called.
            self.assertEqual(bound_sync(self.case.question, self.app.rows[:1]), "normal-18283")
            self.assertEqual(extract_calls, 0)

            def ask_sync(actor, question):
                rows = self.select(actor)
                return bound_sync(question, rows[:1])

            trace = self.trace(False)
            trace.returned(await audit.wrap(ask_sync)("admin", self.case.question, trace))
            self.assertEqual(extract_calls, 1)
            self.assertEqual(trace.data["errors"], [])
            self.assertEqual(trace.data["calls"][0]["refs"][0][1], "v2")

        async with httpx.AsyncClient(
            transport=audit.transport(httpx.MockTransport(self.service), asynchronous=True)
        ) as client:

            async def raw_async(query, docs):
                res = await client.post(self.case.model.endpoint, json=self.payload(docs))
                return res.json()["answer"]

            bound_async = audit.bind_input(raw_async, extract=extract)

            async def ask_async(actor, question):
                rows = self.select(actor)
                return await bound_async(question, rows[:1])

            trace = self.trace(False)
            trace.returned(await audit.wrap(ask_async)("admin", self.case.question, trace))
            self.assertEqual(extract_calls, 2)
            self.assertEqual(trace.data["errors"], [])
            self.assertEqual(trace.data["calls"][0]["refs"][0][1], "v2")
