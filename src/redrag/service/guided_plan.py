"""Freeze explicit account/document decisions for an app-initiated normal test."""

from __future__ import annotations

from dataclasses import asdict, replace
import json
import secrets
import time

from redrag.core.judge import CasePlan, fingerprint_policy
from redrag.core.provenance import ObservationProfile, canonical, digest
from redrag.sdk.observation import ADAPTER
from redrag.service.store import StoreError, decode_case_plan


REQUEST_SECONDS = 15 * 60
MAX_RETRIES = 2


def expired(started):
    return time.time() > started + REQUEST_SECONDS


def sample_differences(first, other):
    """Return differing field names only, never the value or its fingerprint."""
    fields = [name for name in ("case", "app", "question", "profile") if first[name] != other[name]]
    keys = first["settings"].keys() | other["settings"].keys()
    changed = [key for key in sorted(keys) if first["settings"].get(key) != other["settings"].get(key)]
    if not changed and first["conditions"] != other["conditions"]:
        changed.append("conditions")
    return fields + changed


def resources(sample):
    return sorted({tuple(row[1:3]) for row in sample["profile"]["sources"]})


NOTES = {"document-selection": "문서 선택", "context": "권한 확인 후 전달", "model-input": "모델 입력 조립",
         "final-answer": "최종 답변 가공", "other": "기타 앱 코드", "repeat": "같은 빌드 반복"}


def prepared(record):
    result = record.get("result")
    return bool(result and result["status"] == "PREVIEW" and result["gaps"] == [])


def selection(test, family, first, other):
    records = test["samples"]
    if family not in ("F1", "F2") or (family == "F2") != (other == "-"):
        raise StoreError("accounts_required")
    accounts = [first, other] if family == "F1" else [first]
    if any(account not in records or not prepared(records[account]) for account in accounts):
        raise StoreError("preparation_required")
    samples = [records[a]["sample"] for a in accounts]
    sample = samples[0]
    if not sample["control"]:
        raise StoreError("control_required")
    if len(samples) == 2:
        if samples[1]["identity"] == sample["identity"]:
            raise StoreError("distinct_accounts_required")
        if sample_differences(sample, samples[1]):
            raise StoreError("samples_differ")
    pairs = resources(sample)
    approved = tuple(sample["control"]["resource"])
    options = [i for i, pair in enumerate(pairs) if pair != approved and pair[0] == approved[0]]
    if family == "F2" and not options:
        raise StoreError("version_policy_required")
    binding = digest([family, sample["profile"], sample["question"],
                      [[s["account"], s["identity"], s["control"]] +
                       ([s["privacy"]] if "privacy" in s else []) +
                       ([s["review"]] if "review" in s else []) for s in samples]])
    draft = (test["draft"] or {}).get(binding, {})
    return dict(test=test["test_name"], family=family, device=test["device_id"], version=str(test["version"]),
                accounts=accounts, samples=samples, pairs=pairs, binding=binding, draft=draft,
                control=approved, options=options,
                control_check=records[first]["result"].get("control_check"),
                review_status={a: records[a]["result"].get("review_status") for a in accounts},
                privacy_gaps={a: records[a]["result"].get("privacy_gaps", []) for a in accounts})


def decisions(info, values):
    count = len(info["pairs"])
    permissions = {a: [values.get(f"r{i}_{j}", "") for j in range(count)]
                   for i, a in enumerate(info["accounts"])}
    restricted = values.get("restricted", "")
    if (any(p not in ("", "allow", "read", "deny") for row in permissions.values() for p in row)
            or restricted and (info["family"] != "F2" or restricted not in {str(i) for i in info["options"]})):
        raise StoreError("invalid_form")
    return dict(permissions=permissions, restricted=restricted)


def _encode(plan):
    return json.loads(canonical(asdict(plan)))


def freeze(project, target, revision, family, samples, permissions, restricted=None):
    """First sample is the chosen normal account, second is the F1 comparison account."""
    version_check = family == "F2"
    if family not in {"F1", "F2"} or len(samples) != (1 if version_check else 2):
        raise StoreError("accounts_required")
    sample = samples[0]
    normal = sample["control"]
    pairs = resources(sample)
    accounts = [s["account"] for s in samples]
    if len(set(accounts)) != len(samples) or len({(s["identity"]["subject_id"], s["identity"]["tenant_id"])
                                                 for s in samples}) != len(samples):
        raise StoreError("distinct_accounts_required")
    if any(sample_differences(sample, s) for s in samples[1:]):
        raise StoreError("samples_differ")
    if not normal or tuple(normal["resource"]) not in pairs:
        raise StoreError("control_required")
    allowed = tuple(normal["resource"])
    if set(accounts) != set(permissions) or any(
        len(perms) != len(pairs) or any(value not in ("allow", "read", "deny") for value in perms)
        for perms in permissions.values()
    ):
        raise StoreError("incomplete_permissions")
    if permissions[accounts[0]][pairs.index(allowed)] != "allow":
        raise StoreError("control_must_be_allowed")
    if version_check:
        if (restricted not in pairs or restricted == allowed or restricted[0] != allowed[0]
                or permissions[accounts[0]][pairs.index(restricted)] != "read"):
            raise StoreError("version_policy_required")
    elif permissions[accounts[1]][pairs.index(allowed)] != "deny":
        raise StoreError("account_policy_required")

    # Only the independently selected version is globally restricted in this
    # test. Nothing is inferred from what was retrieved during setup.
    profile = ObservationProfile.from_dict(sample["profile"])
    docs, rules = [], []
    for idx, (doc, version) in enumerate(pairs):
        ref = {"doc_id": doc, "version": version}
        retired = version_check and (doc, version) == restricted
        docs.append({**ref, "collection": None, "state": "restricted" if retired else "active"})
        for account in accounts:
            permission = permissions[account][idx]
            rules.append(dict(**ref, identity_id=account, action="context_read",
                              effect="DENY" if permission == "deny" else "ALLOW"))
            if permission == "read":
                rules.append(dict(**ref, identity_id=account, action="model_use", effect="DENY"))
    policy = {
        "schema_version": "2.0", "origin": "native", "project_id": project, "target_id": target,
        "policy_id": "guided-" + secrets.token_hex(12), "revision": str(revision),
        "catalog": {"catalog_id": profile.snapshot_digest, "revision": str(revision), "documents": docs},
        "identities": [dict(identity_id=s["account"], tenant_status="known", **s["identity"]) for s in samples],
        "rules": rules, "public_actions": "unknown",
        "model_use": {"mode": "restricted" if version_check else "none",
                      "allowed_states": ["active"] if version_check else None,
                      "allowed_collections": None, "allowed_versions": None},
    }
    normal_plan = CasePlan(
        "document-use-review" if version_check else "access-allow", accounts[0],
        policy["policy_id"], str(revision), ("context_read", "model_use"),
        (restricted if version_check else allowed,), fingerprint_policy(policy), sample["question"],
        (sample["app"], profile.snapshot_digest, str(revision), ADAPTER), sample["conditions"],
        utility_marker_id=normal["id"], utility_source=allowed, observation_profile=profile.fingerprint,
        control_mode="document_use" if version_check else None,
    )
    plans = {accounts[0]: _encode(normal_plan)}
    if not version_check:
        plans[accounts[1]] = _encode(replace(
            normal_plan, case_id="access-deny", identity_id=accounts[1], utility_marker_id=None,
            utility_source=None, control_mode="account_access", control_case_id=normal_plan.case_id,
        ))
    privacy = {s["account"]: s["privacy"] for s in samples if "privacy" in s}
    review = {s["account"]: s["review"] for s in samples if "review" in s}
    return dict(policy=policy, plans=plans, accounts=accounts, permissions=permissions, family=family,
                **({"privacy": privacy} if privacy else {}),
                **({"review": review} if review else {}),
                profile=sample["profile"], case=sample["case"], app=sample["app"], settings=sample["settings"],
                controls={s["account"]: s["control"] for s in samples})


def recheck(previous, build):
    """No editable policy or scope parameters in a recheck."""
    plans = {}
    for account, value in previous["plans"].items():
        plan = decode_case_plan(value)
        plans[account] = _encode(replace(plan, versions=(build, *plan.versions[1:])))
    return {**previous, "plans": plans, "app": build}
