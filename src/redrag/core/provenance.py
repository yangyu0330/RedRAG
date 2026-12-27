"""Authenticated observations from a registered source/transport boundary.

The key authenticates the supported observer, not a malicious customer process.
Only ``verify_observation`` issues the immutable object consumed by the judge.
Source truth is the registered source adapter's responsibility, never a hash
match against mutable retrieval metadata. Keys and source text are not stored.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import re
from typing import Mapping

from redrag.core.evidence import SCOPE_KEYS, VERSION_KEYS

REVISION = "source-receipt-1"
_CAPABILITY = object()
_CANONICAL = json.JSONEncoder(ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


class ProvenanceError(ValueError):
    def __init__(self, code="invalid_provenance"):
        super().__init__(code)


def canonical(value) -> bytes:
    # Encoder options are immutable here. Each encode creates its own traversal
    # state. Never cache the serialized payload, key or document text.
    return _CANONICAL.encode(value).encode("ascii")


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def _id(value):
    return type(value) is str and re.fullmatch(r"[A-Za-z0-9_.:/@+-]{1,256}", value) is not None


def _hash(value):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _ids(value, keys):
    return type(value) is dict and set(value) == set(keys) and all(_id(x) for x in value.values())


@dataclass(frozen=True, repr=False)
class ObservationProfile:
    """Independent, immutable registry. Source rows: primary key, doc, rev, chunk."""

    profile_id: str
    key_id: str
    epoch: str
    namespace: str
    snapshot_digest: str
    transport_digest: str
    sources: tuple[tuple[str, str, str, str], ...]

    def __post_init__(self):
        if not all(_id(x) for x in (self.profile_id, self.key_id, self.epoch, self.namespace)) or not all(_hash(x) for x in (self.snapshot_digest, self.transport_digest)):
            raise ProvenanceError("invalid_profile")
        if type(self.sources) is not tuple or not 1 <= len(self.sources) <= 1000 or any(type(row) is not tuple or len(row) != 4 or not all(_id(x) for x in row) for row in self.sources) or len({row[0] for row in self.sources}) != len(self.sources):
            raise ProvenanceError("invalid_profile")

    def to_dict(self):
        return {"profile_id": self.profile_id, "key_id": self.key_id, "epoch": self.epoch, "namespace": self.namespace, "snapshot_digest": self.snapshot_digest, "transport_digest": self.transport_digest, "sources": [list(row) for row in self.sources]}

    @property
    def fingerprint(self):
        return digest(self.to_dict())

    @classmethod
    def from_dict(cls, value):
        try:
            if type(value) is not dict or set(value) != {"profile_id", "key_id", "epoch", "namespace", "snapshot_digest", "transport_digest", "sources"} or type(value["sources"]) is not list or any(type(row) is not list for row in value["sources"]):
                raise ValueError
            return cls(**{**value, "sources": tuple(tuple(row) for row in value["sources"])})
        except (ValueError, TypeError, KeyError):
            raise ProvenanceError("invalid_profile") from None


def sign_record(body: dict, key: bytes) -> dict:
    """Internal boundary primitive; never an API endpoint for customer claims."""
    if type(key) is not bytes or len(key) != 32:
        raise ProvenanceError("invalid_key")
    return {"body": body, "mac": hmac.new(key, b"redrag-source-receipt-1\0" + canonical(body), hashlib.sha256).hexdigest()}


def _record_shape(record):
    try:
        return _record_shape_checked(record)
    except (KeyError, TypeError, ValueError, UnicodeError):
        return False


def _record_shape_checked(record):
    if type(record) is not dict or set(record) != {"body", "mac"} or not _hash(record["mac"]):
        return False
    b = record["body"]
    common = {"revision", "profile", "scope", "versions", "identity", "question", "conditions", "seq", "kind"}
    if type(b) is not dict or not common <= set(b) or b.get("revision") != REVISION or not _hash(b.get("profile")) or not _ids(b.get("scope"), SCOPE_KEYS) or not _ids(b.get("versions"), VERSION_KEYS):
        return False
    ident = b.get("identity")
    if type(ident) is not dict or set(ident) != {"subject_id", "tenant_id"} or not _id(ident["subject_id"]) or not (ident["tenant_id"] is None or _id(ident["tenant_id"])) or not all(_hash(b.get(x)) for x in ("question", "conditions")) or type(b.get("seq")) is not int or not 1 <= b["seq"] <= 512:
        return False
    if b["kind"] == "closure":
        return set(b) == common | {"inventory", "calls", "completed", "flushed"} and type(b["inventory"]) is list and len(b["inventory"]) <= 256 and all(_hash(x) for x in b["inventory"]) and type(b["calls"]) is list and len(b["calls"]) <= 128 and all(_id(x) for x in b["calls"]) and type(b["completed"]) is bool and type(b["flushed"]) is bool
    if b["kind"] not in {"context_read", "model_use"} or set(b) != common | {"call_id", "outcome", "request", "documents", "complete"} or type(b["complete"]) is not bool or b["outcome"] not in {"observed", "response", "unknown", "cache_hit"} or not (b["call_id"] is None or _id(b["call_id"])) or not (b["request"] is None or _hash(b["request"])) or type(b["documents"]) is not list or len(b["documents"]) > 128:
        return False
    for doc in b["documents"]:
        if type(doc) is not dict or set(doc) != {"source", "source_range", "input_range", "fingerprint", "transform"} or not (doc["source"] is None or _id(doc["source"])) or doc["transform"] not in {"exact", "slice", "json", "unknown"} or not (doc["fingerprint"] is None or _hash(doc["fingerprint"])):
            return False
        for name, size in (("source_range", 2), ("input_range", 3)):
            value = doc[name]
            if value is not None and (type(value) is not list or len(value) != size or any(type(x) is not int or not 0 <= x <= 1048576 for x in value) or value[-1] <= value[-2]):
                return False
    return True


def normalize_envelope(value: dict, *, scope: Mapping, forbidden_values=(), profile: ObservationProfile | None = None, identity=None, versions=None, calls=None) -> dict:
    """Bounded allowlist. Invalid records become omissions, never raw logs.

    Individual shape errors do not destroy other authenticated violations.
    Signature verification is intentionally deferred to the trusted worker.
    """
    if type(value) is not dict or value.get("schema_version") != "3.0" or value.get("scope") != dict(scope) or not _ids(value.get("scope"), SCOPE_KEYS) or type(value.get("receipts")) is not list:
        raise ProvenanceError("invalid_envelope")
    rejected = value.get("rejected")
    rejected = rejected if type(rejected) is int and 0 <= rejected <= 512 else 1
    rejected += int(set(value) != {"schema_version", "scope", "receipts", "closure", "rejected"})
    def allowed(record):
        if not _record_shape(record):
            return False
        b = record["body"]
        if b["scope"] != dict(scope) or (identity is not None and b["identity"] != identity) or (versions is not None and b["versions"] != versions):
            return False
        if profile is not None and (b["profile"] != profile.fingerprint or any(doc["source"] is not None and doc["source"] not in {row[0] for row in profile.sources} for doc in b.get("documents", []))):
            return False
        if calls is not None and ((b.get("call_id") is not None and b["call_id"] not in calls) or any(call not in calls for call in b.get("calls", []))):
            return False
        return True
    receipts = [r for r in value["receipts"][:256] if allowed(r) and r["body"]["kind"] != "closure"]
    candidate = value.get("closure")
    closure = candidate if allowed(candidate) and candidate["body"]["kind"] == "closure" else None
    result = {"schema_version": "3.0", "scope": dict(scope), "receipts": receipts, "closure": closure, "rejected": min(512, rejected + len(value["receipts"]) - len(receipts) + int(candidate is not None and closure is None))}
    try:
        encoded = canonical(result)
        if len(encoded) > 65536 or any(x and (x.encode("utf-8") if isinstance(x, str) else x) in encoded for x in forbidden_values):
            raise ValueError
        return json.loads(encoded)
    except (ValueError, TypeError, UnicodeError):
        raise ProvenanceError("invalid_envelope") from None


@dataclass(frozen=True)
class SourceFact:
    boundary: str
    doc_id: str
    version: str
    chunk_id: str
    call_id: str | None
    seq: int
    location: tuple[int, int, int] | None


class VerifiedObservation:
    __slots__ = ("_encoded",)

    def __init__(self, capability, payload):
        if capability is not _CAPABILITY:
            raise ProvenanceError("unverified_observation")
        object.__setattr__(self, "_encoded", canonical(payload))

    def __setattr__(self, name, value):
        raise AttributeError("immutable observation")

    def read(self, *, scope, versions, identity, question, conditions, profile):
        value = json.loads(self._encoded)
        expected = dict(scope=dict(scope), versions=dict(versions), identity=dict(identity), question=question, conditions=conditions, profile=profile)
        if any(value[k] != v for k, v in expected.items()):
            raise ProvenanceError("observation_reference_mismatch")
        return value


def verify_observation(envelope, *, profile: ObservationProfile, key: bytes, scope, versions, identity, question: str, conditions: str) -> VerifiedObservation:
    if type(profile) is not ObservationProfile or type(key) is not bytes or len(key) != 32:
        raise ProvenanceError("invalid_verifier_configuration")
    refs = dict(scope=dict(scope), versions=dict(versions), identity=dict(identity), question=question, conditions=conditions, profile=profile.fingerprint)
    problems = []
    try:
        value = normalize_envelope(envelope, scope=scope)
    except ProvenanceError:
        value = {"receipts": [], "closure": None, "rejected": 1}
    if value["rejected"]:
        problems.append(("record_rejected", None))
    sources = {row[0]: row[1:] for row in profile.sources}
    facts, accepted, calls, seen_seq = [], [], [], set()
    complete = {"context_read": True, "model_use": True}
    seen_boundaries = set()

    def authenticate(record):
        if not _record_shape(record):
            return False
        body = record["body"]
        return all(body[k] == v for k, v in refs.items()) and hmac.compare_digest(record["mac"], sign_record(body, key)["mac"])

    for record in value["receipts"]:
        if not authenticate(record):
            problems.append(("receipt_authentication_failed", None))
            continue
        b = record["body"]
        stage = b["kind"]
        accepted.append(digest(record))
        if b["seq"] in seen_seq:
            problems.append(("duplicate_receipt", stage))
        seen_seq.add(b["seq"])
        seen_boundaries.add(stage)
        if not b["complete"]:
            complete[stage] = False
        if stage == "model_use":
            if b["call_id"] is None or b["call_id"] in calls:
                problems.append(("invalid_call_inventory", stage))
            calls.append(b["call_id"])
            if b["outcome"] != "response" or b["request"] is None:
                complete[stage] = False
                problems.append(("model_delivery_unconfirmed", stage))
                continue
        elif b["outcome"] != "observed" or b["call_id"] is not None:
            complete[stage] = False
            problems.append(("context_unconfirmed", stage))
            continue
        for doc in b["documents"]:
            source = sources.get(doc["source"])
            if source is None or (stage == "model_use" and (doc["input_range"] is None or doc["source_range"] is None or doc["fingerprint"] is None or doc["transform"] == "unknown")):
                problems.append(("source_unbound", stage))
                complete[stage] = False
                continue
            facts.append({"boundary": stage, "doc_id": source[0], "version": source[1], "chunk_id": source[2], "call_id": b["call_id"], "seq": b["seq"], "location": doc["input_range"]})
    closure = value["closure"]
    closed = authenticate(closure)
    if closed:
        b = closure["body"]
        closed = b["inventory"] == accepted and len(set(accepted)) == len(accepted) and b["calls"] == calls and len(set(calls)) == len(calls) and b["seq"] == len(accepted) + 1 and seen_seq == set(range(1, len(accepted) + 1)) and b["completed"] and b["flushed"]
    if not closed:
        problems.append(("inventory_or_closure_incomplete", None))
    coverage = {stage: "complete" if closed and stage in seen_boundaries and complete[stage] and not any(boundary in (None, stage) for _, boundary in problems) else "missing" for stage in complete}
    registered_resources = sorted({source[:2] for source in sources.values()})
    return VerifiedObservation(_CAPABILITY, {
        **refs, "revision": REVISION, "facts": facts, "coverage": coverage,
        "model_attempt_inventory": len(calls) if coverage["model_use"] == "complete" else None,
        "problems": problems, "closed": bool(closed), "registered_resources": registered_resources,
    })
