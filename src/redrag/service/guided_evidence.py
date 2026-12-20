"""Bind a paired app's ordinary authenticated request to a browser-approved plan."""

from __future__ import annotations

import json
import secrets

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from redrag.core import answer_review as wire
from redrag.core.answer_privacy import GAPS, valid_review, valid_spec
from redrag.core.evidence import SCOPE_KEYS, VERSION_KEYS
from redrag.core.judge import CONDITION_IDS, CONDITION_PARAMETERS, _plan_fingerprint
from redrag.core.provenance import (ObservationProfile, ProvenanceError, _hash, canonical, digest,
                                    normalize_envelope, verify_observation)
from redrag.core.source_answer import PREVIEW_MARKER, load_answer_public_key
from redrag.core.source_comparison import verify_start
from redrag.sdk.ledger import identifier
from redrag.sdk.observation import ADAPTER
from redrag.service.guided_plan import resources
from redrag.service.store import StoreError, decode_case_plan
from redrag.service.web_source_reviews import _verify_review


def checked_sample(project, sample):
    if type(sample) is not dict or set(sample) - {"privacy", "review"} != {
        "case", "account", "identity", "question", "conditions", "settings", "app", "profile", "control",
    }:
        raise StoreError("invalid_sample")
    for field in ("case", "account", "app"):
        identifier(sample[field])
    if (type(sample["settings"]) is not dict
            or set(sample["settings"]) != set(CONDITION_IDS + CONDITION_PARAMETERS)
            or not all(_hash(v) for v in sample["settings"].values())):
        raise StoreError("invalid_sample")
    who = sample["identity"]
    if type(who) is not dict or set(who) != {"subject_id", "tenant_id"}:
        raise StoreError("invalid_identity")
    identifier(who["subject_id"])
    if who["tenant_id"] is not None:
        identifier(who["tenant_id"])
    profile = ObservationProfile.from_dict(sample["profile"])
    if (profile.namespace != project or profile.profile_id != "sdk-text-chat"
            or not _hash(sample["question"]) or not _hash(sample["conditions"])
            or sample["app"].lower() in {"unknown", "unconfigured", "unreported"}):
        raise StoreError("invalid_sample")
    for index, (source, doc, version, chunk) in enumerate(profile.sources):
        if source != str(index):
            raise StoreError("invalid_sample")
        for alias in (doc, version, chunk):
            identifier(alias)
    pairs = resources(sample)
    if "privacy" in sample and not valid_spec(sample["privacy"], pairs):
        raise StoreError("invalid_sample")
    if "review" in sample and not wire.valid_plan(sample["review"]):
        raise StoreError("invalid_sample")
    if len(pairs) > 128 or len({row[1:] for row in profile.sources}) != len(profile.sources):
        raise StoreError("invalid_sample")
    control = sample["control"]
    if control is not None and (type(control) is not dict or set(control) != {"resource", "id"}
                                or not _hash(control["id"]) or type(control["resource"]) is not list
                                or tuple(control["resource"]) not in pairs):
        raise StoreError("invalid_control")
    return sample


def new_request(project, target, sample, plan=None):
    """Issue new scope at request entry, before any app inference."""
    scope = {k: secrets.token_hex(16) for k in SCOPE_KEYS}
    scope.update(project_id=project, target_id=target, identity_id=sample["account"],
                 case_id=plan["case_id"] if plan else "preview")
    return {"scope": scope, "revision": plan["policy_revision"] if plan else "preview",
            "plan": _plan_fingerprint(decode_case_plan(plan)) if plan else None}


def match_sample(frozen, sample):
    account = sample["account"]
    plan = frozen["plans"].get(account)
    if not plan:
        return ["account"]
    actor = next(i for i in frozen["policy"]["identities"] if i["identity_id"] == account)
    fields = dict(identity={k: actor[k] for k in ("subject_id", "tenant_id")},
                  question=plan["question_fingerprint"], conditions=plan["conditions_fingerprint"],
                  case=frozen["case"], profile=frozen["profile"], control=frozen["controls"][account], app=frozen["app"])
    changes = [field for field, expected in fields.items() if sample[field] != expected]
    if sample.get("privacy") != frozen.get("privacy", {}).get(account):
        changes.append("privacy")
    if sample.get("review") != frozen.get("review", {}).get(account):
        changes.append("review")
    if frozen.get("settings"):
        changes.extend(k for k, value in frozen["settings"].items() if sample["settings"].get(k) != value)
    return changes


def _verify_assertion(assertion, public, scope, sample, observation, start, answer, privacy, review, plan):
    if type(assertion) is not dict or set(assertion) != {"body", "signature"}:
        raise StoreError("invalid_assertion")
    body = assertion["body"]
    if (type(body) is not dict or type(body.get("answer_received")) is not bool
            or (body.get("transport") is not None and not _hash(body["transport"]))):
        raise StoreError("invalid_assertion")
    expected = {"scope": digest(scope), "sample": digest(sample), "observation": digest(observation),
                "transport": body.get("transport"), "start": digest(start), "answer": digest(answer),
                "answer_received": body["answer_received"]}
    if "privacy" in sample:
        if not valid_review(privacy, sample["privacy"], body["answer_received"]):
            raise StoreError("invalid_assertion")
        expected["privacy"] = digest(privacy)
    domain = b"redrag-linked-request-1\0"
    if "review" in sample:
        if (not wire.valid_result(review, sample["review"], body["answer_received"])
                or not wire.agrees_with_receipts(review, observation, body.get("transport"))):
            raise StoreError("invalid_assertion")
        domain = wire.DOMAIN
        expected.update(review=digest(review), plan=plan)
    if body != expected:
        raise StoreError("invalid_assertion")
    try:
        sig = bytes.fromhex(assertion["signature"])
        if len(sig) != 64:
            raise ValueError
        der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
        load_answer_public_key(public).verify(der, domain + canonical(body),
                                             ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError, TypeError):
        raise StoreError("invalid_assertion") from None


def _project_review(review, verified):
    """A valid assertion alone cannot establish that the input receipts were authentic."""
    if review.get("stage") == "linked" and verified.get("model_attempt_inventory") != 1:
        return dict(format=wire.RESULT, received=review["received"], status="unverified")
    return review


def _preview_control(control, facts, answer, received):
    """Only a complete stage can confirm absence. Older SDKs do not report a match."""
    if answer is not None and (
        not control or not received or type(answer) is not dict or set(answer) != {"format", "matched"}
        or answer["format"] != PREVIEW_MARKER or type(answer["matched"]) is not bool
    ):
        raise StoreError("invalid_assertion")
    if not control:
        return None
    doc, version = control["resource"]
    reached = {row["boundary"] for row in facts["facts"]
               if (row["doc_id"], row["version"]) == (doc, version)}
    check = {"marker": answer["matched"] if answer and facts["closed"] else None}
    for stage, status in facts["coverage"].items():
        check[stage] = True if stage in reached else None
        if stage not in reached and status == "complete":
            check[stage] = False
    return check


def evaluate_packet(sample, request, packet, key, public, frozen=None):
    """Never use a client verdict. Retain only normalized, server-evaluated facts."""
    checked_sample(request["scope"]["project_id"], sample)
    fields = {"observation", "assertion", "start_proof", "answer_proof"}
    if "privacy" in sample:
        fields.add("privacy")
    if "review" in sample:
        fields.add("review")
    if type(packet) is not dict or set(packet) != fields:
        raise StoreError("invalid_receipt")
    scope = request["scope"]
    if sample["account"] != scope["identity_id"] or (frozen and match_sample(frozen, sample)):
        raise StoreError("sample_changed")
    profile = ObservationProfile.from_dict(sample["profile"])
    versions = dict(zip(VERSION_KEYS, (sample["app"], profile.snapshot_digest, request["revision"], ADAPTER)))
    try:
        envelope = normalize_envelope(packet["observation"], profile=profile, scope=scope,
                                      identity=sample["identity"], versions=versions)
    except ProvenanceError:
        raise StoreError("invalid_receipt") from None
    start, answer = packet["start_proof"], packet["answer_proof"]
    _verify_assertion(packet["assertion"], public, scope, sample, envelope, start, answer, packet.get("privacy"),
                      packet.get("review"), request["plan"])
    if not frozen:
        refs = dict(scope=scope, versions=versions, identity=sample["identity"],
                    question=sample["question"], conditions=sample["conditions"])
        verified = verify_observation(envelope, profile=profile, key=key, **refs)
        facts = verified.read(profile=profile.fingerprint, **refs)
        gaps = [stage for stage, status in facts["coverage"].items() if status != "complete"]
        if facts["model_attempt_inventory"] != 1 or not packet["assertion"]["body"]["transport"]:
            gaps.append("transport")
        if not verify_start(start, scope, key, envelope):
            gaps.append("baseline")
        received = packet["assertion"]["body"]["answer_received"]
        if sample["control"] and not received:
            gaps.append("answer")
        preview = {"status": "PREVIEW", "gaps": gaps, "coverage": facts["coverage"],
                   "model_attempt_inventory": facts["model_attempt_inventory"]}
        control = _preview_control(sample["control"], facts, answer, received)
        if control:
            preview["control_check"] = control
        # Surface setup problems without reusing any preview classification as a verdict.
        if "privacy" in sample:
            preview["privacy_gaps"] = sorted({row["meaning"] for row in packet["privacy"]
                                               if row["meaning"] in GAPS and row["meaning"] != "not_run"})
        if "review" in sample:
            info = _project_review(packet["review"], facts)
            preview["review_status"] = dict(status=info["status"], received=info["received"],
                                            fields=info.get("fields", {}).get("execution"),
                                            prose=info.get("prose", {}).get("state"))
        return preview
    if isinstance(answer, dict) and answer.get("format") == PREVIEW_MARKER:
        raise StoreError("invalid_assertion")
    plan = frozen["plans"][sample["account"]]
    if (scope["case_id"] != plan["case_id"] or scope["target_id"] != frozen["policy"]["target_id"]
            or request["plan"] != _plan_fingerprint(decode_case_plan(plan))):
        raise StoreError("sample_changed")
    row = {"profile": sample["profile"], "scope": scope, "plan": plan, "trusted_identity": sample["identity"],
           "snapshot": frozen["policy"], "answer_proof": answer, "answer_public_key": public,
           "evidence": {"observation": envelope, "start_proof": start},
           "access_role": "deny" if plan["case_id"] == "access-deny" else "allow"}
    result = _verify_review(row, key)
    if result["answer_proof_verified"]:
        # Utility can fail because the document was absent even when the marker matched.
        result["answer_marker_matched"] = answer["body"]["matched"]
    if result["baseline_fingerprint"]:
        result["initial_fields"] = start["body"].get("fields", {})
    result["transport"] = packet["assertion"]["body"]["transport"]
    if "privacy" in sample:
        result["privacy"] = packet["privacy"]
    if "review" in sample:
        result["review"] = _project_review(packet["review"], result)
    return json.loads(canonical(result))
