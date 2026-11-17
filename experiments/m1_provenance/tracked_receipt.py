"""Source-value and transport prototype for the #25 design review.

This module is an experiment, not an SDK or an API compatibility promise.
The source snapshot and this observer are trusted. Application metadata and
copies of the exported receipt are not. Python object access is not a sandbox.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
from pathlib import Path
import re
from typing import Mapping

import httpx

from experiments.m1_reference.proxy import validate_loopback_base
from redrag.core.evidence import SCOPE_KEYS


class ObservationError(ValueError):
    """Only fixed codes, never caller data, appear in errors."""


def canonical(value) -> bytes:
    try:
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
        raise ObservationError("invalid_structure") from None
    if len(encoded) > 65536:
        raise ObservationError("size_limit")
    return encoded


def digest(key: bytes, purpose: bytes, value: bytes) -> str:
    return hmac.new(key, b"redrag-provenance-spike-1\0" + purpose + b"\0" + value, hashlib.sha256).hexdigest()


_CREATE = object()
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127}\Z", re.ASCII)
_HEX = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)


def _id(value):
    return type(value) is str and _ID.fullmatch(value) is not None


def _hex(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


def _destination(key, backend):
    return digest(key, b"destination", canonical({"url": validate_loopback_base(backend) + "/v1/chat/completions", "model": "synthetic-local", "temperature": 0, "stream": False}))


class TrackedText:
    """Opaque value reference; callers cannot pair another origin with text."""

    __slots__ = ()

    def __new__(cls, capability=None):
        if capability is not _CREATE:
            raise ObservationError("source_adapter_required")
        return super().__new__(cls)


class PreparedInput:
    __slots__ = ()

    def __new__(cls, capability=None):
        if capability is not _CREATE:
            raise ObservationError("observer_prepare_required")
        return super().__new__(cls)


@dataclass(frozen=True)
class _Value:
    origin: tuple[str, str, str]
    text: str
    start: int
    end: int
    full_length: int


class Snapshot:
    """Read one independently pinned JSON source before mutable app metadata."""

    def __init__(self, path: Path, expected_sha256: str, namespace: str):
        raw = path.read_bytes()
        if len(raw) > 1024 * 1024 or hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise ObservationError("source_snapshot_mismatch")
        if not _id(namespace):
            raise ObservationError("invalid_namespace")
        try:
            rows = json.loads(raw)
            if type(rows) is not list or not rows or len(rows) > 4096:
                raise ValueError
            self._roots = {}
            self._values = {}  # Strong token references prevent object-ID reuse.
            for row in rows:
                origin = tuple(row[name] for name in ("doc_id", "version", "chunk_id"))
                if any(not _id(part) for part in origin) or origin in self._roots or type(row["text"]) is not str:
                    raise ValueError
                token = TrackedText(_CREATE)
                self._values[token] = _Value(origin, row["text"], 0, len(row["text"]), len(row["text"]))
                self._roots[origin] = token
        except (ValueError, TypeError, KeyError):
            raise ObservationError("invalid_source_snapshot") from None
        self.namespace = namespace
        self.revision = expected_sha256

    def read(self, doc_id: str, version: str, chunk_id: str) -> TrackedText:
        try:
            return self._roots[(doc_id, version, chunk_id)]
        except (KeyError, TypeError):
            raise ObservationError("source_not_found") from None

    def _value(self, token: TrackedText) -> _Value:
        try:
            if type(token) is not TrackedText:
                raise KeyError
            return self._values[token]
        except (KeyError, TypeError):
            raise ObservationError("source_not_tracked") from None

    def plain(self, token: TrackedText) -> str:
        return self._value(token).text

    def source(self, token: TrackedText) -> dict:
        return dict(zip(("doc_id", "version", "chunk_id"), self._value(token).origin))

    def slice(self, token: TrackedText, start: int, end: int) -> TrackedText:
        value = self._value(token)
        if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(value.text):
            raise ObservationError("invalid_slice")
        result = TrackedText(_CREATE)
        self._values[result] = _Value(value.origin, value.text[start:end], value.start + start, value.start + end, value.full_length)
        return result


class Observer:
    """One bounded request, one inspected JSON-record formatter and HTTP call.

    Authentication integration, call inventories, cache and derived summaries
    are intentionally not established by this prototype.
    """

    def __init__(self, source: Snapshot, *, scope: Mapping[str, str], key: bytes, backend: str):
        if type(key) is not bytes or len(key) != 32 or not isinstance(scope, Mapping) or set(scope) != set(SCOPE_KEYS) or any(not _id(value) for value in scope.values()):
            raise ObservationError("invalid_observer_configuration")
        self.source = source
        self._scope = dict(scope)
        self._key = key
        self._backend = validate_loopback_base(backend)
        self._prepared = {}

    def prepare(self, values: list[TrackedText], question: str, *, call_id: str) -> PreparedInput:
        if type(values) is not list or len(values) > 64 or type(question) is not str or not question or not _id(call_id):
            raise ObservationError("invalid_input")
        entries, facts = [], []
        # This formatter consumes the same tracked value used for the bytes.
        # It has no (raw text, caller source ID) rebinding overload.
        for token in values:
            value = self.source._value(token)
            if not value.text:
                raise ObservationError("empty_fragment_unsupported")
            entries.append({**self.source.source(token), "text": value.text})
        content = "DOCUMENTS=" + json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
        cursor = len("DOCUMENTS=")
        for token in values:
            value = self.source._value(token)
            encoded_text = json.dumps(value.text, ensure_ascii=False)[1:-1]
            start = content.index('"text":"' + encoded_text + '"', cursor) + len('"text":"')
            end = start + len(encoded_text)
            facts.append({"origin": list(value.origin), "source_range": [value.start, value.end], "input_range": [0, start, end], "fingerprint": digest(self._key, b"fragment", content[start:end].encode("utf-8")), "transform": "slice" if value.start != 0 or value.end != value.full_length else "exact"})
            cursor = end + 1
        payload = {"model": "synthetic-local", "messages": [{"role": "system", "content": content}, {"role": "user", "content": question}], "temperature": 0, "stream": False}
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        if len(raw) > 65536:
            raise ObservationError("size_limit")
        token = PreparedInput(_CREATE)
        self._prepared[token] = (raw, {"format": "tracked-json-records-spike-1", "scope": self._scope, "namespace": self.source.namespace, "snapshot": self.source.revision, "call_id": call_id, "destination_fingerprint": _destination(self._key, self._backend), "request_fingerprint": digest(self._key, b"request", raw), "question_fingerprint": digest(self._key, b"question", question.encode("utf-8")), "documents": facts, "delivery": "http_response"})
        return token

    def send(self, prepared: PreparedInput) -> dict:
        try:
            if type(prepared) is not PreparedInput:
                raise KeyError
            raw, body = self._prepared.pop(prepared)
        except (KeyError, TypeError):
            raise ObservationError("prepared_input_not_owned") from None
        try:
            with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
                response = client.post(self._backend + "/v1/chat/completions", content=raw, headers={"Content-Type": "application/json"})
            if response.status_code != 200:
                raise ObservationError("delivery_unknown")
        except httpx.HTTPError:
            raise ObservationError("delivery_unknown") from None
        # Only the actual transport path emits a successful observation.
        body = json.loads(canonical(body))
        return {"body": body, "mac": digest(self._key, b"receipt", canonical(body))}


@dataclass(frozen=True)
class VerifiedCall:
    """A verified prototype HTTP observation, never whole-run completeness."""

    scope: tuple[tuple[str, str], ...]
    call_id: str
    destination_fingerprint: str
    request_fingerprint: str
    documents: tuple[dict, ...]


def verify(receipt: dict, *, key: bytes, scope: Mapping[str, str], namespace: str, snapshot: str, question: str, registered_sources: set[tuple[str, str, str]], backend: str) -> VerifiedCall:
    """Server experiment: pin the observer key, scope, source and question.

    A valid MAC authenticates the pinned observer's projection; source truth
    additionally depends on the snapshot/value/formatter/transport above.
    """
    try:
        if type(key) is not bytes or len(key) != 32 or not isinstance(scope, Mapping) or set(scope) != set(SCOPE_KEYS) or any(not _id(value) for value in scope.values()):
            raise ValueError
        if type(receipt) is not dict or set(receipt) != {"body", "mac"} or type(receipt["mac"]) is not str:
            raise ValueError
        body = receipt["body"]
        if not hmac.compare_digest(receipt["mac"], digest(key, b"receipt", canonical(body))):
            raise ValueError
        expected_fields = {"format", "scope", "namespace", "snapshot", "call_id", "destination_fingerprint", "request_fingerprint", "question_fingerprint", "documents", "delivery"}
        if type(body) is not dict or set(body) != expected_fields or body["scope"] != dict(scope) or body["namespace"] != namespace or body["snapshot"] != snapshot or body["format"] != "tracked-json-records-spike-1" or body["delivery"] != "http_response":
            raise ValueError
        if not _id(body["call_id"]) or not _hex(body["request_fingerprint"]) or body["destination_fingerprint"] != _destination(key, backend):
            raise ValueError
        if not hmac.compare_digest(body["question_fingerprint"], digest(key, b"question", question.encode("utf-8"))):
            raise ValueError
        if type(body["documents"]) is not list or len(body["documents"]) > 64:
            raise ValueError
        result = []
        ranges = []
        for item in body["documents"]:
            if type(item) is not dict or set(item) != {"origin", "source_range", "input_range", "fingerprint", "transform"} or type(item["origin"]) is not list or len(item["origin"]) != 3 or any(not _id(part) for part in item["origin"]) or tuple(item["origin"]) not in registered_sources:
                raise ValueError
            source_range, location = item["source_range"], item["input_range"]
            if type(source_range) is not list or len(source_range) != 2 or any(type(part) is not int for part in source_range) or not 0 <= source_range[0] < source_range[1] <= 1024 * 1024:
                raise ValueError
            if type(location) is not list or len(location) != 3 or any(type(part) is not int for part in location) or location[0] != 0 or not 0 <= location[1] < location[2] <= 65536:
                raise ValueError
            if item["transform"] not in ("exact", "slice") or (item["transform"] == "exact" and source_range[0] != 0) or not _hex(item["fingerprint"]):
                raise ValueError
            if any(location[1] < end and start < location[2] for start, end in ranges):
                raise ValueError
            ranges.append((location[1], location[2]))
            result.append({**dict(zip(("doc_id", "version", "chunk_id"), item["origin"])), "call_id": body["call_id"], "source_range": item["source_range"], "input_range": item["input_range"], "fingerprint": item["fingerprint"], "transform": item["transform"]})
        return VerifiedCall(tuple(sorted(scope.items())), body["call_id"], body["destination_fingerprint"], body["request_fingerprint"], tuple(result))
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise ObservationError("unverified_observation") from None
