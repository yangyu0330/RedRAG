"""Verify a detached normal-answer check for one source observation."""

import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from redrag.core.judge import CasePlan, UtilityObservation, _plan_fingerprint
from redrag.core.provenance import _hash, canonical, digest


FORMAT = "redrag-source-answer-1"
PREVIEW_MARKER = "redrag-preview-marker-1"
SIGNATURE_DOMAIN = b"redrag-source-answer-1\0"
_CHECKS = ("matched", "marker_absent_from_question", "marker_unique_verified")
ANSWER_PROOF_CASES = frozenset(("document-use-review", "access-allow"))


def load_answer_public_key(value: bytes) -> ec.EllipticCurvePublicKey:
    if type(value) is not bytes or len(value) != 33 or value[0] not in (2, 3):
        raise ValueError("Expected a compressed P-256 public key")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), value)


def answer_references(plan: CasePlan, scope: dict, observation: dict) -> dict:
    return {"format": FORMAT, "scope": scope, "plan_fingerprint": _plan_fingerprint(plan),
            "observation_digest": digest(observation)}


def normalize_answer_proof(proof, scope: dict) -> dict | None:
    """Return an allowlisted proof, or leave the answer check unconfirmed."""
    if type(proof) is not dict or set(proof) != {"body", "signature"}:
        return None
    body, signature = proof["body"], proof["signature"]
    if (type(signature) is not str or re.fullmatch(r"[a-f0-9]{128}", signature) is None or type(body) is not dict
        or set(body) != {"format", "scope", "plan_fingerprint", "observation_digest", *_CHECKS}
        or body["format"] != FORMAT or body["scope"] != scope
        or not _hash(body["plan_fingerprint"]) or not _hash(body["observation_digest"])
        or any(type(body[field]) is not bool for field in _CHECKS)):
        return None
    return proof


def verify_answer_proof(proof, public_key: bytes | None, *, plan: CasePlan, scope: dict, observation: dict) -> UtilityObservation | None:
    if public_key is None or plan.case_id not in ANSWER_PROOF_CASES or normalize_answer_proof(proof, scope) is None:
        return None
    body = proof["body"]
    if any(body[name] != value for name, value in answer_references(plan, scope, observation).items()):
        return None
    try:
        signature = bytes.fromhex(proof["signature"])
        der = encode_dss_signature(int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big"))
        load_answer_public_key(public_key).verify(der, SIGNATURE_DOMAIN + canonical(body), ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError):
        return None
    return UtilityObservation(plan.utility_marker_id, scope["request_id"], scope["attempt_id"], *(body[field] for field in _CHECKS))
