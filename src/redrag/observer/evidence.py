"""Request-local evidence hooks for a narrowly supported model transport.

The caller owns authentication, source provenance and the HTTP transport.  This
module never exports raw spans, prompts, credentials or model responses.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import hmac
import json
import threading
from typing import Any, Mapping, Sequence

from redrag.core.evidence import SCOPE_KEYS, STAGES, VERSION_KEYS, validate_evidence


@dataclass(frozen=True)
class SourceRef:
    doc_id: str | None
    version: str | None
    chunk_id: str | None


@dataclass(frozen=True)
class InputBinding:
    """Application-provided provenance for a range in a final text message."""

    source: SourceRef
    message_index: int
    start_char: int
    end_char: int
    transform: str = "exact"
    derived_from_call_ids: tuple[str, ...] = ()


def _document(source: SourceRef) -> dict[str, Any]:
    if not isinstance(source, SourceRef):
        raise ValueError("Invalid source reference")
    for value in (source.doc_id, source.version, source.chunk_id):
        if value is not None and (not isinstance(value, str) or not value or len(value) > 256):
            raise ValueError("Invalid source reference")
    return {
        "doc_id": source.doc_id, "version": source.version, "chunk_id": source.chunk_id,
        "source_binding": "claimed" if source.doc_id and source.version and source.chunk_id else "unknown",
        "fingerprint": None, "transform": "unknown", "input_location": None,
    }


class EvidenceSession:
    """Collect v2 records in memory for one request, without transmitting them.

    The transport hook must be called only after a successful response from the
    actual model provider for the exact serialized payload. A timeout, callback
    start, retry, or request prepared for an intermediate proxy is not proof.
    App-provided source bindings remain claims, not independent attestation.
    """

    def __init__(self, scope: Mapping[str, str], versions: Mapping[str, str], *, fingerprint_key: bytes, key_version: str, cache_supported: bool = False):
        if set(scope) != set(SCOPE_KEYS) or any(not isinstance(scope[k], str) or not scope[k] or len(scope[k]) > 256 for k in SCOPE_KEYS):
            raise ValueError("Invalid request scope")
        if set(versions) != set(VERSION_KEYS) or any(not isinstance(versions[k], str) or not versions[k] or len(versions[k]) > 256 for k in VERSION_KEYS):
            raise ValueError("Invalid version references")
        if not isinstance(fingerprint_key, bytes) or len(fingerprint_key) < 32 or not isinstance(key_version, str) or not key_version or len(key_version) > 256:
            raise ValueError("Invalid fingerprint configuration")
        if not isinstance(cache_supported, bool):
            raise ValueError("Invalid cache capability")
        self._scope = dict(scope)
        self._versions = dict(versions)
        self._key = fingerprint_key
        self._key_version = key_version
        self._cache_supported = cache_supported
        self._identity = {"status": "missing", "subject_id": None, "tenant_status": "unknown", "tenant_id": None}
        self._events: list[dict[str, Any]] = []
        self._calls: dict[str, set[str]] = {}
        self._complete_sources: dict[str, bool] = {}
        self._errors = False
        self._closed = False
        self._lock = threading.RLock()

    def _fingerprint(self, value: bytes) -> dict[str, str]:
        return {"algorithm": "hmac-sha256", "key_version": self._key_version, "digest": hmac.new(self._key, value, hashlib.sha256).hexdigest()}

    def _event(self, kind: str, *, call_id: str | None = None, documents: list | None = None, request_fingerprint: dict | None = None, cache_hit: bool | None = None, call_outcome: str | None = None) -> None:
        self._events.append({
            "seq": len(self._events) + 1, "kind": kind, "scope": deepcopy(self._scope),
            "call_id": call_id, "documents": deepcopy(documents), "request_fingerprint": deepcopy(request_fingerprint),
            "cache_hit": cache_hit, "call_outcome": call_outcome, "marker_id": None, "marker_matched": None,
        })

    def _usable(self) -> bool:
        return not self._closed

    def identity(self, subject_id: str, tenant_id: str | None, *, tenant_known: bool) -> bool:
        with self._lock:
            if not self._usable():
                return False
            if self._identity["status"] != "missing" or not isinstance(subject_id, str) or not subject_id or len(subject_id) > 256 or not isinstance(tenant_known, bool) or (tenant_id is not None and (not isinstance(tenant_id, str) or not tenant_id or len(tenant_id) > 256)) or (not tenant_known and tenant_id is not None):
                self._errors = True
                return False
            self._identity = {"status": "observed", "subject_id": subject_id, "tenant_status": "known" if tenant_known else "unknown", "tenant_id": tenant_id}
            return True

    def documents(self, stage: str, sources: Sequence[SourceRef]) -> bool:
        with self._lock:
            if not self._usable():
                return False
            try:
                if stage not in {"retrieval_candidates", "context_read"} or not isinstance(sources, (list, tuple)):
                    raise ValueError
                documents = [_document(source) for source in sources]
            except (ValueError, TypeError):
                self._errors = True
                return False
            self._event(stage, documents=documents)
            return True

    def cache_lookup(self, hit: bool, sources: Sequence[SourceRef] | None) -> bool:
        with self._lock:
            if not self._usable():
                return False
            try:
                if not self._cache_supported or not isinstance(hit, bool) or (sources is not None and not isinstance(sources, (list, tuple))):
                    raise ValueError
                documents = None if sources is None else [_document(source) for source in sources]
            except (ValueError, TypeError):
                self._errors = True
                return False
            self._event("cache_lookup", documents=documents, cache_hit=hit)
            return True

    def model_start(self, call_id: str) -> bool:
        with self._lock:
            if not self._usable():
                return False
            if not isinstance(call_id, str) or not call_id or len(call_id) > 256 or call_id in self._calls:
                self._errors = True
                return False
            self._calls[call_id] = {"start"}
            self._event("model_call_start", call_id=call_id)
            return True

    def provider_response(self, call_id: str, payload: bytes, bindings: Sequence[InputBinding], *, source_set_complete: bool) -> bool:
        """Record bytes only after a successful provider response; never save them."""
        with self._lock:
            if not self._usable():
                return False
            try:
                if self._calls.get(call_id) != {"start"} or not isinstance(payload, bytes) or not isinstance(bindings, (tuple, list)) or not isinstance(source_set_complete, bool):
                    raise ValueError
                messages = json.loads(payload)["messages"]
                if not isinstance(messages, list):
                    raise ValueError
                documents = []
                for binding in bindings:
                    if not isinstance(binding, InputBinding) or binding.transform not in {"exact", "truncated", "derived", "unknown"}:
                        raise ValueError
                    lineage = binding.derived_from_call_ids
                    if not isinstance(lineage, tuple) or len(set(lineage)) != len(lineage) or any(not isinstance(source, str) or source == call_id or source not in self._calls or "end" not in self._calls[source] for source in lineage) or (lineage and binding.transform not in {"derived", "unknown"}):
                        raise ValueError
                    if type(binding.message_index) is not int or type(binding.start_char) is not int or type(binding.end_char) is not int or binding.message_index < 0 or binding.message_index >= len(messages):
                        raise ValueError
                    message = messages[binding.message_index]
                    text = message["content"] if isinstance(message, dict) else None
                    if not isinstance(text, str) or not (0 <= binding.start_char < binding.end_char <= len(text)):
                        raise ValueError
                    document = _document(binding.source)
                    document["transform"] = binding.transform
                    document["input_location"] = {"message_index": binding.message_index, "part_index": None, "start_char": binding.start_char, "end_char": binding.end_char}
                    document["fingerprint"] = self._fingerprint(text[binding.start_char:binding.end_char].encode("utf-8"))
                    if lineage:
                        document["derived_from_call_ids"] = list(lineage)
                    documents.append(document)
                fingerprint = self._fingerprint(payload)
            except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError):
                self._errors = True
                return False
            self._complete_sources[call_id] = source_set_complete and all(doc["source_binding"] == "claimed" and doc["transform"] != "unknown" for doc in documents)
            self._calls[call_id].add("sent")
            self._event("model_input_sent", call_id=call_id, documents=documents, request_fingerprint=fingerprint)
            return True

    def model_end(self, call_id: str, *, completed: bool) -> bool:
        with self._lock:
            if not self._usable():
                return False
            if not isinstance(completed, bool) or call_id not in self._calls or "end" in self._calls[call_id]:
                self._errors = True
                return False
            self._calls[call_id].add("end")
            self._event("model_call_end", call_id=call_id, call_outcome="completed" if completed else "failed")
            return True

    def finish(self, *, pipeline_completed: bool, flush_confirmed: bool, observed_calls: set[str] | None = None, untracked_calls: bool = False) -> dict[str, Any]:
        """Close once; incomplete events or unobserved LangChain calls stay missing."""
        with self._lock:
            if self._closed or not isinstance(pipeline_completed, bool) or not isinstance(flush_confirmed, bool) or not isinstance(untracked_calls, bool):
                raise ValueError("Invalid evidence finalization")
            self._closed = True
            capabilities = {stage: "product_not_implemented" for stage in STAGES}
            for stage in ("retrieval_candidates", "context_read", "model_use"):
                capabilities[stage] = "supported"
            capabilities["cache"] = "supported" if self._cache_supported else "target_absent"
            coverage = {stage: {"status": "unavailable", "reason": capabilities[stage], "because_event_seq": None} for stage in STAGES}
            ready = pipeline_completed and flush_confirmed and not self._errors and self._identity["status"] == "observed" and self._identity["tenant_status"] == "known"
            for stage in ("retrieval_candidates", "context_read", "model_use", "cache"):
                if capabilities[stage] != "supported":
                    continue
                coverage[stage] = {"status": "missing", "reason": None, "because_event_seq": None}
                kinds = {"model_call_start", "model_input_sent", "model_call_end"} if stage == "model_use" else {"cache_lookup" if stage == "cache" else stage}
                events = [event for event in self._events if event["kind"] in kinds]
                complete = bool(events) and ready
                if stage in {"retrieval_candidates", "context_read"}:
                    complete = complete and all(doc["source_binding"] == "claimed" for event in events for doc in event["documents"])
                if stage == "model_use":
                    complete = complete and not untracked_calls and bool(self._calls) and all(phases == {"start", "sent", "end"} and self._complete_sources.get(call_id, False) for call_id, phases in self._calls.items()) and observed_calls == set(self._calls)
                    complete = complete and all(event["call_outcome"] == "completed" for event in events if event["kind"] == "model_call_end")
                if complete:
                    coverage[stage]["status"] = "complete"
            cache_events = [event for event in self._events if event["kind"] == "cache_lookup" and event["cache_hit"]]
            if ready and observed_calls is not None and not untracked_calls and coverage["cache"]["status"] == "complete" and len(cache_events) == 1:
                for stage in ("retrieval_candidates", "context_read", "model_use"):
                    kinds = {"model_call_start", "model_input_sent", "model_call_end"} if stage == "model_use" else {stage}
                    if not any(event["kind"] in kinds for event in self._events):
                        coverage[stage] = {"status": "not_executed", "reason": "cache_hit", "because_event_seq": cache_events[0]["seq"]}
            evidence = {
                "schema_version": "2.0", "origin": "native", "scope": deepcopy(self._scope), **self._versions,
                "identity": deepcopy(self._identity), "execution": {"pipeline_completed": pipeline_completed, "flush_confirmed": flush_confirmed},
                "capabilities": capabilities, "coverage": coverage,
                "state_control": {"status": "product_not_implemented", "operation_id": None, "idempotency": None, "readback": None, "restore": None},
                "events": deepcopy(self._events),
            }
            validate_evidence(evidence)
            return evidence
