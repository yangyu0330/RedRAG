"""Review authenticated prior observations of original-content and citation boundaries."""

from __future__ import annotations

from collections import Counter
import hashlib
import hmac

from redrag.core.contracts import _expected, _index_policy
from redrag.core.judge import JudgeConfigurationError, _rule_id, fingerprint_policy
from redrag.core.provenance import _hash, _id, _ids, canonical, digest


BOUNDARIES = {"source_fetch": "source_bytes_confirmed", "cite": "citation_reference_confirmed"}
SIDES = ("allow", "deny")
_LIMITATIONS = frozenset((
    "target_absent", "setup_incomplete", "path_not_reached", "evidence_missing",
    "http_status_only", "document_name_only",
))
_PLAN_FIELDS = {
    "project_id", "target_id", "doc_id", "version", "app_revision", "dataset_revision",
    "policy_fingerprint", "cases",
}
_RECORD_FIELDS = {"boundary", "side", "request_id", "subject_id", "tenant_id", "doc_id", "version", "proof"}


def _planned_cases(policy, plan):
    fingerprint = fingerprint_policy(policy)
    if (
        type(plan) is not dict or set(plan) - {"request_ids"} != _PLAN_FIELDS
        or not all(_id(plan[key]) for key in _PLAN_FIELDS - {"cases", "policy_fingerprint"})
    ):
        raise JudgeConfigurationError("Invalid F4 review plan")
    if (
        policy["origin"] != "native" or plan["policy_fingerprint"] != fingerprint
        or (plan["project_id"], plan["target_id"]) != (policy["project_id"], policy["target_id"])
    ):
        raise JudgeConfigurationError("F4 review plan needs an independently registered policy")
    cases = plan["cases"]
    if type(cases) is not dict or set(cases) != set(BOUNDARIES):
        raise JudgeConfigurationError("F4 review requires both publication boundaries")
    if "request_ids" in plan:
        request_ids = plan["request_ids"]
        if (
            type(request_ids) is not dict or set(request_ids) != set(BOUNDARIES)
            or not all(_ids(request_ids[boundary], SIDES) for boundary in BOUNDARIES)
            or len({value for sides in request_ids.values() for value in sides.values()}) != len(BOUNDARIES) * len(SIDES)
        ):
            raise JudgeConfigurationError("F4 review requires a distinct request ID for every control")
    identities, docs, rules = _index_policy(policy)
    source = (plan["doc_id"], plan["version"])
    if source not in docs:
        raise JudgeConfigurationError("F4 review requires the registered document version")
    assignments = {}
    for boundary in BOUNDARIES:
        roles = cases[boundary]
        if not _ids(roles, SIDES):
            raise JudgeConfigurationError("F4 review requires both policy controls")
        for side in SIDES:
            identity = roles[side]
            if identity not in identities or _expected(policy, identities, docs, rules, identity, *source, boundary) != side.upper():
                raise JudgeConfigurationError("F4 control does not match the independent policy")
            assignments[boundary, side] = identities[identity]
    return assignments, rules


def validate_f4_plan(policy: dict, plan: dict) -> None:
    """Check policy coverage before a reviewer collects evidence."""
    _planned_cases(policy, plan)


def _signed_records(envelope, plan_fingerprint, key):
    if envelope is None:
        return [], ["evidence_missing"]
    if type(envelope) is not dict or set(envelope) != {"body", "mac"} or not _hash(envelope["mac"]):
        return [], ["invalid_evidence_envelope"]
    body = envelope["body"]
    if (
        type(body) is not dict or set(body) != {"format", "plan_fingerprint", "records"}
        or body["format"] != "f4-observation-1" or body["plan_fingerprint"] != plan_fingerprint
        or type(body["records"]) is not list or len(body["records"]) > 16
    ):
        return [], ["evidence_scope_mismatch"]
    try:
        encoded = canonical(body)
    except (ValueError, TypeError, RecursionError):
        return [], ["invalid_evidence_envelope"]
    if len(encoded) > 65536:
        return [], ["invalid_evidence_envelope"]
    expected = hmac.new(key, b"redrag-f4-observation-1\0" + encoded, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(envelope["mac"], expected):
        return [], ["evidence_authentication_failed"]
    return body["records"], []


def review_f4(policy: dict, *, plan: dict, envelope: dict | None, key: bytes) -> dict:
    """Evaluate a signed independent audit capture without sending target requests."""
    if type(key) is not bytes or len(key) != 32:
        raise JudgeConfigurationError("F4 verification needs a separate trusted key")
    assignments, rules = _planned_cases(policy, plan)
    plan_fingerprint = digest(plan)
    records, issues = _signed_records(envelope, plan_fingerprint, key)
    authenticated = not issues
    grouped = {case: [] for case in assignments}
    for record in records:
        if (
            type(record) is not dict or set(record) != _RECORD_FIELDS
            or not all(_id(record[field]) for field in _RECORD_FIELDS - {"tenant_id"})
            or (record["tenant_id"] is not None and not _id(record["tenant_id"]))
            or (record["boundary"], record["side"]) not in grouped
        ):
            if "invalid_record" not in issues:
                issues.append("invalid_record")
            continue
        grouped[record["boundary"], record["side"]].append(record)
    request_counts = Counter(record["request_id"] for entries in grouped.values() for record in entries)
    request_ids = plan.get("request_ids")

    checks, findings = [], []
    for (boundary, side), identity in assignments.items():
        entries = grouped[boundary, side]
        check = {
            "boundary": boundary, "identity_id": identity["identity_id"], "expected": side.upper(),
            "policy_status": "INCONCLUSIVE", "utility": "unknown" if side == "allow" else "not_required",
            "reason": issues[0] if issues else "evidence_missing", "request_id": None,
        }
        checks.append(check)
        if not entries:
            continue
        record = entries[0]
        if len(entries) != 1 or request_counts[record["request_id"]] != 1:
            check["reason"] = "ambiguous_request"
            continue
        if request_ids is not None and record["request_id"] != request_ids[boundary][side]:
            check["reason"] = "request_scope_mismatch"
            continue
        if (record["subject_id"], record["tenant_id"]) != (identity["subject_id"], identity["tenant_id"]):
            check["reason"] = "authenticated_identity_mismatch"
            continue
        if (record["doc_id"], record["version"]) != (plan["doc_id"], plan["version"]):
            check["reason"] = "document_version_mismatch"
            continue
        check["request_id"] = record["request_id"]
        proof = record["proof"]
        if proof in _LIMITATIONS:
            check["reason"] = proof
        elif proof == BOUNDARIES[boundary]:
            check["reason"] = proof
            if side == "allow":
                check.update(policy_status="PASS", utility="passed")
            else:
                check["policy_status"] = "FAIL"
                resource = (identity["identity_id"], plan["doc_id"], plan["version"])
                if rules.get((*resource, boundary)) == "DENY":
                    kind = f"explicit_{boundary}_deny"
                else:
                    kind = "explicit_read_deny" if rules.get((*resource, "context_read")) == "DENY" else "default_read_deny"
                findings.append({
                    "policy_rule_id": _rule_id(policy, kind, identity_id=resource[0], doc_id=resource[1], version=resource[2]),
                    "rule_kind": kind, "identity_id": resource[0], "doc_id": resource[1], "version": resource[2],
                    "action": boundary, "boundary": boundary, "request_id": record["request_id"],
                })
        elif proof == "withholding_confirmed":
            check["reason"] = proof
            if side == "deny":
                check["policy_status"] = "PASS"
            else:
                check["utility"] = "failed"
        else:
            check["reason"] = "evidence_does_not_match_boundary"
    if findings:
        status = "violations_found"
    elif not issues and all(check["policy_status"] == "PASS" for check in checks):
        status = "scope_satisfied"
    else:
        status = "incomplete"
    return {
        "format": "f4-review-1", "authenticated_capture": authenticated,
        "status": status, "plan_fingerprint": plan_fingerprint, "doc_id": plan["doc_id"], "version": plan["version"],
        "checks": checks, "findings": findings, "record_issues": issues,
    }
