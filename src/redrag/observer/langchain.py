"""Opt-in OpenInference LangChain observation using a dedicated OTel provider.

Only LLM span parentage and counts are retained. The installed processor does
not export or retain raw OpenInference spans or their attributes.
"""

from __future__ import annotations

from contextlib import contextmanager
import threading
from typing import Iterator

from openinference.instrumentation import TraceConfig
from openinference.instrumentation.langchain import LangChainInstrumentor
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider

from redrag.observer.evidence import EvidenceSession


class _Counts(SpanProcessor):
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._roots: dict[tuple[int, int], object] = {}
        self._parents: dict[tuple[int, int], object] = {}
        self._calls: dict[tuple[int, int], tuple[object, str]] = {}
        self._counts: dict[object, dict[str, int]] = {}
        self._unmapped: set[object] = set()

    def register_root(self, trace_id: int, span_id: int, token: object) -> None:
        with self._lock:
            self._roots[(trace_id, span_id)] = token
            self._parents[(trace_id, span_id)] = token
            self._counts[token] = {}

    def register_call(self, trace_id: int, span_id: int, token: object, call_id: str) -> None:
        with self._lock:
            self._calls[(trace_id, span_id)] = (token, call_id)
            self._parents[(trace_id, span_id)] = token

    def on_start(self, span, parent_context=None) -> None:
        if span.parent is None:
            return
        key = (span.context.trace_id, span.parent.span_id)
        with self._lock:
            token = self._parents.get(key)
            if token is not None:
                self._parents[(span.context.trace_id, span.context.span_id)] = token

    def on_end(self, span) -> None:
        if span.parent is None or span.instrumentation_scope.name != "openinference.instrumentation.langchain" or span.attributes.get("openinference.span.kind") != "LLM":
            return
        key = (span.context.trace_id, span.parent.span_id)
        with self._lock:
            token = self._parents.get(key)
            if token is None or token not in self._counts:
                return
            association = self._calls.get(key)
            if association is None or association[0] is not token:
                self._unmapped.add(token)
                return
            call_id = association[1]
            counts = self._counts[token]
            counts[call_id] = counts.get(call_id, 0) + 1

    def take(self, token: object) -> tuple[set[str], bool]:
        with self._lock:
            counts = self._counts.pop(token, {})
            unmatched = token in self._unmapped
            self._unmapped.discard(token)
            self._roots = {key: value for key, value in self._roots.items() if value is not token}
            self._parents = {key: value for key, value in self._parents.items() if value is not token}
            self._calls = {key: value for key, value in self._calls.items() if value[0] is not token}
            return {key for key, count in counts.items() if count == 1}, unmatched

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


class LangChainObservation:
    """Install once per process, without replacing the global tracer provider.

    OpenInference's instrumentor wraps LangChain callback-manager creation for
    the process, so an existing OpenInference installation is a conflict; it is
    never silently replaced or uninstalled by this class.
    """

    _installation_lock = threading.RLock()

    def __init__(self) -> None:
        with self._installation_lock:
            self._install()

    def _install(self) -> None:
        self._instrumentor = LangChainInstrumentor()
        if self._instrumentor.is_instrumented_by_opentelemetry:
            raise RuntimeError("LangChain OpenInference is already instrumented")
        self._processor = _Counts()
        self._provider = TracerProvider()
        self._provider.add_span_processor(self._processor)
        self._tracer = self._provider.get_tracer("redrag.observer")
        self._active = 0
        self._lock = threading.RLock()
        self._closed = False
        self._instrumentor.instrument(
            tracer_provider=self._provider,
            config=TraceConfig(
                hide_inputs=True, hide_outputs=True, hide_llm_invocation_parameters=True,
                hide_llm_tools=True, hide_input_messages=True, hide_output_messages=True,
                hide_input_text=True, hide_output_text=True, hide_embeddings_vectors=True,
                hide_embeddings_text=True, hide_prompts=True, hide_choices=True, hide_retrieval_documents=True,
            ),
        )
        owned = getattr(self._instrumentor, "_tracer", None)
        tracer = getattr(owned, "_tracer", None)
        if not self._instrumentor.is_instrumented_by_opentelemetry or getattr(tracer, "span_processor", None) is not self._provider._active_span_processor:
            self._provider.shutdown()
            raise RuntimeError("LangChain OpenInference could not be installed")
        self._owned_tracer = owned

    @contextmanager
    def request(self, evidence: EvidenceSession) -> Iterator["ObservedRequest"]:
        with self._lock:
            if self._closed:
                raise RuntimeError("Observation is closed")
            self._active += 1
        token = object()
        root_scope = self._tracer.start_as_current_span("redrag.request")
        request = ObservedRequest(self, evidence, token, root_scope)
        try:
            span = root_scope.__enter__()
            request._root_active = True
            context = span.get_span_context()
            self._processor.register_root(context.trace_id, context.span_id, token)
            yield request
        finally:
            request._end_root()
            if not request._finished:
                self._processor.take(token)
            with self._lock:
                self._active -= 1

    def close(self) -> None:
        with self._installation_lock, self._lock:
            if self._active:
                raise RuntimeError("Observation has active requests")
            if not self._closed:
                if getattr(self._instrumentor, "_tracer", None) is self._owned_tracer and self._instrumentor.is_instrumented_by_opentelemetry:
                    self._instrumentor.uninstrument()
                self._provider.shutdown()
                self._closed = True


class ObservedRequest:
    def __init__(self, observation: LangChainObservation, evidence: EvidenceSession, token: object, root_scope) -> None:
        self._observation = observation
        self.evidence = evidence
        self._token = token
        self._finished = False
        self._root_scope = root_scope
        self._root_active = False
        self._models_active = 0
        self._lock = threading.RLock()

    def _end_root(self) -> None:
        if self._root_active:
            self._root_active = False
            self._root_scope.__exit__(None, None, None)

    @contextmanager
    def model(self, call_id: str) -> Iterator[None]:
        with self._lock:
            if self._finished or not self._root_active:
                raise RuntimeError("Request observation is not active")
            self._models_active += 1
        try:
            self.evidence.model_start(call_id)
            with self._observation._tracer.start_as_current_span("redrag.model") as span:
                context = span.get_span_context()
                self._observation._processor.register_call(context.trace_id, context.span_id, self._token, call_id)
                try:
                    yield
                except BaseException:
                    self.evidence.model_end(call_id, completed=False)
                    raise
                else:
                    self.evidence.model_end(call_id, completed=True)
        finally:
            with self._lock:
                self._models_active -= 1

    def finish(self, *, pipeline_completed: bool) -> dict:
        with self._lock:
            if self._finished or not self._root_active or self._models_active:
                raise RuntimeError("Request observation has not finished all calls")
            self._finished = True
        self._end_root()
        try:
            flushed = self._observation._provider.force_flush(timeout_millis=5000)
        except Exception:
            flushed = False
        calls, untracked = self._observation._processor.take(self._token)
        return self.evidence.finish(pipeline_completed=pipeline_completed, flush_confirmed=flushed, observed_calls=calls, untracked_calls=untracked)
