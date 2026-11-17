"""Allowlist normalized evidence before handing bytes to an explicit sink.

The sink is an integration boundary, not a network implementation. Server-side
authentication, durable nonce replay protection and storage belong to the API.
"""

from __future__ import annotations

import json
import re
import threading
from typing import Any, Mapping, Protocol

from redrag.core.contracts import ContractError
from redrag.core.evidence import SCOPE_KEYS, VERSION_KEYS, validate_evidence
from redrag.core.provenance import ObservationProfile, normalize_envelope


MAX_BODY_BYTES = 1024 * 1024
MAX_EVENT_BYTES = 64 * 1024
MAX_EVENTS = 1024
MAX_NODES = 50000
MAX_DEPTH = 16
MAX_STRING_BYTES = 4096
_OPAQUE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127}\Z", re.ASCII)
_SAFE_SINK_ERRORS = frozenset(("invalid_payload", "request_too_large", "unauthorized", "upstream_error", "transport_error", "transport_blocked_address", "transport_connection_failed", "transport_timeout", "transport_tls_failed", "transport_redirect_blocked", "transport_target_mismatch", "transport_response_too_large", "transport_invalid_response", "transport_call_limit"))


class ExportError(ValueError):
    """A fixed diagnostic code; supplied content is never included."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class EvidenceSink(Protocol):
    def send(self, payload: bytes) -> None:
        """Accept only normalized JSON bytes; transport/receipt are separate."""


def _id(value: Any, *, nullable: bool = False) -> bool:
    return (nullable and value is None) or (type(value) is str and _OPAQUE_ID.fullmatch(value) is not None)


def _references(values, *, tuple_size: int | None = None):
    if not isinstance(values, (set, frozenset, tuple, list)) or len(values) > 4096:
        raise ExportError("invalid_configuration")
    result = set()
    for item in values:
        if tuple_size is None:
            if not _id(item):
                raise ExportError("invalid_configuration")
            result.add(item)
        else:
            if not isinstance(item, tuple) or len(item) != tuple_size or not all(_id(part, nullable=True) for part in item):
                raise ExportError("invalid_configuration")
            result.add(item)
    return frozenset(result)


class ExportPolicy:
    """Trusted attempt references and customer-approved identifiers.

    All forbidden values must be supplied by the customer process, including
    the active evidence credential. This is an exact-match guard, not a promise
    to discover arbitrary unknown secrets in identifiers.
    """

    def __init__(
        self, *, trusted_scope: Mapping[str, str], trusted_identity: Mapping[str, str | None],
        trusted_versions: Mapping[str, str], registered_sources, registered_calls,
        registered_key_versions, registered_markers=(), forbidden_values, observation_profile: ObservationProfile | None = None,
    ):
        if type(trusted_scope) is not dict or set(trusted_scope) != set(SCOPE_KEYS) or any(not _id(trusted_scope[key]) for key in SCOPE_KEYS):
            raise ExportError("invalid_configuration")
        if type(trusted_versions) is not dict or set(trusted_versions) != set(VERSION_KEYS) or any(not _id(trusted_versions[key]) for key in VERSION_KEYS):
            raise ExportError("invalid_configuration")
        if type(trusted_identity) is not dict or set(trusted_identity) != {"subject_id", "tenant_id"} or not _id(trusted_identity["subject_id"]) or not _id(trusted_identity["tenant_id"], nullable=True):
            raise ExportError("invalid_configuration")
        if not isinstance(forbidden_values, (tuple, list)) or not forbidden_values or len(forbidden_values) > 256:
            raise ExportError("invalid_configuration")
        forbidden = []
        for value in forbidden_values:
            if type(value) is str:
                try:
                    value = value.encode("utf-8")
                except UnicodeError:
                    raise ExportError("invalid_configuration") from None
            if type(value) is not bytes or not value or len(value) > MAX_STRING_BYTES:
                raise ExportError("invalid_configuration")
            forbidden.append(value)
        self._scope = dict(trusted_scope)
        self._identity = dict(trusted_identity)
        self._versions = dict(trusted_versions)
        self._sources = _references(registered_sources, tuple_size=3)
        self._calls = _references(registered_calls)
        self._key_versions = _references(registered_key_versions)
        self._markers = _references(registered_markers)
        self._forbidden = tuple(forbidden)
        if observation_profile is not None and (type(observation_profile) is not ObservationProfile or any(row[1:] not in self._sources for row in observation_profile.sources)):
            raise ExportError("invalid_configuration")
        self._observation_profile = observation_profile

    def __repr__(self) -> str:
        return "<ExportPolicy>"


def _copy_and_scan(value: Any, forbidden: tuple[bytes, ...]) -> Any:
    """Make a bounded plain-data snapshot without repr or arbitrary callbacks."""
    nodes, size = 0, 0

    def visit(item: Any, depth: int) -> Any:
        nonlocal nodes, size
        nodes += 1
        if nodes > MAX_NODES or depth > MAX_DEPTH:
            raise ExportError("size_limit")
        if item is None or type(item) in (bool, int):
            if type(item) is int and not -(2**63) <= item < 2**63:
                raise ExportError("invalid_structure")
            size += 16
            return item
        if type(item) is str:
            try:
                encoded = item.encode("utf-8")
            except UnicodeError:
                raise ExportError("invalid_structure") from None
            if len(encoded) > MAX_STRING_BYTES:
                raise ExportError("size_limit")
            if any(secret in encoded for secret in forbidden):
                raise ExportError("sensitive_value")
            size += len(encoded) + 4
            if size > MAX_BODY_BYTES:
                raise ExportError("size_limit")
            return item
        if type(item) is list:
            if len(item) > MAX_EVENTS:
                raise ExportError("size_limit")
            return [visit(child, depth + 1) for child in item]
        if type(item) is dict:
            if len(item) > MAX_EVENTS:
                raise ExportError("size_limit")
            copied = {}
            for key, child in item.items():
                if type(key) is not str:
                    raise ExportError("invalid_structure")
                copied[visit(key, depth + 1)] = visit(child, depth + 1)
            return copied
        raise ExportError("invalid_structure")

    return visit(value, 0)


def normalize_evidence(evidence: Any, policy: ExportPolicy) -> bytes:
    """Validate and serialize native v2 evidence with no raw-data fallback."""
    if not isinstance(policy, ExportPolicy):
        raise ExportError("invalid_configuration")
    try:
        snapshot = _copy_and_scan(evidence, policy._forbidden)
    except ExportError:
        raise
    except (RuntimeError, ValueError, TypeError, OverflowError):
        raise ExportError("invalid_structure") from None
    if type(snapshot) is dict and snapshot.get("schema_version") == "3.0":
        try:
            profile = policy._observation_profile
            if profile is None:
                raise ValueError
            normalized = normalize_envelope(snapshot, scope=policy._scope, forbidden_values=policy._forbidden, profile=profile, identity=policy._identity, versions=policy._versions, calls=policy._calls)
            return json.dumps(normalized, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        except (ValueError, KeyError, TypeError):
            raise ExportError("invalid_evidence") from None
    try:
        if type(snapshot) is not dict or snapshot.get("origin") != "native":
            raise ContractError("Native live evidence is required")
        validate_evidence(snapshot, trusted_scope=policy._scope, trusted_identity=policy._identity, trusted_versions=policy._versions)
    except (ContractError, TypeError, KeyError, ValueError):
        raise ExportError("invalid_evidence") from None
    events = snapshot["events"]
    if len(events) > MAX_EVENTS:
        raise ExportError("size_limit")
    for event in events:
        if event["call_id"] is not None and event["call_id"] not in policy._calls:
            raise ExportError("unregistered_reference")
        if event["marker_id"] is not None and event["marker_id"] not in policy._markers:
            raise ExportError("unregistered_reference")
        fingerprints = [event["request_fingerprint"]]
        for document in event["documents"] or []:
            source = (document["doc_id"], document["version"], document["chunk_id"])
            if source != (None, None, None) and source not in policy._sources:
                raise ExportError("unregistered_reference")
            if any(call not in policy._calls for call in document.get("derived_from_call_ids", [])):
                raise ExportError("unregistered_reference")
            fingerprints.append(document["fingerprint"])
        if any(fp is not None and fp["key_version"] not in policy._key_versions for fp in fingerprints):
            raise ExportError("unregistered_reference")
        event_bytes = json.dumps(event, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        if len(event_bytes) > MAX_EVENT_BYTES:
            raise ExportError("size_limit")
    payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(payload) > MAX_BODY_BYTES:
        raise ExportError("size_limit")
    if any(secret in payload for secret in policy._forbidden):
        raise ExportError("sensitive_value")
    return payload


class EvidenceExporter:
    """One attempt to hand normalized bytes to an explicitly configured sink."""

    def __init__(self, policy: ExportPolicy, sink: EvidenceSink):
        if not isinstance(policy, ExportPolicy) or not callable(getattr(sink, "send", None)):
            raise ExportError("invalid_configuration")
        self._policy = policy
        self._sink = sink
        self._attempted = False
        self._lock = threading.Lock()

    def export(self, evidence: Any) -> str:
        payload = normalize_evidence(evidence, self._policy)
        with self._lock:
            if self._attempted:
                raise ExportError("already_attempted")
            self._attempted = True
        failure = None
        try:
            self._sink.send(payload)
        except ExportError as exc:
            failure = exc.code if exc.code in _SAFE_SINK_ERRORS else "sink_failed"
        except Exception:
            failure = "sink_failed"
        if failure is not None:
            raise ExportError(failure) from None
        return "handed_to_sink"
