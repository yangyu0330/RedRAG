"""Supported JSON snapshot -> text chat transport provenance profile.

Source adapter, authentication hook, formatter and transport are the TCB. This
module is not a sandbox against Python reflection or a stolen observation key.
No public operation binds caller text to a caller-selected document identity.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import ipaddress
import json
from pathlib import Path
from urllib.parse import urlsplit

from redrag.core.provenance import ObservationProfile, ProvenanceError, REVISION, canonical, digest, normalize_envelope, sign_record


class TrackedText:
    __slots__ = ()


@dataclass(frozen=True)
class _Value:
    text: str
    source: str
    start: int
    end: int
    size: int


class JsonSnapshot:
    """Authoritative file rows, addressed by pinned row index, before metadata.

    The independently registered mapping assigns each row to a policy resource.
    A matching text hash never selects a resource. Mutable retriever metadata
    may be copied or wrong without changing the tracked source object.
    """

    def __init__(self, path: Path, profile: ObservationProfile):
        raw = Path(path).read_bytes()
        if len(raw) > 8388608 or hashlib.sha256(raw).hexdigest() != profile.snapshot_digest:
            raise ProvenanceError("source_snapshot_mismatch")
        try:
            rows = json.loads(raw)
            if type(rows) is not list or not rows or len(rows) > 1000:
                raise ValueError
            mapping = {row[0]: row[1:] for row in profile.sources}
            if set(mapping) != {str(index) for index in range(len(rows))}:
                raise ValueError
            self._values = {}
            self._roots = {}
            self.profile = profile
            for index, row in enumerate(rows):
                if type(row) is not dict or type(row.get("text")) is not str or len(row["text"]) > 1048576:
                    raise ValueError
                value = TrackedText()
                self._values[value] = _Value(row["text"], str(index), 0, len(row["text"]), len(row["text"]))
                self._roots[str(index)] = value
        except (ValueError, KeyError, TypeError, UnicodeError):
            raise ProvenanceError("unsupported_source") from None

    def read(self, primary_key: str) -> TrackedText:
        try:
            return self._roots[primary_key]
        except (KeyError, TypeError):
            raise ProvenanceError("source_unknown") from None

    def _value(self, value):
        try:
            return self._values[value]
        except (KeyError, TypeError):
            raise ProvenanceError("untracked_value") from None

    def text(self, value: TrackedText) -> str:
        return self._value(value).text

    def slice(self, value: TrackedText, start: int, end: int) -> TrackedText:
        original = self._value(value)
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(original.text):
            raise ProvenanceError("unsupported_slice")
        result = TrackedText()
        self._values[result] = _Value(original.text[start:end], original.source, original.start + start, original.start + end, original.size)
        return result


@dataclass(frozen=True, repr=False)
class TextChatConfig:
    endpoint: str
    system_prefix: str
    document_prefix: str
    parameters_json: str
    allowed_subquestions: tuple[str, ...] = ()

    def __post_init__(self):
        try:
            url = urlsplit(self.endpoint)
            loopback = url.hostname == "localhost" or ipaddress.ip_address(url.hostname).is_loopback
        except ValueError:
            loopback = False
        try:
            params = json.loads(self.parameters_json)
            allowed = {"model", "temperature", "max_tokens", "stream", "cache_prompt", "chat_template_kwargs"}
            if type(params) is not dict or not set(params) <= allowed or ("chat_template_kwargs" in params and (type(params["chat_template_kwargs"]) is not dict or set(params["chat_template_kwargs"]) != {"enable_thinking"} or type(params["chat_template_kwargs"]["enable_thinking"]) is not bool)) or ("temperature" in params and (type(params["temperature"]) not in (int, float) or not 0 <= params["temperature"] <= 2)) or ("max_tokens" in params and (type(params["max_tokens"]) is not int or not 1 <= params["max_tokens"] <= 65536)) or ("cache_prompt" in params and type(params["cache_prompt"]) is not bool):
                raise ValueError
            if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment or (url.scheme == "http" and not loopback) or type(params) is not dict or "messages" in params or params.get("stream") is not False or type(params.get("model")) is not str or not params["model"] or any(type(s) is not str or len(s) > 4096 for s in (self.system_prefix, self.document_prefix)) or type(self.allowed_subquestions) is not tuple or len(self.allowed_subquestions) > 16 or any(type(s) is not str or not s or len(s) > 8000 for s in self.allowed_subquestions):
                raise ValueError
        except (ValueError, TypeError, UnboundLocalError):
            raise ProvenanceError("unsupported_transport") from None

    @property
    def fingerprint(self):
        return digest({"endpoint": self.endpoint, "system_prefix": self.system_prefix, "document_prefix": self.document_prefix, "parameters": json.loads(self.parameters_json), "allowed_subquestions": list(self.allowed_subquestions), "serializer": "text-chat-json-1"})


class PreparedInput:
    __slots__ = ()


class SourceObserver:
    """One authenticated request; closure commits to every transport attempt."""

    def __init__(self, source: JsonSnapshot, config: TextChatConfig, *, key: bytes, scope: dict, versions: dict, identity: dict, question: str, question_key: bytes, conditions: dict, conditions_key: bytes):
        from redrag.core.judge import fingerprint_conditions, fingerprint_question
        if type(source) is not JsonSnapshot or type(config) is not TextChatConfig or config.fingerprint != source.profile.transport_digest or type(key) is not bytes or len(key) != 32:
            raise ProvenanceError("invalid_observer_configuration")
        if key in (question_key, conditions_key):
            raise ProvenanceError("key_separation_required")
        question_fingerprint = fingerprint_question(question, question_key)
        conditions_fingerprint = fingerprint_conditions(conditions, conditions_key)
        self._source, self._config, self._key = source, config, key
        self._question = question
        self._refs = json.loads(canonical(dict(revision=REVISION, profile=source.profile.fingerprint, scope=scope, versions=versions, identity=identity, question=question_fingerprint, conditions=conditions_fingerprint)))
        self._receipts, self._calls, self._prepared = [], [], {}
        self._closed = False

    def _record(self, **values):
        if self._closed or len(self._receipts) >= 256:
            raise ProvenanceError("observer_closed_or_full")
        record = sign_record({**self._refs, "seq": len(self._receipts) + 1, **values}, self._key)
        self._receipts.append(record)

    def context_read(self, values: list[TrackedText]):
        docs = []
        for value in values:
            original = self._source._value(value)
            docs.append(dict(source=original.source, source_range=[original.start, original.end] if original.text else None, input_range=None, fingerprint=None, transform="exact"))
        self._record(kind="context_read", call_id=None, outcome="observed", request=None, documents=docs, complete=True)

    def context_unknown(self):
        self._record(kind="context_read", call_id=None, outcome="unknown", request=None, documents=[], complete=False)

    def abandon_prepared(self, prepared):
        """A differing existing payload must run as unsupported, not be replaced."""
        try:
            self._prepared.pop(prepared)
        except (KeyError, TypeError):
            raise ProvenanceError("invalid_prepared_input") from None

    def prepare(self, entries: list[tuple[TrackedText, dict]], question: str, *, call_id: str) -> PreparedInput:
        """Serialize tracked text and displayed metadata together, without search.

        Displayed IDs deliberately remain the app's values. They are never used
        to choose a source. The exact serialized bytes are consumed once below.
        """
        if self._closed or call_id in self._calls or any(item[0] == call_id for item in self._prepared.values()) or type(call_id) is not str or not call_id or type(question) is not str or (question != self._question and question not in self._config.allowed_subquestions) or len(question) > 8000 or type(entries) is not list or len(entries) > 128:
            raise ProvenanceError("invalid_preparation")
        def encode(value):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        message = self._config.system_prefix + self._config.document_prefix + "["
        facts = []
        for index, (value, metadata) in enumerate(entries):
            original = self._source._value(value)
            if type(metadata) is not dict or set(metadata) != {"doc_id", "version", "chunk_id"} or any(type(x) is not str or not x or len(x) > 256 for x in metadata.values()) or not original.text:
                raise ProvenanceError("unsupported_document")
            if index:
                message += ","
            message += encode(metadata)[:-1] + ',"text":"'
            encoded = encode(original.text)[1:-1]
            start = len(message)
            message += encoded + '"}'
            facts.append(dict(source=original.source, source_range=[original.start, original.end], input_range=[0, start, start + len(encoded)], fingerprint=hmac.new(self._key, b"redrag-source-content-1\0" + encoded.encode("utf-8"), hashlib.sha256).hexdigest(), transform="slice" if original.start or original.end < original.size else "json" if encoded != original.text else "exact"))
        message += "]"
        payload = json.loads(self._config.parameters_json)
        # Match the existing text-chat serializer's insertion order.
        payload = {"model": payload.pop("model"), "messages": [{"role": "system", "content": message}, {"role": "user", "content": question}], **payload}
        raw = encode(payload).encode("utf-8")
        if len(raw) > 1048576:
            raise ProvenanceError("request_too_large")
        prepared = PreparedInput()
        self._prepared[prepared] = (call_id, raw, facts)
        return prepared

    def prepared_bytes(self, prepared):
        """Read-only byte equality check; send never accepts substituted bytes."""
        try:
            return self._prepared[prepared][1]
        except (KeyError, TypeError):
            raise ProvenanceError("invalid_prepared_input") from None

    def send(self, prepared: PreparedInput, *, headers: dict, timeout: float = 90) -> str:
        import httpx
        try:
            if self._closed:
                raise KeyError
            call_id, raw, facts = self._prepared.pop(prepared)
        except (KeyError, TypeError):
            raise ProvenanceError("invalid_prepared_input") from None
        self._calls.append(call_id)
        request = hmac.new(self._key, b"redrag-source-request-1\0" + raw, hashlib.sha256).hexdigest()
        outcome = "unknown"
        try:
            with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
                response = client.post(self._config.endpoint, content=raw, headers=headers)
            if response.status_code != 200:
                raise ValueError
            answer = response.json()["choices"][0]["message"]["content"]
            if type(answer) is not str:
                raise ValueError
            outcome = "response"
            return answer
        except Exception:
            raise ProvenanceError("model_delivery_unconfirmed") from None
        finally:
            self._record(kind="model_use", call_id=call_id, outcome=outcome, request=request, documents=facts if outcome == "response" else [], complete=outcome == "response")

    def unsupported_model(self, call_id: str, *, cache_hit=False):
        """Record unsupported lineage or cache; never invent a sent model input."""
        if call_id in self._calls:
            raise ProvenanceError("duplicate_call")
        self._calls.append(call_id)
        self._record(kind="model_use", call_id=call_id, outcome="cache_hit" if cache_hit else "unknown", request=None, documents=[], complete=False)

    def finish(self, *, completed: bool, flushed: bool, forbidden_values=()):
        if self._closed:
            raise ProvenanceError("observer_closed")
        self._closed = True
        closure = sign_record({**self._refs, "seq": len(self._receipts) + 1, "kind": "closure", "inventory": [digest(r) for r in self._receipts], "calls": self._calls, "completed": completed and not self._prepared, "flushed": flushed}, self._key)
        return normalize_envelope({"schema_version": "3.0", "scope": self._refs["scope"], "receipts": self._receipts, "closure": closure, "rejected": 0}, scope=self._refs["scope"], forbidden_values=forbidden_values)
