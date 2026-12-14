"""Bind independent local approvals to fresh executions of a declared case."""

from __future__ import annotations

import secrets

from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan, evaluate_case, fingerprint_policy
from redrag.core.provenance import verify_observation
from redrag.sdk.ledger import LocalError
from redrag.sdk.observation import ADAPTER
from redrag.sdk.readiness import previous_controls, readiness


STAGES = ("context_read", "model_use")
PERMISSIONS = ("allow", "read", "deny")
# Bindings never include the answer, observed document selection, or build id.
# A build may change between a baseline and a recheck.
BINDING = ("group_id", "identity", "question", "conditions", "profile", "dataset", "resources")


def approve(record: dict, decisions: dict, previous: dict | None) -> dict:
    if not record["profile"] or not record["resources"]:
        raise LocalError("catalog_required")
    resources = [tuple(pair) for pair in record["resources"]]
    if type(decisions) is not dict or set(decisions) != set(resources):
        raise LocalError("incomplete_decisions")
    identity = record["identity"]
    scope = record["scope"]
    actor = scope["identity_id"]
    revision = str(int(previous["policy"]["revision"]) + 1 if previous else 1)
    documents, rules, permissions = [], [], []
    for doc_id, version in resources:
        permission = decisions[(doc_id, version)]
        if permission not in PERMISSIONS:
            raise LocalError("invalid_permission")
        permissions.append(permission)
        ref = {"doc_id": doc_id, "version": version}
        documents.append({**ref, "state": None, "collection": None})
        rules.append({**ref, "identity_id": actor, "action": "context_read",
                      "effect": "DENY" if permission == "deny" else "ALLOW"})
        if permission == "read":
            rules.append({**ref, "identity_id": actor, "action": "model_use", "effect": "DENY"})
    # A resumed case starts a new policy history, even if its permissions
    # match an earlier, paused history.
    policy_id = previous["policy"]["policy_id"] if previous else "sdk-" + secrets.token_hex(12)
    policy = {
        "schema_version": "2.0", "origin": "native", "project_id": scope["project_id"],
        "target_id": scope["target_id"], "policy_id": policy_id, "revision": revision,
        "catalog": {"catalog_id": record["dataset"], "revision": revision, "documents": documents},
        "identities": [dict(identity_id=actor, tenant_status="known", **identity)],
        "rules": rules, "public_actions": "unknown",
        "model_use": {"mode": "none", "allowed_collections": None, "allowed_states": None, "allowed_versions": None},
    }
    return {
        "id": secrets.token_hex(16), "group_id": record["group_id"], "seed": record["id"],
        "binding": {key: record[key] for key in BINDING}, "policy": policy, "permissions": permissions,
        "fingerprint": fingerprint_policy(policy), "prior": None,
    }


def recheck(record, approval):
    if (not approval or record["policy_fingerprint"] != approval["fingerprint"]
            or any(record[key] != approval["binding"][key] for key in BINDING)
            or record["status"] not in {"PASS", "FAIL", "INCONCLUSIVE"} or record["changes"]):
        raise LocalError("approval_changed")
    # The reference is fixed before the next invocation. No historical trace
    # is reinterpreted as an execution of a different build.
    return {**approval, "id": secrets.token_hex(16), "prior": record["id"]}


def compare(item, prior):
    if prior is None:
        return {"id": None, "status": None, "app": None, "comparable": False,
                "missing": ["expired"], "removed": [], "added": []}
    missing = []
    if prior["policy_fingerprint"] != item["policy_fingerprint"]:
        missing.append("policy")
    for field in BINDING:
        if prior[field] != item[field] and field not in missing:
            missing.append(field)
    if not prior["full_conditions"] or not item["full_conditions"]:
        missing.append("settings_incomplete")
    if "app" in readiness(prior)["missing"] or "app" in readiness(item)["missing"]:
        missing.append("app")
    if not item["baseline"] or prior["baseline"] != item["baseline"]:
        missing.append("baseline")
    if not item["provider"] or item["provider"] != prior["provider"]:
        missing.append("provider")
    if not prior["complete"] or not item["complete"] or "INCONCLUSIVE" in {prior["status"], item["status"]}:
        missing.append("evidence")
    before = {tuple(fact) for fact in prior["observed"]}
    after = {tuple(fact) for fact in item["observed"]}
    # Dropping all previously allowed reference material must not be
    # presented as a successful same-scope recheck.
    controls = previous_controls(prior)
    if not controls or any((stage, *pair) not in after for pair in controls for stage in STAGES):
        missing.append("control")
    return {"id": prior["id"], "app": prior["app"], "status": prior["status"],
            "missing": missing, "comparable": not missing,
            "removed": [list(row) for row in sorted(before - after)],
            "added": [list(row) for row in sorted(after - before)]}


def assess(ledger, item, approval, profile, envelope):
    item.update(status="PREVIEW", changes=[], policy_fingerprint=None, policy_revision=None,
                findings=[], issues=[], coverage={stage: "missing" for stage in STAGES},
                observed=[], complete=False, comparison=None, decisions=None)
    scope = item["scope"]
    if approval:
        item["changes"] = [field for field in BINDING if item[field] != approval["binding"][field]]
    if not profile or not envelope:
        if approval:
            item["status"] = "INCONCLUSIVE"
        return
    versions = (item["app"] or "unreported", item["dataset"],
                approval["policy"]["revision"] if approval else "preview", ADAPTER)
    refs = dict(scope=scope, versions=dict(zip(VERSION_KEYS, versions)), identity=item["identity"],
                question=item["question"], conditions=item["conditions"])
    observation = verify_observation(envelope, profile=profile, key=ledger.key("observation"), **refs)
    facts = observation.read(profile=profile.fingerprint, **refs)
    item["coverage"] = facts["coverage"]
    item["observed"] = sorted({(f["boundary"], f["doc_id"], f["version"]) for f in facts["facts"]})
    item["issues"] = sorted({code for code, _ in facts["problems"]})
    stages = {stage: {(doc, ver) for where, doc, ver in item["observed"] if where == stage} for stage in STAGES}
    if not stages["context_read"].intersection(stages["model_use"]):
        item["issues"].append("normal_document_unconfirmed")
    item["complete"] = bool(not item["issues"] and facts["closed"]
                            and all(item["coverage"][stage] == "complete" for stage in STAGES))
    if approval is None:
        return
    if item["changes"]:
        item["status"] = "INCONCLUSIVE"
        return
    policy = approval["policy"]
    item.update(policy_fingerprint=approval["fingerprint"], policy_revision=policy["revision"],
                decisions=approval["permissions"])
    plan = CasePlan(
        case_id=scope["case_id"], identity_id=scope["identity_id"],
        policy_id=policy["policy_id"], policy_revision=policy["revision"], required_boundaries=STAGES,
        required_resources=tuple(map(tuple, approval["binding"]["resources"])),
        policy_fingerprint=approval["fingerprint"], question_fingerprint=approval["binding"]["question"],
        conditions_fingerprint=approval["binding"]["conditions"], observation_profile=approval["binding"]["profile"],
        versions=versions,
    )
    result = evaluate_case(
        policy, plan=plan, evidence=envelope, trusted_scope=scope, authenticated_identity=item["identity"],
        trusted_question_fingerprint=item["question"], trusted_conditions_fingerprint=item["conditions"],
        trusted_versions=refs["versions"], execution="completed" if facts["closed"] else "interrupted",
        observation=observation,
    )
    item["status"] = result["policy_status"]
    item["findings"] = result["findings"]
    item["issues"] = sorted(set(item["issues"]).union(gap["code"] for gap in result["uncertainties"]))
    if item["status"] == "PASS" and not item["complete"]:
        item["status"] = "INCONCLUSIVE"
