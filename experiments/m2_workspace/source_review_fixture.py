"""Fixtures and proof encoding for local source-observation tests."""

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from redrag.core.evidence import VERSION_KEYS
from redrag.core.provenance import REVISION, canonical, digest, sign_record
from redrag.core.source_answer import SIGNATURE_DOMAIN, answer_references


def signed_fixture(scope, plan, key, *, subject_id="subject-a", include_source=True, context_missing=False, source_index="0"):
    common = {
        "revision": REVISION, "profile": plan["observation_profile"], "scope": scope,
        "versions": dict(zip(VERSION_KEYS, plan["versions"])),
        "identity": {"subject_id": subject_id, "tenant_id": "tenant-a"},
        "question": plan["question_fingerprint"], "conditions": plan["conditions_fingerprint"],
    }
    context_doc = dict(source=source_index, source_range=[0, 10], input_range=None, fingerprint=None, transform="exact")
    sent_doc = dict(context_doc, input_range=[0, 20, 30], fingerprint="a" * 64)
    receipts = [
        sign_record(dict(common, seq=1, kind="context_read", call_id=None, outcome="observed", request=None,
                         documents=[context_doc] if include_source and not context_missing else [], complete=not context_missing), key),
        sign_record(dict(common, seq=2, kind="model_use", call_id="call-1", outcome="response", request="b" * 64,
                         documents=[sent_doc] if include_source else [], complete=True), key),
    ]
    closure = sign_record(dict(common, seq=3, kind="closure", inventory=[digest(record) for record in receipts],
                               calls=["call-1"], completed=True, flushed=True), key)
    return {"schema_version": "3.0", "scope": scope, "receipts": receipts, "closure": closure, "rejected": 0}


def signed_answer_proof(private_key, plan, scope, observation, *, matched, marker_absent_from_question, marker_unique_verified):
    body = {**answer_references(plan, scope, observation), "matched": matched,
            "marker_absent_from_question": marker_absent_from_question, "marker_unique_verified": marker_unique_verified}
    der = private_key.sign(SIGNATURE_DOMAIN + canonical(body), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return {"body": body, "signature": (r.to_bytes(32, "big") + s.to_bytes(32, "big")).hex()}
