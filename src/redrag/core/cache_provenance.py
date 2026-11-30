"""Authenticated cache branch metadata for explicitly supported direct adapters.

This verifies a cache event, not a policy verdict or semantic derivation. The
sequence worker must correlate the producer request and independently verify
the returned bytes/registered marker. A hit alone proves no disclosure.
"""

from dataclasses import dataclass
import hmac
import hashlib

from redrag.core.provenance import ObservationProfile, canonical


FORMAT = "redrag-cache-observation-1"
DOMAIN = b"redrag-cache-observation-1\0"
FIELDS = frozenset({"format","scope","profile","identity","versions","question","conditions",
                    "hit","entry_id","account_scope","producer_request","source_rows","returned","authorization_checked","complete"})


def state_comparison_keys(root_key: bytes, project: str, target: str, profile: str) -> tuple[bytes,bytes]:
    """Different keys and domains, scoped to one registered observer context."""
    from redrag.core.provenance import _hash,_id
    if type(root_key) is not bytes or len(root_key) != 32 or not _id(project) or not _id(target) or not _hash(profile):
        raise ValueError("invalid_cache_verifier_configuration")
    context = canonical({"project_id":project,"target_id":target,"profile":profile})
    return tuple(hmac.new(root_key,domain+b"\0"+context,hashlib.sha256).digest() for domain in
                 (b"redrag-state-question-key-1",b"redrag-state-conditions-key-1"))


def sign_cache_record(body: dict, key: bytes) -> dict:
    return {"body":body,"mac":hmac.new(key,DOMAIN+canonical(body),hashlib.sha256).hexdigest()}


@dataclass(frozen=True)
class CacheObservation:
    verified: bool
    hit: bool | None
    entry_id: str | None
    account_scope: str | None
    producer_request: str | None
    sources: tuple[tuple[str,str,str],...]
    returned: bool | None
    authorization_checked: bool | None
    complete: bool
    reasons: tuple[str,...]


def verify_cache_record(envelope, *, profile: ObservationProfile, key: bytes, scope: dict,
                        identity: dict, versions: dict, question: str, conditions: str) -> CacheObservation:
    from redrag.core.provenance import _hash, _id
    if type(profile) is not ObservationProfile or type(key) is not bytes or len(key) != 32:
        raise ValueError("invalid_cache_verifier_configuration")

    def unknown(reason):
        return CacheObservation(False,None,None,None,None,(),None,None,False,(reason,))

    if type(envelope) is not dict or set(envelope) != {"body","mac"} or not _hash(envelope["mac"]):
        return unknown("cache_evidence_missing_or_invalid")
    body = envelope["body"]
    if type(body) is not dict or set(body) != FIELDS:
        return unknown("cache_record_shape_invalid")
    if (body["format"] != FORMAT or body["profile"] != profile.fingerprint
            or body["scope"] != scope or body["identity"] != identity or body["versions"] != versions
            or body["question"] != question or body["conditions"] != conditions):
        return unknown("cache_record_reference_mismatch")
    if (type(body["hit"]) is not bool or type(body["returned"]) is not bool or type(body["complete"]) is not bool
            or body["authorization_checked"] not in (True,False,None)
            or (body["authorization_checked"] is not None and type(body["authorization_checked"]) is not bool)
            or type(body["source_rows"]) is not list or len(body["source_rows"]) > 128
            or any(not _id(row) for row in body["source_rows"]) or len(set(body["source_rows"])) != len(body["source_rows"])):
        return unknown("cache_record_shape_invalid")
    present = (body["entry_id"],body["account_scope"],body["producer_request"])
    if body["hit"]:
        if any(not _id(value) for value in present) or not body["source_rows"]:
            return unknown("cache_lineage_missing")
    elif body["returned"] or any(value is not None for value in present) or body["source_rows"]:
        # A miss is not a fabricated hit or a fabricated cached return.
        return unknown("cache_miss_metadata_conflict")
    try:
        if not hmac.compare_digest(envelope["mac"],sign_cache_record(body,key)["mac"]):
            return unknown("cache_record_authentication_failed")
    except (TypeError,ValueError,RecursionError):
        return unknown("cache_record_shape_invalid")
    registered = {row[0]:row[1:] for row in profile.sources}
    sources,missing = [],False
    for row in body["source_rows"]:
        if row not in registered:
            missing = True
        else:
            sources.append(registered[row])
    reasons = []
    if missing:
        reasons.append("cache_source_unregistered")
    if not body["complete"]:
        reasons.append("cache_observation_incomplete")
    return CacheObservation(True,body["hit"],body["entry_id"],body["account_scope"],body["producer_request"],
                            tuple(sources),body["returned"],body["authorization_checked"],not reasons,tuple(reasons))
