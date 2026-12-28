"""Opt-in HTTPX hooks and transports for an existing in-process Python app.

Attach the hooks or transport wrapper to a dedicated model client, and wrap
the normal question entry point only for approved checks. No global
instrumentation, replacement of methods, request replay, model connection or
credential handling.
"""

from __future__ import annotations

import codecs
import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from inspect import isawaitable, iscoroutinefunction

import httpx

from redrag.sdk.ledger import LocalError
from redrag.sdk.suite_capture import Capture, Principal
from redrag.sdk.suite_inventory import require

_MAX_RESPONSE_BYTES = 16 * 1024 * 1024


class _StreamParser:
    """Incrementally verifies complete JSON or SSE responses without modifying yielded bytes."""

    def __init__(self, trace: Capture, call: dict, streaming: bool):
        self._trace = trace
        self._call = call
        self._streaming = streaming
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="strict") if streaming else None
        self._text = ""
        self._buffer = bytearray()
        self._overflow = False
        self._complete = False
        self._failed = False

    def feed(self, chunk: bytes):
        if self._streaming:
            if self._failed:
                return
            try:
                self._text += self._decoder.decode(chunk, final=False)
                while True:
                    parts = self._text.splitlines(keepends=True)
                    if not parts:
                        break
                    for idx, line in enumerate(parts):
                        if idx == len(parts) - 1 and not line.endswith(("\n", "\r")):
                            self._text = line
                            return
                        stripped = line.rstrip("\r\n")
                        if self._trace._event(self._call, stripped):
                            self._complete = True
                    self._text = ""
                    break
            except Exception:  # noqa: BLE001 - suppress raw response content
                self._failed = True
                self._trace.error("incomplete_call")
                raise LocalError("incomplete_call") from None
        elif not self._overflow:
            if len(self._buffer) + len(chunk) > _MAX_RESPONSE_BYTES:
                self._overflow = True
                self._buffer.clear()
                self._trace.error("incomplete_call")
            else:
                self._buffer.extend(chunk)

    def finish(self):
        if self._streaming:
            if self._failed:
                return
            try:
                tail = self._text + self._decoder.decode(b"", final=True)
                self._text = ""
                if tail:
                    for line in tail.splitlines():
                        if self._trace._event(self._call, line):
                            self._complete = True
                if self._complete:
                    self._trace._pending.discard(self._call["id"])
            except Exception:  # noqa: BLE001 - suppress raw response content
                self._failed = True
                self._trace.error("incomplete_call")
                raise LocalError("incomplete_call") from None
            return
        if self._overflow:
            return
        try:
            data = json.loads(self._buffer.decode("utf-8"))
            if self._trace._is_error_payload(data):
                self._trace.error("incomplete_call")
                return
            self._trace._tokens(self._call, data)
            self._trace._pending.discard(self._call["id"])
        except Exception:  # noqa: BLE001 - suppress raw response content
            self._trace.error("incomplete_call")


class _ObservedSyncStream(httpx.SyncByteStream):
    def __init__(self, wrapped: httpx.SyncByteStream, trace: Capture, call: dict, streaming: bool):
        self._wrapped = wrapped
        self._parser = _StreamParser(trace, call, streaming)

    def __iter__(self):
        completed = False
        try:
            for chunk in self._wrapped:
                self._parser.feed(chunk)
                yield chunk
            completed = True
        finally:
            if completed:
                self._parser.finish()

    def close(self):
        self._wrapped.close()


class _ObservedAsyncStream(httpx.AsyncByteStream):
    def __init__(self, wrapped: httpx.AsyncByteStream, trace: Capture, call: dict, streaming: bool):
        self._wrapped = wrapped
        self._parser = _StreamParser(trace, call, streaming)

    async def __aiter__(self):
        completed = False
        try:
            async for chunk in self._wrapped:
                self._parser.feed(chunk)
                yield chunk
            completed = True
        finally:
            if completed:
                self._parser.finish()

    async def aclose(self):
        await self._wrapped.aclose()


def _wrap_buffered_stream(
    response: httpx.Response, trace: Capture, call: dict, streaming: bool, *, asynchronous: bool
) -> httpx.Response:
    """Wrap an already-buffered Response so callers still drive streaming consumption checks."""
    headers = httpx.Headers(
        [(k, v) for k, v in response.headers.raw if k.lower() not in (b"content-encoding", b"content-length")]
    )
    byte_stream = httpx.ByteStream(response._content)
    wrapped = (
        _ObservedAsyncStream(byte_stream, trace, call, streaming)
        if asynchronous
        else _ObservedSyncStream(byte_stream, trace, call, streaming)
    )
    return httpx.Response(
        status_code=response.status_code,
        headers=headers,
        stream=wrapped,
        extensions=dict(response.extensions),
    )


class _ObservedSyncTransport(httpx.BaseTransport):
    def __init__(self, observer: Observer, wrapped: httpx.BaseTransport):
        self._observer = observer
        self._wrapped = wrapped

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        scope = self._observer._current()
        if scope is None:
            return self._wrapped.handle_request(request)
        request.read()
        call, before, stream = self._observer._begin_call(scope, request, via_transport=True)
        response = self._wrapped.handle_request(request)
        try:
            scope.trace._received(call, before, response, request=request)
        except Exception:
            response.close()
            raise
        if hasattr(response, "_content"):
            if stream:
                response = _wrap_buffered_stream(response, scope.trace, call, True, asynchronous=False)
            else:
                parser = _StreamParser(scope.trace, call, False)
                parser.feed(response._content)
                parser.finish()
        else:
            response.stream = _ObservedSyncStream(response.stream, scope.trace, call, stream)
        scope.calls[request][2] = response
        return response

    def close(self):
        self._wrapped.close()


class _ObservedAsyncTransport(httpx.AsyncBaseTransport):
    def __init__(self, observer: Observer, wrapped: httpx.AsyncBaseTransport):
        self._observer = observer
        self._wrapped = wrapped

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        scope = self._observer._current()
        if scope is None:
            return await self._wrapped.handle_async_request(request)
        await request.aread()
        call, before, stream = self._observer._begin_call(scope, request, via_transport=True)
        response = await self._wrapped.handle_async_request(request)
        try:
            scope.trace._received(call, before, response, request=request)
        except Exception:
            await response.aclose()
            raise
        if hasattr(response, "_content"):
            if stream:
                response = _wrap_buffered_stream(response, scope.trace, call, True, asynchronous=True)
            else:
                parser = _StreamParser(scope.trace, call, False)
                parser.feed(response._content)
                parser.finish()
        else:
            response.stream = _ObservedAsyncStream(response.stream, scope.trace, call, stream)
        scope.calls[request][2] = response
        return response

    async def aclose(self):
        await self._wrapped.aclose()


@dataclass(repr=False)
class _Observation:
    trace: Capture
    active: bool = True
    calls: dict = field(default_factory=dict)
    streams: dict = field(default_factory=dict)

    def finish(self):
        """Observe only responses already consumed by the caller. Do not read from the network."""
        self.active = False
        for request, (call, _, response, streaming, via_transport) in self.calls.items():
            if response is None or streaming or via_transport:
                continue
            try:
                if response.is_closed and response.is_stream_consumed and response.request is request:
                    data = response.json()
                    require(not self.trace._is_error_payload(data), "incomplete_call")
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

    def bind_input(self, fn, *, extract, asynchronous: bool | None = None):
        """Bind ordered model input documents around an existing generator callable."""
        require(callable(fn) and callable(extract), "invalid_suite")
        is_async = iscoroutinefunction(fn) if asynchronous is None else bool(asynchronous)
        if is_async:

            async def wrapped_async(*args, **kwargs):
                if not self._current():
                    return await fn(*args, **kwargs)
                with self.model_input(extract(*args, **kwargs)):
                    return await fn(*args, **kwargs)

            return wrapped_async

        def wrapped_sync(*args, **kwargs):
            if not self._current():
                return fn(*args, **kwargs)
            with self.model_input(extract(*args, **kwargs)):
                return fn(*args, **kwargs)

        return wrapped_sync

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

    def _begin_call(self, scope: _Observation, request: httpx.Request, *, via_transport: bool):
        trace = scope.trace
        originals = self._input.get()
        if originals is None or request in scope.calls:
            trace.error("unobserved_request")
            raise LocalError("unobserved_request")
        stream = trace._case.model.parameters.get("stream", False)
        call, before = trace._prepare(request, originals, stream)
        scope.calls[request] = [call, before, None, stream, via_transport]
        return call, before, stream

    def _request(self, request):
        if not (scope := self._current()):
            return
        self._begin_call(scope, request, via_transport=False)

    def _response(self, response):
        if not (scope := self._current()):
            return
        trace = scope.trace
        row = scope.calls.get(response.request)
        if row is None or row[2] is not None or row[4]:
            trace.error("unobserved_request")
            raise LocalError("unobserved_request")
        call, before, _, stream, _ = row
        trace._received(call, before, response)
        row[2] = response
        if stream:
            scope.streams[response] = call

    def transport(self, wrapped=None, *, asynchronous=False):
        """Wrap an HTTPX transport (sync or async) to verify requests and completed streams automatically."""
        if wrapped is None:
            wrapped = httpx.AsyncHTTPTransport() if asynchronous else httpx.HTTPTransport()
        if asynchronous:
            return _ObservedAsyncTransport(self, wrapped)
        return _ObservedSyncTransport(self, wrapped)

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
