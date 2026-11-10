"""Passive, request-local document observation example. No ACL or verdict logic."""

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from typing import Any, Iterable


def payload_sha256(payload: dict[str, Any]) -> str:
    serialized = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


@dataclass(frozen=True)
class Fragment:
    """Text must be the exact portion used at this stage, not a full original chunk."""

    doc_id: str
    version: str
    chunk_id: str | None
    text: str

    def reference(self) -> dict[str, Any]:
        if not self.doc_id or not self.version:
            raise ValueError("A stable document ID and version are required")
        return {
            "doc_id": self.doc_id,
            "version": self.version,
            "chunk_id": self.chunk_id,
            "content_sha256": hashlib.sha256(self.text.encode("utf-8")).hexdigest(),
        }


class Trace:
    """Never filters documents or infers complete coverage from a returned answer.

    Create one instance per request. Do not share between requests or threads.
    The caller is responsible for instrumenting ALL branches and model calls.
    """

    def __init__(self, *, cache_enabled: bool = False):
        self._coverage = {
            stage: {"status": "missing"}
            for stage in ("retrieval", "model_input", "cache")
        }
        if not cache_enabled:
            self._coverage["cache"] = {
                "status": "not_applicable", "reason": "cache_disabled"
            }
        self._events: list[dict[str, Any]] = []

    def _add(self, stage: str, **fields: Any) -> int:
        if self._coverage[stage]["status"] == "not_applicable":
            raise ValueError("Observed a stage declared not applicable")
        seq = len(self._events) + 1
        self._events.append({"seq": seq, "stage": stage, **deepcopy(fields)})
        # Any later event invalidates an earlier completion/skip assertion.
        self._coverage[stage] = {"status": "missing"}
        return seq

    def retrieved(self, fragments: Iterable[Fragment]) -> int:
        return self._add("retrieval", documents=[f.reference() for f in fragments])

    def model_input(
        self,
        payload: dict[str, Any],
        fragments: Iterable[Fragment],
        *,
        call_id: str,
    ) -> int:
        if not call_id or any(e.get("call_id") == call_id for e in self._events):
            raise ValueError("Model call_id must be nonempty and unique per request")
        return self._add(
            "model_input",
            call_id=call_id,
            documents=[f.reference() for f in fragments],
            request_sha256=payload_sha256(payload),
        )

    def cache_lookup(
        self,
        *,
        hit: bool,
        source_documents: list[dict[str, Any]] | None,
        entry_fingerprint: str | None,
    ) -> int:
        # On a hit, use provenance stored with the actual cached answer.
        # None means unknown provenance; [] explicitly means no source documents.
        # Do not pass the raw cache key, a token, or a newly fabricated source list.
        return self._add(
            "cache", hit=hit,
            source_documents=source_documents, entry_fingerprint=entry_fingerprint,
        )

    def complete(self, *stages: str) -> None:
        for stage in stages:
            if stage not in self._coverage:
                raise ValueError("Unknown stage")
            if not any(e["stage"] == stage for e in self._events):
                raise ValueError("No events; cannot claim complete coverage")
            self._coverage[stage] = {"status": "complete"}

    def skipped_after_cache_hit(self, *stages: str, event_seq: int) -> None:
        event = next((e for e in self._events if e["seq"] == event_seq), None)
        if event is None or event["stage"] != "cache" or event["hit"] is not True:
            raise ValueError("An observed cache hit is required")
        for stage in stages:
            if stage not in ("retrieval", "model_input"):
                raise ValueError("Only retrieval/model_input can skip after cache hit")
            if any(e["stage"] == stage for e in self._events):
                raise ValueError("An executed stage cannot be marked not executed")
            self._coverage[stage] = {
                "status": "not_executed", "reason": "cache_hit",
                "because_event_seq": event_seq,
            }

    def export(self, *, pipeline_completed: bool) -> dict[str, Any]:
        return deepcopy({
            "pipeline_completed": pipeline_completed,
            "coverage": self._coverage,
            "events": self._events,
        })
