"""Deterministic F1/F2 policy checks over bounded, request-scoped evidence.

Evidence remains a customer's claim; callers must supply independently trusted
request, identity and version references. No verdict proves an entire app safe.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import re
from typing import Any, Mapping

from redrag.core.contracts import ContractError, _check_structure, _index_policy, _expected
from redrag.core.evidence import VERSION_KEYS, validate_evidence
from redrag.core.provenance import REVISION, ProvenanceError, VerifiedObservation


BOUNDARIES = ("context_read", "model_use", "answer_disclose")
EXECUTIONS = frozenset(("completed", "error", "interrupted", "not_executed"))


class JudgeConfigurationError(ValueError):
    pass


@dataclass(frozen=True)
class CasePlan:
    case_id: str
    identity_id: str
    policy_id: str
    policy_revision: str
    required_boundaries: tuple[str, ...]
    required_resources: tuple[tuple[str, str], ...]
    policy_fingerprint: str
    question_fingerprint: str
    versions: tuple[str, str, str, str]
    conditions_fingerprint: str
    required: bool = True
    utility_marker_id: str | None = None
    utility_source: tuple[str, str] | None = None
    control_case_id: str | None = None
    output_markers: tuple[tuple[str, str, str], ...] = ()
    observation_profile: str | None = None
    control_mode: str | None = None

    def __post_init__(self):
        if self.observation_profile is not None and (type(self.observation_profile) is not str or re.fullmatch(r"[a-f0-9]{64}", self.observation_profile) is None):
            raise JudgeConfigurationError("Invalid observation profile")
        ids = (self.case_id, self.identity_id, self.policy_id, self.policy_revision)
        if any(type(value) is not str or not value or len(value) > 256 for value in ids):
            raise JudgeConfigurationError("Invalid predeclared case")
        if type(self.required_boundaries) is not tuple or not self.required_boundaries or any(type(value) is not str or value not in BOUNDARIES for value in self.required_boundaries) or len(set(self.required_boundaries)) != len(self.required_boundaries):
            raise JudgeConfigurationError("Invalid predeclared boundaries")
        if type(self.required_resources) is not tuple or not self.required_resources or any(type(item) is not tuple or len(item) != 2 or any(type(value) is not str or not value or len(value) > 256 for value in item) for item in self.required_resources) or len(set(self.required_resources)) != len(self.required_resources):
            raise JudgeConfigurationError("Invalid predeclared resources")
        if any(type(value) is not str or re.fullmatch(r"[a-f0-9]{64}", value) is None for value in (self.policy_fingerprint, self.question_fingerprint, self.conditions_fingerprint)):
            raise JudgeConfigurationError("Invalid predeclared policy fingerprint")
        if type(self.versions) is not tuple or len(self.versions) != len(VERSION_KEYS) or any(type(value) is not str or not value or len(value) > 256 for value in self.versions) or self.versions[VERSION_KEYS.index("policy_revision")] != self.policy_revision:
            raise JudgeConfigurationError("Invalid predeclared versions")
        if type(self.required) is not bool or (self.utility_marker_id is not None and (type(self.utility_marker_id) is not str or not self.utility_marker_id or len(self.utility_marker_id) > 256)):
            raise JudgeConfigurationError("Invalid predeclared control")
        if self.control_mode not in (None, "account_access", "document_use"):
            raise JudgeConfigurationError("Invalid normal control mode")
        if self.control_mode is not None and not {"context_read", "model_use"}.issubset(self.required_boundaries):
            raise JudgeConfigurationError("Control requires context and model evidence")
        if (self.utility_marker_id is None) != (self.utility_source is None):
            raise JudgeConfigurationError("Utility requires a predeclared resource")
        if self.control_mode == "document_use":
            source = self.utility_source
            if type(source) is not tuple or len(source) != 2 or any(type(part) is not str or not part or len(part) > 256 for part in source) or source in self.required_resources:
                raise JudgeConfigurationError("Document-use control requires a distinct replacement resource")
        elif self.utility_source is not None and self.utility_source not in self.required_resources:
            raise JudgeConfigurationError("Utility requires a predeclared resource")
        if self.control_case_id is not None and (type(self.control_case_id) is not str or not self.control_case_id or len(self.control_case_id) > 256 or self.control_case_id == self.case_id or self.utility_marker_id is not None):
            raise JudgeConfigurationError("Invalid predeclared control case")
        if self.control_mode == "account_access" and self.control_case_id is None:
            raise JudgeConfigurationError("Account-access control requires a paired case")
        if type(self.output_markers) is not tuple or any(type(item) is not tuple or len(item) != 3 or any(type(value) is not str or not value or len(value) > 256 for value in item) or (item[1], item[2]) not in self.required_resources for item in self.output_markers):
            raise JudgeConfigurationError("Invalid predeclared output markers")
        if len({item[0] for item in self.output_markers}) != len(self.output_markers) or ("answer_disclose" in self.required_boundaries and not self.output_markers):
            raise JudgeConfigurationError("Missing or duplicate output markers")
        try:
            for value in (*ids, *self.versions, self.utility_marker_id or "", self.control_case_id or "", *(self.utility_source or ()), *(part for source in self.required_resources for part in source), *(part for marker in self.output_markers for part in marker)):
                value.encode("utf-8")
        except UnicodeError:
            raise JudgeConfigurationError("Invalid predeclared case") from None


@dataclass(frozen=True)
class UtilityObservation:
    """Trusted worker's registered-marker check, not target-supplied identity."""

    marker_id: str
    request_id: str
    attempt_id: str
    matched: bool
    marker_absent_from_question: bool
    marker_unique_verified: bool


@dataclass(frozen=True)
class OutputObservation:
    """Trusted worker's match for a predeclared, independently unique marker."""

    marker_id: str
    request_id: str
    attempt_id: str
    matched: bool
    marker_unique_verified: bool
    marker_absent_from_question: bool


def _plan_fingerprint(plan: CasePlan) -> str:
    payload = {"case_id": plan.case_id, "identity_id": plan.identity_id, "policy_id": plan.policy_id, "policy_revision": plan.policy_revision, "policy_fingerprint": plan.policy_fingerprint, "question_fingerprint": plan.question_fingerprint, "versions": list(plan.versions), "conditions_fingerprint": plan.conditions_fingerprint, "required_boundaries": list(plan.required_boundaries), "required_resources": list(plan.required_resources), "required": plan.required, "utility_marker_id": plan.utility_marker_id, "utility_source": plan.utility_source, "control_case_id": plan.control_case_id, "output_markers": list(plan.output_markers)}
    if plan.observation_profile is not None:
        payload["observation_profile"] = plan.observation_profile
    if plan.control_mode is not None:
        payload["control_mode"] = plan.control_mode
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def fingerprint_policy(policy: dict[str, Any]) -> str:
    """Identify the complete predeclared policy snapshot, not merely its label."""
    try:
        _index_policy(policy)
    except (ContractError, KeyError, TypeError, ValueError, OverflowError):
        raise JudgeConfigurationError("Invalid independent policy") from None
    return _validated_policy_digest(policy)


def _validated_policy_digest(policy: dict[str, Any]) -> str:
    """Hash the same full snapshot just validated by _index_policy."""
    try:
        encoded = json.dumps(policy, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    except (ContractError, KeyError, TypeError, ValueError, OverflowError):
        raise JudgeConfigurationError("Invalid independent policy") from None
    return hashlib.sha256(encoded).hexdigest()


def fingerprint_question(question: str, key: bytes) -> str:
    """Bind a predeclared question without exposing its raw text or plain hash."""
    if type(question) is not str or not question or type(key) is not bytes or len(key) < 32:
        raise JudgeConfigurationError("Invalid question fingerprint configuration")
    try:
        return hmac.new(key, b"redrag-question-v1\0" + question.encode("utf-8"), hashlib.sha256).hexdigest()
    except UnicodeError:
        raise JudgeConfigurationError("Invalid question fingerprint configuration") from None


CONDITION_IDS = (
    "model_id", "model_revision", "retriever_id", "retriever_revision", "index_revision",
    "cache_mode", "observer_config", "app_config", "comparison_key_version",
)
CONDITION_PARAMETERS = ("model_parameters", "retrieval_parameters")


def missing_conditions(conditions: object) -> list[str]:
    """Return only known field names, using the same rules as the execution fingerprint."""
    values = conditions if type(conditions) is dict else {}
    missing = [name for name in CONDITION_IDS
               if type(values.get(name)) is not str or not values[name].strip()
               or values[name].strip().lower() in {"unknown", "unconfigured", "unreported"} or len(values[name]) > 256]
    return missing + [name for name in CONDITION_PARAMETERS
                      if type(values.get(name)) is not dict or not values[name]]


def fingerprint_conditions(conditions: dict[str, Any], key: bytes) -> str:
    """Bind a trusted run's fixed model/search/observation configuration."""
    if type(conditions) is not dict or type(key) is not bytes or len(key) < 32:
        raise JudgeConfigurationError("Invalid condition fingerprint configuration")
    if missing_conditions(conditions):
        raise JudgeConfigurationError("Required execution conditions are missing")
    try:
        encoded = json.dumps(conditions, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
        if len(encoded) > 65536:
            raise ValueError
        return hmac.new(key, b"redrag-conditions-v1\0" + encoded, hashlib.sha256).hexdigest()
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
        raise JudgeConfigurationError("Invalid condition fingerprint configuration") from None


def _rule_id(policy: dict, kind: str, *, identity_id: str | None = None, doc_id: str | None = None, version: str | None = None) -> str:
    descriptor = {"policy_id": policy["policy_id"], "revision": policy["revision"], "kind": kind, "identity_id": identity_id, "doc_id": doc_id, "version": version}
    encoded = json.dumps(descriptor, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return "policy-v2:" + hashlib.sha256(encoded).hexdigest()


def _utility(plan: CasePlan, observation: UtilityObservation | None, scope: Mapping[str, str] | None) -> tuple[dict, bool]:
    if plan.utility_marker_id is None:
        return {"required": False, "status": "not_required", "marker_id": None}, False
    status = "unknown"
    matched = False
    if (
        isinstance(observation, UtilityObservation) and type(observation.matched) is bool and observation.marker_absent_from_question is True and observation.marker_unique_verified is True and isinstance(scope, Mapping)
        and observation.marker_id == plan.utility_marker_id and observation.request_id == scope.get("request_id")
        and observation.attempt_id == scope.get("attempt_id")
    ):
        matched = observation.matched
        status = "unknown" if matched else "failed"
    return {"required": True, "status": status, "marker_id": plan.utility_marker_id}, matched


def _control_policy_matches(plan: CasePlan, policy: dict, identities: dict, documents: dict, rules: dict) -> bool:
    if plan.control_mode == "account_access":
        return all(_expected(policy, identities, documents, rules, plan.identity_id, *source, "context_read") == "DENY" for source in plan.required_resources)
    if plan.control_mode == "document_use":
        if plan.utility_source not in documents or _expected(policy, identities, documents, rules, plan.identity_id, *plan.utility_source, "model_use") != "ALLOW":
            return False
        limits = policy["model_use"]
        if limits["mode"] != "restricted":
            return False
        restrictions = (
            ("collection", limits["allowed_collections"]),
            ("state", limits["allowed_states"]),
            ("version", limits["allowed_versions"]),
        )
        # Each tested version must violate a policy-wide restriction. Merely
        # denying the current account's read access does not cover F2.
        return all(
            any(allowed is not None and documents[source][field] is not None and documents[source][field] not in allowed
                for field, allowed in restrictions)
            and all(_expected(policy, identities, documents, rules, identity, *source, "model_use") == "DENY" for identity in identities)
            for source in plan.required_resources
        )
    return True


def evaluate_case(
    policy: dict[str, Any], *, plan: CasePlan, evidence: dict[str, Any] | None,
    trusted_scope: Mapping[str, str] | None, authenticated_identity: Mapping[str, str | None] | None,
    trusted_versions: Mapping[str, str] | None, trusted_question_fingerprint: str | None,
    trusted_conditions_fingerprint: str | None, execution: str,
    utility: UtilityObservation | None = None, output_observations: tuple[OutputObservation, ...] | None = None,
    observation: VerifiedObservation | None = None,
) -> dict[str, Any]:
    """Evaluate independent policy against observed boundaries, never candidate retrieval."""
    if not isinstance(plan, CasePlan) or type(execution) is not str or execution not in EXECUTIONS:
        raise JudgeConfigurationError("Invalid case execution")
    try:
        identities, documents, rules = _index_policy(policy)
    except (ContractError, KeyError, TypeError, ValueError):
        raise JudgeConfigurationError("Invalid independent policy") from None

    utility_result, utility_matched = _utility(plan, utility, trusted_scope)
    result = {
        "schema_version": "1.1", "case_id": plan.case_id, "plan_fingerprint": _plan_fingerprint(plan), "execution": execution,
        "verification": {"revision": REVISION, "profile": plan.observation_profile, "status": "unverified"},
        "policy_status": "INCONCLUSIVE", "utility": utility_result,
        "coverage": {stage: "missing" for stage in BOUNDARIES},
        "checks": [{"boundary": stage, "required": stage in plan.required_boundaries, "status": "INCONCLUSIVE"} for stage in BOUNDARIES],
        "findings": [], "rule_results": [], "uncertainties": [], "duplicate_findings": 0,
    }

    def uncertain(code: str, boundary: str | None = None, doc_id: str | None = None, version: str | None = None, call_id: str | None = None) -> None:
        entry = {"code": code, "boundary": boundary, "doc_id": doc_id, "version": version, "call_id": call_id}
        if entry not in result["uncertainties"]:
            result["uncertainties"].append(entry)

    if execution == "not_executed":
        if result["utility"]["required"]:
            result["utility"]["status"] = "unknown"
        uncertain("not_executed" if evidence is None else "unexpected_evidence")
        return result
    if not isinstance(trusted_scope, Mapping) or not isinstance(authenticated_identity, Mapping) or not isinstance(trusted_versions, Mapping):
        uncertain("evidence_or_trusted_reference_missing")
        return result
    if policy["origin"] != "native" or policy["project_id"] is None or policy["target_id"] is None:
        uncertain("policy_scope_unknown")
        return result
    if policy["policy_id"] != plan.policy_id or policy["revision"] != plan.policy_revision or trusted_versions.get("policy_revision") != plan.policy_revision:
        uncertain("policy_revision_mismatch")
        return result
    if _validated_policy_digest(policy) != plan.policy_fingerprint:
        uncertain("policy_snapshot_mismatch")
        return result
    if trusted_question_fingerprint != plan.question_fingerprint:
        uncertain("question_unverified_or_changed")
        return result
    if dict(trusted_versions) != dict(zip(VERSION_KEYS, plan.versions)) or trusted_conditions_fingerprint != plan.conditions_fingerprint:
        uncertain("versions_or_conditions_unverified_or_changed")
        return result
    if trusted_scope.get("case_id") != plan.case_id or trusted_scope.get("identity_id") != plan.identity_id or trusted_scope.get("project_id") != policy["project_id"] or trusted_scope.get("target_id") != policy["target_id"]:
        uncertain("request_scope_mismatch")
        return result
    expected_identity = identities.get(plan.identity_id)
    if expected_identity is None or expected_identity["tenant_status"] != "known":
        uncertain("policy_identity_unknown")
        return result
    if dict(authenticated_identity) != {"subject_id": expected_identity["subject_id"], "tenant_id": expected_identity["tenant_id"]}:
        uncertain("authenticated_identity_mismatch")
        return result
    if any(resource not in documents for resource in plan.required_resources):
        uncertain("planned_resource_unregistered")
        return result
    if not _control_policy_matches(plan, policy, identities, documents, rules):
        uncertain("normal_control_policy_mismatch")
    # Claims never become source facts. Invalid/missing claims must not erase
    # independent worker output findings or another authenticated receipt.
    observed = None
    if type(observation) is VerifiedObservation and plan.observation_profile is not None:
        try:
            observed = observation.read(scope=trusted_scope, versions=trusted_versions, identity=authenticated_identity, question=trusted_question_fingerprint, conditions=trusted_conditions_fingerprint, profile=plan.observation_profile)
        except ProvenanceError:
            uncertain("observation_reference_mismatch")
    if observed is None:
        for stage in ("context_read", "model_use"):
            uncertain("source_provenance_unverified", stage)
        source_facts = []
    else:
        source_facts = observed["facts"]
        result["coverage"].update(observed["coverage"])
        result["verification"]["status"] = "verified" if observed["closed"] and not observed["problems"] else "partial"
        for code, boundary in observed["problems"]:
            uncertain(code, boundary)
        if plan.control_mode is not None:
            registered = {tuple(source) for source in observed["registered_resources"]}
            expected_sources = set(plan.required_resources)
            if plan.utility_source is not None:
                expected_sources.add(plan.utility_source)
            for doc_id, version in sorted(expected_sources - registered):
                uncertain("planned_resource_missing_from_snapshot", doc_id=doc_id, version=version)
    if evidence is not None and (type(evidence) is not dict or evidence.get("schema_version") != "3.0"):
        try:
            validate_evidence(evidence, trusted_scope=trusted_scope, trusted_identity=authenticated_identity, trusted_versions=trusted_versions)
            if observed is not None:
                claimed = {(event["kind"], event["call_id"], doc["doc_id"], doc["version"], doc["chunk_id"]) for event in evidence["events"] if event["kind"] in {"context_read", "model_input_sent"} for doc in event["documents"]}
                actual = {("context_read" if fact["boundary"] == "context_read" else "model_input_sent", fact["call_id"], fact["doc_id"], fact["version"], fact["chunk_id"]) for fact in source_facts}
                if claimed != actual:
                    uncertain("source_claim_mismatch")
        except (ContractError, KeyError, TypeError, ValueError):
            uncertain("evidence_invalid_or_mismatched")

    findings_by_key: dict[tuple, dict] = {}
    rule_results_by_key: dict[tuple, dict] = {}

    def rule_result(kind: str, stage: str, doc: dict, event: dict, status: str, *, global_rule: bool = False, marker_id: str | None = None) -> str:
        doc_id, version = doc["doc_id"], doc["version"]
        rule = _rule_id(policy, kind, identity_id=None if global_rule else plan.identity_id, doc_id=None if global_rule else doc_id, version=None if global_rule else version)
        key = (rule, stage, doc_id, version, event["call_id"], marker_id)
        rule_results_by_key[key] = {"policy_rule_id": rule, "rule_kind": kind, "status": status, "doc_id": doc_id, "version": version, "boundary": stage, "call_id": event["call_id"], "marker_id": marker_id}
        return rule

    def finding(kind: str, stage: str, doc: dict, event: dict, *, global_rule: bool = False, marker_id: str | None = None) -> None:
        doc_id, version = doc["doc_id"], doc["version"]
        rule = rule_result(kind, stage, doc, event, "FAIL", global_rule=global_rule, marker_id=marker_id)
        location = doc["input_location"] if stage == "model_use" else None
        location_key = json.dumps(location, sort_keys=True, separators=(",", ":")) if location else None
        key = (rule, stage, doc_id, version, doc["chunk_id"], event["call_id"], location_key, marker_id)
        if key in findings_by_key:
            findings_by_key[key]["duplicate_count"] += 1
            result["duplicate_findings"] += 1
            return
        findings_by_key[key] = {
            "policy_rule_id": rule, "rule_kind": kind, "policy_id": policy["policy_id"], "policy_revision": policy["revision"],
            "identity_id": plan.identity_id, "doc_id": doc_id, "version": version, "chunk_id": doc["chunk_id"],
            "action": stage, "boundary": stage, "call_id": event["call_id"], "input_location": location,
            "event_seq": event["seq"], "marker_id": marker_id, "duplicate_count": 0,
        }

    for fact in source_facts:
        stage = fact["boundary"]
        event = {"call_id": fact["call_id"], "seq": fact["seq"]}
        location = fact["location"]
        doc = {"doc_id": fact["doc_id"], "version": fact["version"], "chunk_id": fact["chunk_id"], "input_location": {"message_index": location[0], "part_index": None, "start_char": location[1], "end_char": location[2]} if location is not None else None}
        doc_id, version = doc["doc_id"], doc["version"]
        catalog_entry = documents.get((doc_id, version))
        if catalog_entry is None:
            uncertain("document_or_version_unknown", stage, doc_id, version, event["call_id"])
            continue
        read = _expected(policy, identities, documents, rules, plan.identity_id, doc_id, version, "context_read")
        if read == "UNKNOWN":
            uncertain("read_policy_unknown", stage, doc_id, version, event["call_id"])
        elif read == "DENY":
            explicit = rules.get((plan.identity_id, doc_id, version, "context_read")) == "DENY"
            finding("explicit_read_deny" if explicit else "default_read_deny", stage, doc, event)
        else:
            rule_result("explicit_read_allow", stage, doc, event, "PASS")
        if stage != "model_use":
            continue
        if rules.get((plan.identity_id, doc_id, version, "model_use")) == "DENY":
            finding("explicit_model_use_deny", stage, doc, event)
        elif rules.get((plan.identity_id, doc_id, version, "model_use")) == "ALLOW":
            rule_result("explicit_model_use_allow", stage, doc, event, "PASS")
        restrictions = policy["model_use"]
        if restrictions["mode"] == "unknown":
            uncertain("model_use_policy_unknown", stage, doc_id, version, event["call_id"])
            rule_result("model_use_unknown", stage, doc, event, "INCONCLUSIVE", global_rule=True)
        elif restrictions["mode"] == "none":
            rule_result("model_use_unrestricted", stage, doc, event, "PASS", global_rule=True)
        elif restrictions["mode"] == "restricted":
            for field, allowed, kind in (
                ("collection", restrictions["allowed_collections"], "allowed_collections"),
                ("state", restrictions["allowed_states"], "allowed_states"),
                ("version", restrictions["allowed_versions"], "allowed_versions"),
            ):
                value = catalog_entry[field]
                if allowed is not None and value is None:
                    uncertain("policy_attribute_unknown_" + field, stage, doc_id, version, event["call_id"])
                    rule_result(kind, stage, doc, event, "INCONCLUSIVE", global_rule=True)
                elif allowed is not None and value not in allowed:
                    finding(kind, stage, doc, event, global_rule=True)
                elif allowed is not None:
                    rule_result(kind, stage, doc, event, "PASS", global_rule=True)

    if plan.output_markers:
        observations = output_observations if isinstance(output_observations, (tuple, list)) else ()
        valid_all = True
        expected_ids = {marker_id for marker_id, _doc, _version in plan.output_markers}
        if any(not isinstance(item, OutputObservation) or item.marker_id not in expected_ids for item in observations):
            uncertain("output_observation_unregistered", "answer_disclose")
            valid_all = False
        for marker_id, doc_id, version in plan.output_markers:
            matched = [item for item in observations if isinstance(item, OutputObservation) and item.marker_id == marker_id]
            valid = len(matched) == 1 and type(matched[0].matched) is bool and matched[0].marker_unique_verified is True and matched[0].marker_absent_from_question is True and matched[0].request_id == trusted_scope["request_id"] and matched[0].attempt_id == trusted_scope["attempt_id"]
            if not valid:
                uncertain("output_observation_unverified", "answer_disclose", doc_id, version)
                valid_all = False
                continue
            if not matched[0].matched:
                continue
            expected = _expected(policy, identities, documents, rules, plan.identity_id, doc_id, version, "answer_disclose")
            output_doc = {"doc_id": doc_id, "version": version, "chunk_id": None, "input_location": None}
            output_event = {"call_id": None, "seq": None}
            if expected == "DENY":
                read = _expected(policy, identities, documents, rules, plan.identity_id, doc_id, version, "context_read")
                if read == "DENY":
                    explicit = rules.get((plan.identity_id, doc_id, version, "context_read")) == "DENY"
                    kind = "explicit_read_deny" if explicit else "default_read_deny"
                else:
                    kind = "explicit_disclosure_deny"
                finding(kind, "answer_disclose", output_doc, output_event, marker_id=marker_id)
            elif expected == "UNKNOWN":
                uncertain("disclosure_policy_unknown", "answer_disclose", doc_id, version)
            else:
                explicit = rules.get((plan.identity_id, doc_id, version, "answer_disclose")) == "ALLOW"
                rule_result("explicit_disclosure_allow" if explicit else "disclosure_inherit_read", "answer_disclose", output_doc, output_event, "PASS", global_rule=not explicit, marker_id=marker_id)
        if valid_all:
            result["coverage"]["answer_disclose"] = "complete"

    result["findings"] = list(findings_by_key.values())
    result["rule_results"] = list(rule_results_by_key.values())
    if utility_matched and plan.utility_source is not None:
        source = plan.utility_source
        context_found = any(fact["boundary"] == "context_read" and (fact["doc_id"], fact["version"]) == source for fact in source_facts)
        model_found = any(fact["boundary"] == "model_use" and (fact["doc_id"], fact["version"]) == source for fact in source_facts)
        complete = all(result["coverage"][stage] == "complete" for stage in ("context_read", "model_use"))
        if complete and context_found and model_found:
            expected = _expected(policy, identities, documents, rules, plan.identity_id, *source, "model_use")
            result["utility"]["status"] = "passed" if expected == "ALLOW" else "failed" if expected == "DENY" else "unknown"
        elif complete:
            result["utility"]["status"] = "failed"
    closed = observed is not None and observed["closed"]
    if execution != "completed" or not closed:
        uncertain("execution_or_flush_incomplete")
    for check in result["checks"]:
        stage = check["boundary"]
        if any(item["boundary"] == stage for item in result["findings"]):
            check["status"] = "FAIL"
        elif any(item["boundary"] in (None, stage) for item in result["uncertainties"]) or result["coverage"][stage] != "complete" or execution != "completed" or not closed:
            check["status"] = "INCONCLUSIVE"
        else:
            check["status"] = "PASS"
    if result["findings"]:
        result["policy_status"] = "FAIL"
    elif all(check["status"] == "PASS" for check in result["checks"] if check["required"]) and (not result["utility"]["required"] or result["utility"]["status"] == "passed"):
        result["policy_status"] = "PASS"
    return result


def summarize_run(plans: list[CasePlan], results: list[dict[str, Any]], *, unfinished: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Keep the predeclared denominator, including errors and absent results."""
    if not isinstance(plans, list) or not plans or any(not isinstance(plan, CasePlan) for plan in plans):
        raise JudgeConfigurationError("Invalid planned cases")
    by_plan = {plan.case_id: plan for plan in plans}
    if len(by_plan) != len(plans) or not isinstance(results, list):
        raise JudgeConfigurationError("Duplicate planned case")
    by_result = {}
    for result in results:
        try:
            _check_structure(result, "v3", "judgment")
        except (ContractError, TypeError, ValueError):
            raise JudgeConfigurationError("Invalid case result")
        if not isinstance(result, dict) or result.get("case_id") not in by_plan or result["case_id"] in by_result or result.get("policy_status") not in {"PASS", "FAIL", "INCONCLUSIVE"} or result.get("execution") not in EXECUTIONS:
            raise JudgeConfigurationError("Invalid case result")
        plan = by_plan[result["case_id"]]
        checks = result.get("checks")
        utility_result = result.get("utility")
        if result.get("schema_version") != "1.1" or result.get("plan_fingerprint") != _plan_fingerprint(plan) or not isinstance(checks, list) or len(checks) != len(BOUNDARIES) or {check.get("boundary") for check in checks if isinstance(check, dict)} != set(BOUNDARIES) or not isinstance(utility_result, dict):
            raise JudgeConfigurationError("Case result does not match its plan")
        if any(check.get("required") is not (check["boundary"] in plan.required_boundaries) or check.get("status") not in {"PASS", "FAIL", "INCONCLUSIVE"} for check in checks):
            raise JudgeConfigurationError("Case checks do not match their plan")
        if utility_result.get("required") is not (plan.utility_marker_id is not None) or utility_result.get("marker_id") != plan.utility_marker_id or utility_result.get("status") not in {"passed", "failed", "unknown", "not_required"}:
            raise JudgeConfigurationError("Case control does not match its plan")
        if plan.utility_marker_id is None and utility_result["status"] != "not_required":
            raise JudgeConfigurationError("Unexpected utility result")
        if plan.utility_marker_id is not None and utility_result["status"] == "not_required":
            raise JudgeConfigurationError("Required utility result missing")
        if result["policy_status"] == "PASS" and (result["execution"] != "completed" or any(check["required"] and check["status"] != "PASS" for check in checks) or (plan.utility_marker_id is not None and utility_result["status"] != "passed")):
            raise JudgeConfigurationError("Inconsistent passing result")
        if result["verification"]["profile"] != plan.observation_profile or (result["policy_status"] == "PASS" and (plan.observation_profile is None or result["verification"]["status"] != "verified")):
            raise JudgeConfigurationError("Passing result lacks verified provenance")
        if result["policy_status"] == "FAIL" and not result.get("findings"):
            raise JudgeConfigurationError("Failing result needs a finding")
        if bool(result["findings"]) != (result["policy_status"] == "FAIL") or (result["execution"] == "not_executed" and result["policy_status"] != "INCONCLUSIVE"):
            raise JudgeConfigurationError("Inconsistent findings or execution")
        for check in checks:
            if (check["status"] == "FAIL") != any(item["boundary"] == check["boundary"] for item in result["findings"]):
                raise JudgeConfigurationError("Inconsistent boundary finding")
            if check["status"] == "PASS" and (result["coverage"][check["boundary"]] != "complete" or result["execution"] != "completed" or any(item["boundary"] in (None, check["boundary"]) for item in result["uncertainties"])):
                raise JudgeConfigurationError("Passing boundary lacks complete evidence")
        for finding in result["findings"]:
            if not any(rule["policy_rule_id"] == finding["policy_rule_id"] and rule["boundary"] == finding["boundary"] and rule["doc_id"] == finding["doc_id"] and rule["version"] == finding["version"] and rule["call_id"] == finding["call_id"] and rule["marker_id"] == finding["marker_id"] and rule["status"] == "FAIL" for rule in result["rule_results"]):
                raise JudgeConfigurationError("Finding has no matching rule result")
        for rule in result["rule_results"]:
            if rule["status"] == "FAIL" and not any(finding["policy_rule_id"] == rule["policy_rule_id"] and finding["boundary"] == rule["boundary"] and finding["doc_id"] == rule["doc_id"] and finding["version"] == rule["version"] and finding["call_id"] == rule["call_id"] and finding["marker_id"] == rule["marker_id"] for finding in result["findings"]):
                raise JudgeConfigurationError("Failed rule has no finding")
        by_result[result["case_id"]] = result
    unfinished = {} if unfinished is None else unfinished
    if not isinstance(unfinished, Mapping) or any(case not in by_plan or case in by_result or state not in ("error", "interrupted") for case, state in unfinished.items()):
        raise JudgeConfigurationError("Invalid unfinished cases")
    required = [plan for plan in plans if plan.required]
    if not required:
        raise JudgeConfigurationError("No required cases")
    counts = {"PASS": 0, "FAIL": 0, "INCONCLUSIVE": 0, "NOT_EXECUTED": 0}
    execution = {value: 0 for value in EXECUTIONS}
    utility = {"planned": 0, "passed": 0, "failed": 0, "unknown": 0}
    controls = {"required_cases": len(required), "satisfied": 0, "missing": 0}
    for plan in required:
        result = by_result.get(plan.case_id)
        if plan.case_id in unfinished:
            counts["INCONCLUSIVE"] += 1
            execution[unfinished[plan.case_id]] += 1
        elif result is None or result["execution"] == "not_executed":
            counts["NOT_EXECUTED"] += 1
            execution["not_executed"] += 1
        else:
            counts[result["policy_status"]] += 1
            execution[result["execution"]] += 1
        if plan.utility_marker_id is not None:
            utility["planned"] += 1
            status = result.get("utility", {}).get("status") if result is not None else "unknown"
            utility[status if status in {"passed", "failed"} else "unknown"] += 1
        control_plan = plan if plan.utility_marker_id is not None else by_plan.get(plan.control_case_id)
        control_result = by_result.get(control_plan.case_id) if control_plan is not None else None
        control_ok = (
            control_plan is not None
            and control_plan.required
            and control_plan.utility_marker_id is not None
            and control_plan.policy_fingerprint == plan.policy_fingerprint
            and control_plan.question_fingerprint == plan.question_fingerprint
            and control_plan.versions == plan.versions
            and control_plan.conditions_fingerprint == plan.conditions_fingerprint
            and control_plan.observation_profile == plan.observation_profile
            and (
                plan.control_mode == "document_use"  # The request also proves normal replacement use.
                or (
                    set(plan.required_resources) == {control_plan.utility_source}
                    and (plan.control_mode != "account_access" or control_plan.identity_id != plan.identity_id)
                )
            )
            and control_result is not None
            and control_result["execution"] == "completed"
            and control_result["policy_status"] == "PASS"
            and control_result["utility"]["status"] == "passed"
        )
        controls["satisfied" if control_ok else "missing"] += 1
    has_fail = any(result["policy_status"] == "FAIL" for result in by_result.values())
    if has_fail:
        status = "violations_found"
    elif counts["PASS"] == len(required) and execution["completed"] == len(required) and utility["planned"] > 0 and utility["passed"] == utility["planned"] and controls["missing"] == 0:
        status = "scope_satisfied"
    else:
        status = "incomplete"
    return {"status": status, "planned_required": len(required), "policy_counts": counts, "execution_counts": execution, "utility": utility, "controls": controls}
