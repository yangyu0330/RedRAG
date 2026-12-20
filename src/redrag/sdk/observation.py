"""Passive local observation of a single existing application request.

No HTTP client, monkeypatching, model invocation, or LLM response text export.
The authenticated app hook, source loader and provider response hook are the
trusted boundary. LangChain callbacks alone are readiness signals only.
"""

from __future__ import annotations

from collections.abc import Iterator
import hashlib
import hmac
import json
from threading import RLock
from weakref import WeakSet

from redrag.core.provenance import REVISION, canonical, digest, normalize_envelope, sign_record
from redrag.sdk.catalog import document_fields, document_text
from redrag.sdk.ledger import LocalError, fingerprint


ADAPTER = "redrag-local-text-chat-1"
_MAX_CALLS = 64
_RESPONSE_LOCK = RLock()
_USED = WeakSet()


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _invalid(_):
    raise ValueError


def _json(raw):
    if type(raw) is not bytes or not 1 <= len(raw) <= 1048576:
        raise ValueError
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid)


def _receipt(response, key: bytes, pending: tuple, question: str) -> tuple[str, str, str | None]:
    """Check the *completed* response from the app's existing HTTPX transport.

    The only supported shape is non-streaming plain chat with a tracked
    system message and the original user question. No headers are inspected.
    """
    from httpx import Response

    if not isinstance(response, Response) or response.status_code != 200 or response.history:
        raise ValueError
    request = response.request
    # Duplicate references in this Python process do not establish a fresh
    # call. Weak references never keep the app's headers or content alive.
    with _RESPONSE_LOCK:
        if response in _USED or request in _USED:
            raise ValueError
        _USED.update((request, response))
    if request.method != "POST":
        raise ValueError
    raw = request.content
    body = _json(raw)
    if type(body) is not dict or not set(body) <= {
        "model", "messages", "stream", "temperature", "top_p", "max_tokens", "seed",
        "max_completion_tokens", "frequency_penalty", "presence_penalty", "store", "reasoning_effort",
    }:
        raise ValueError
    if (body.get("stream", False) is not False or body.get("store", False) is not False
            or type(body.get("model")) is not str or not body["model"]):
        raise ValueError
    messages = body.pop("messages")
    if type(messages) is not list or len(messages) != 2 or messages[1] != {"role": "user", "content": question}:
        raise ValueError
    first = messages[0]
    if type(first) is not dict or set(first) != {"role", "content"} or first["role"] != "system":
        raise ValueError
    if not isinstance(first["content"], str):
        raise ValueError
    if not hmac.compare_digest(pending[0], fingerprint(key, "rendered-message", first["content"])):
        raise ValueError
    result = _json(response.content)
    if type(result) is not dict or result.get("error") is not None:
        raise ValueError
    answer = result["choices"][0]["message"]
    if type(answer.get("content")) is not str or answer.get("role") != "assistant":
        raise ValueError
    # Keep the provider, model parameters and formatting as a local keyed
    # comparison reference, not as user-facing metadata.
    # Some providers resolve an alias to a specific version in the response.
    config = fingerprint(key, "transport", [
        str(request.url), body, pending[2], result.get("model"), result.get("system_fingerprint"),
    ])
    original = None
    if (len(result["choices"]) == 1 and result["choices"][0].get("finish_reason") == "stop"
            and not answer.get("tool_calls") and not answer.get("function_call")
            and len(answer["content"]) <= 16000):
        original = answer["content"]
    return hmac.new(key, b"redrag-source-request-1\0" + raw, hashlib.sha256).hexdigest(), config, original


class Observation:
    def __init__(self, ledger, sample, question, catalog, revision, *, answer_check=None, privacy=None, review=False):
        self._lock = RLock()
        self._key = ledger.key("observation")
        self._question = question
        self._catalog = catalog
        self._sample = sample
        self._pending = None
        self._calls = []
        self._events = []
        self._event_bytes = 0
        self._closed = False
        self._candidates = set()
        self._signals = set()
        if catalog is not None and not catalog._unchanged():
            self._signals.add("catalog_changed")
        self._provider = []
        self._answer_check = answer_check
        self._privacy = privacy
        self._review = review
        self._generation = self._final = self._retrieved = None
        self._too_long = self._duplicate = self._search_seen = False
        self._answer_seen = False
        self._answer_received = False
        self._annotations = privacy.review(question, None) if privacy else None
        self._matched = None
        self._llm_started = self._llm_ended = 0
        self._lc = None
        self.result = None
        scope = sample["scope"]
        self._refs = dict(revision=REVISION, scope=scope, identity=sample["identity"],
                          profile=sample["profile"], question=sample["question"],
                          conditions=sample["conditions"], versions={
                              "app_version": sample["app"] or "unreported",
                              "dataset_version": sample["dataset"] or "unreported",
                              "policy_revision": revision, "observer_version": ADAPTER,
                          })

    def _check(self):
        if self._closed:
            raise LocalError("observation_closed")

    def _record(self, kind, docs, outcome, *, call=None, request=None, complete=True):
        self._check()
        if len(self._events) >= 128:
            self._signals.add("observation_limit")
            return
        if len(docs) > 128:
            self._signals.add("observation_limit")
            complete = False
            docs = docs[:128]
        record = sign_record({
            **self._refs, "seq": len(self._events) + 1, "kind": kind, "call_id": call, "request": request,
            "documents": docs, "outcome": outcome, "complete": complete,
        }, self._key)
        # Reserve space in the v3 64 KiB envelope for the signed closure.
        # Earlier observations survive even if a later call exceeds the limit.
        size = len(canonical(record))
        if self._event_bytes + size > 50 * 1024:
            self._signals.add("observation_limit")
            return
        self._events.append(record)
        self._event_bytes += size

    def candidates(self, documents):
        """Optional search diagnostic. Candidates never count as policy use."""
        with self._lock:
            self._check()
            # This optional list is only a retrieval diagnostic. Bind original
            # objects, drop partial or multiple searches, never count them as use.
            track = self._review and not self._search_seen and self._catalog is not None
            self._search_seen = True
            self._retrieved = None
            rows = []
            if isinstance(documents, Iterator):
                self._signals.add("candidate_iterator")
                return
            for document in documents:
                try:
                    if len(self._candidates) >= 128 or len(rows) >= 128:
                        self._signals.add("candidate_limit")
                        track = False
                        break
                    fields = document_fields(document)
                    self._candidates.add(fields[:2])
                    if track:
                        self._catalog._resolve(document)
                        rows.append(fields)
                except LocalError:
                    track = False
                    self._signals.add("candidate_id_missing")
            if track:
                self._retrieved = tuple(rows)

    def context(self, documents):
        """Record objects actually handed on after the app's own policy step."""
        with self._lock:
            self._check()
            if isinstance(documents, Iterator):
                self._signals.add("context_iterator")
                return
            facts, complete = [], True
            for document in documents:
                try:
                    if self._catalog is None:
                        raise LocalError("no_catalog")
                    row, text = self._catalog._resolve(document)
                    facts.append(dict(source=row, source_range=[0, len(text)], input_range=None,
                                      fingerprint=None, transform="exact"))
                except LocalError:
                    complete = False
                    self._signals.add("unbound_context")
            self._record("context_read", facts, "observed", complete=complete)

    def render(self, documents, *, prefix="", separator="\n", suffix="") -> str:
        """Equivalent to prefix + separator.join(texts) + suffix, preserving lineage.

        Use only for the app's existing plain join formatter, with fixed
        non-document literals. A prepared message is not a delivered input.
        """
        with self._lock:
            self._check()
            if self._pending is not None:
                self._missing("unknown")
            chunks, facts, position = [], [], len(prefix)
            complete = True
            for document in documents:
                text = document_text(document)
                if chunks:
                    position += len(separator)
                try:
                    if self._catalog is None:
                        raise LocalError("no_catalog")
                    row, original = self._catalog._resolve(document)
                    if text != original or position + len(text) > 1048576:
                        raise LocalError("unbound_source")
                    facts.append(dict(source=row, source_range=[0, len(text)],
                                      input_range=[0, position, position + len(text)], transform="exact",
                                      fingerprint=fingerprint(self._key, "model-content", text)))
                except LocalError:
                    complete = False
                    self._signals.add("unbound_input")
                chunks.append(text)
                position += len(text)
            rendered = prefix + separator.join(chunks) + suffix
            self._pending = (fingerprint(self._key, "rendered-message", rendered), facts,
                             fingerprint(self._key, "format", [prefix, separator, suffix]), complete)
            return rendered

    def _missing(self, outcome):
        self._pending = None
        if len(self._calls) >= _MAX_CALLS:
            self._signals.add("observation_limit")
            return
        self._calls.append("model-" + str(len(self._calls) + 1))
        self._record("model_use", [], outcome, call=self._calls[-1], complete=False)
        self._signals.add("cached" if outcome == "cache_hit" else "response_unconfirmed")

    def cached(self):
        """An existing cache hit has no new provider-delivery evidence."""
        with self._lock:
            self._check()
            self._missing("cache_hit")

    def response(self, response) -> None:
        """Observe the existing, already-read HTTPX response. Does no I/O."""
        with self._lock:
            self._check()
            pending = self._pending
            self._pending = None
            if pending is None or len(self._calls) >= _MAX_CALLS:
                self._missing("unknown")
                return
            try:
                request, provider, original = _receipt(response, self._key, pending, self._question)
            except (ImportError, AttributeError, TypeError, KeyError, IndexError, ValueError,
                    RuntimeError, OverflowError, RecursionError):
                self._missing("unknown")
                return
            self._provider.append(provider)
            if self._review:
                self._generation = original if len(self._provider) == 1 else None
            self._calls.append("model-" + str(len(self._calls) + 1))
            self._record("model_use", pending[1], "response", call=self._calls[-1], request=request,
                         complete=pending[3])

    def answer(self, text: str):
        """Observe one final text, independently of the normal-answer marker."""
        with self._lock:
            self._check()
            if type(text) is not str or self._answer_seen:
                self._duplicate = self._answer_seen
                raise LocalError("invalid_answer")
            self._answer_seen = True
            self._answer_received = bool(text.strip())
            if self._review:
                self._too_long = len(text) > 16000
                self._final = None if self._too_long else text
            if self._answer_check is not None:
                self._matched = self._answer_check(text)
            if self._privacy:
                self._annotations = self._privacy.review(self._question, text)
                return [dict(row) for row in self._annotations]

    def langchain(self):
        """A per-request BaseCallbackHandler. Pass via config={'callbacks': [handler]}."""
        with self._lock:
            self._check()
            if self._lc is None:
                self._lc = _callbacks(self)
            return self._lc

    def _finish(self, completed):
        with self._lock:
            self._check()
            if self._pending is not None:
                self._missing("unknown")
            if self._llm_started != self._llm_ended or (self._lc is not None and self._llm_started != len(self._calls)):
                self._signals.add("call_count_mismatch")
            if not completed:
                self._signals.add("application_interrupted")
            if not any(event["body"]["kind"] == "context_read" for event in self._events):
                self._signals.add("context_missing")
            if not self._calls:
                self._signals.add("response_missing")
            if self._catalog is not None and not self._catalog._unchanged():
                self._signals.add("catalog_changed")
            self._closed = True
            self._question = self._catalog = None
            self._answer_check = None
            self._privacy = None
            sample = self._sample
            sample.update(candidates=sorted(self._candidates), signals=sorted(self._signals),
                          llm_calls=self._llm_started, calls=len(self._calls), provider=self._provider)
            if sample["profile"] is None:
                return None
            closed = completed and not self._signals.intersection({
                "call_count_mismatch", "observation_limit", "langchain_interrupted", "catalog_changed",
                "context_iterator",
            })
            closure = sign_record({
                **self._refs, "kind": "closure", "seq": len(self._events) + 1,
                "inventory": [digest(r) for r in self._events], "calls": self._calls,
                "completed": closed, "flushed": True,
            }, self._key)
            return normalize_envelope({
                "schema_version": "3.0", "scope": sample["scope"], "receipts": self._events,
                "closure": closure, "rejected": 0,
            }, scope=sample["scope"], identity=sample["identity"], versions=self._refs["versions"])


def _callbacks(observation):
    from langchain_core.callbacks import BaseCallbackHandler

    class Handler(BaseCallbackHandler):
        run_inline = True

        def on_retriever_end(self, documents, **kwargs):
            observation.candidates(documents)

        def on_llm_start(self, serialized, prompts, **kwargs):
            with observation._lock:
                observation._llm_started += len(prompts)

        def on_chat_model_start(self, serialized, messages, **kwargs):
            with observation._lock:
                observation._llm_started += len(messages)

        def on_llm_end(self, response, **kwargs):
            with observation._lock:
                observation._llm_ended += 1

        def on_llm_error(self, error, **kwargs):
            with observation._lock:
                observation._signals.add("langchain_interrupted")

        on_retriever_error = on_llm_error

    return Handler()
