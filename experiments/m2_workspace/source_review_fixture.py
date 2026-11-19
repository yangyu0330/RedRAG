"""Synthetic signed source observations for verifier tests. No app requests."""

from redrag.core.evidence import VERSION_KEYS
from redrag.core.provenance import REVISION, digest, sign_record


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
