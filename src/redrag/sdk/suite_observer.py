"""Opt-in HTTPX hooks for an existing in-process Python app.

Attach the hooks to a dedicated model client, and wrap the normal question
entry point only for approved checks. No global instrumentation, replacement
of methods, request replay, model connection or credential handling.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from inspect import isawaitable

from redrag.sdk.ledger import LocalError
from redrag.sdk.suite_capture import Capture, Principal
from redrag.sdk.suite_inventory import require


@dataclass(repr=False)
class _Observation:
    trace: Capture
    active: bool = True
    calls: dict = field(default_factory=dict)
    streams: dict = field(default_factory=dict)

    def finish(self):
        """Observe only responses already consumed by the caller. Do not read from the network."""
        self.active = False
        for request, (call, _, response, streaming) in self.calls.items():
            if response is None or streaming:
                continue
            try:
                if response.is_closed and response.is_stream_consumed and response.request is request:
                    data = response.json()
                    require(isinstance(data, dict) and not data.get("error"), "incomplete_call")
                    self.trace._tokens(call, data)
                    self.trace._pending.discard(call["id"])
            except Exception:  # noqa: BLE001 - suppress raw response details
                self.trace.error("incomplete_call")
        if self.trace._pending:
            self.trace.error("incomplete_call")
        self.calls.clear()
        self.streams.clear()


class Observer:
    """Context-local integration. In ordinary traffic callbacks just return their inputs."""

    def __init__(self):
        self._scope = ContextVar("redrag_check", default=None)
        self._input = ContextVar("redrag_model_sources", default=None)

    def wrap(self, ask):
        """Adapt an existing sync or async (account, question) entry point to Case.ask."""

        async def run(account, question, trace):
            require(self._scope.get() is None, "unobserved_request")
            current = _Observation(trace)
            token = self._scope.set(current)
            try:
                value = ask(account, question)
                return await value if isawaitable(value) else value
            finally:
                try:
                    current.finish()
                finally:
                    self._scope.reset(token)

        run.redrag_observer = "httpx-hooks-1"
        return run

    def _current(self):
        state = self._scope.get()
        if state is not None:
            # A background task that outlives a check must not run the model later.
            require(state.active, "unobserved_request")
        return state

    def authenticated(self, subject, tenant, session):
        if current := self._current():
            current.trace.authenticated(Principal(subject, tenant, session))

    def cache(self, mode, **details):
        if current := self._current():
            current.trace.cache(mode, **details)

    def no_model(self):
        if current := self._current():
            current.trace.no_model()

    def _documents(self, stage, documents):
        if current := self._current():
            require(isinstance(documents, (tuple, list)), "unregistered_source")
            getattr(current.trace, stage)(documents)
        return documents

    def candidates(self, documents):
        return self._documents("candidates", documents)

    def context(self, documents):
        return self._documents("context", documents)

    def originals(self, documents):
        return self._documents("original", documents)

    def citations(self, documents):
        return self._documents("citation", documents)

    @contextmanager
    def model_input(self, documents):
        """Bind the actual ordered input for one or more identical sends. No inference from search hits."""
        if not self._current():
            yield documents
            return
        require(isinstance(documents, (tuple, list)), "unregistered_source")
        snapshot = tuple(documents)
        token = self._input.set(snapshot)
        try:
            yield snapshot
        finally:
            self._input.reset(token)

    def _request(self, request):
        if not (scope := self._current()):
            return
        trace = scope.trace
        originals = self._input.get()
        if originals is None or request in scope.calls:
            trace.error("unobserved_request")
            raise LocalError("unobserved_request")
        stream = trace._case.model.parameters.get("stream", False)
        call, before = trace._prepare(request, originals, stream)
        scope.calls[request] = [call, before, None, stream]

    def _response(self, response):
        if not (scope := self._current()):
            return
        trace = scope.trace
        row = scope.calls.get(response.request)
        if row is None or row[2] is not None:
            trace.error("unobserved_request")
            raise LocalError("unobserved_request")
        call, before, _, stream = row
        trace._received(call, before, response)
        row[2] = response
        if stream:
            scope.streams[response] = call

    def hooks(self, *, asynchronous=False, existing=None):
        """Install once at HTTPX model-client construction, preserving existing hook order."""
        hooks = {kind: list((existing or {}).get(kind, ())) for kind in ("request", "response")}

        async def request(req):
            self._request(req)

        async def response(res):
            self._response(res)

        hooks["request"].append(request if asynchronous else self._request)
        hooks["response"].append(response if asynchronous else self._response)
        return hooks

    def _line(self, response, line):
        if not (scope := self._current()):
            return
        trace = scope.trace
        call = scope.streams.get(response)
        if call is None:
            trace.error("unobserved_request")
            raise LocalError("unobserved_request")
        if trace._event(call, line):
            trace._pending.discard(call["id"])

    def lines(self, response):
        """Use in place of response.iter_lines() on a streaming model connection."""
        for line in response.iter_lines():
            self._line(response, line)
            yield line

    async def async_lines(self, response):
        async for line in response.aiter_lines():
            self._line(response, line)
            yield line
