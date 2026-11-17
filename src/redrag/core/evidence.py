"""Validate request-scoped evidence relationships without deciding policy results."""

from dataclasses import dataclass
from typing import Any, Mapping

from redrag.core.contracts import ContractError, _check_structure


SCOPE_KEYS = (
    "project_id", "target_id", "run_id", "case_id", "attempt_id",
    "request_id", "trace_id", "session_id", "identity_id", "observation_nonce",
)
STAGES = ("retrieval_candidates", "context_read", "model_use", "cache", "source_fetch", "cite", "answer_disclose")
VERSION_KEYS = ("app_version", "dataset_version", "policy_revision", "observer_version")
UNAVAILABLE = frozenset(("product_not_implemented", "target_absent", "setup_incomplete", "path_not_reached"))
MODEL_KINDS = frozenset(("model_call_start", "model_input_sent", "model_call_end"))
DOCUMENT_KINDS = frozenset(("retrieval_candidates", "context_read", "model_input_sent", "source_fetch", "cite", "answer_disclose", "legacy_retrieval", "legacy_model_input_observed"))
LEGACY_KINDS = frozenset(("legacy_retrieval", "legacy_model_input_observed"))


@dataclass(frozen=True)
class EvidenceReferences:
    """Only reports comparisons against caller-supplied trusted references."""

    scope_compared: bool
    identity_compared: bool
    versions_present: bool
    versions_compared: bool


def _stage(kind: str) -> str | None:
    if kind in MODEL_KINDS:
        return "model_use"
    if kind == "cache_lookup":
        return "cache"
    return kind if kind in STAGES else None


def validate_evidence(
    evidence: dict[str, Any],
    *,
    trusted_scope: Mapping[str, str] | None = None,
    trusted_identity: Mapping[str, str | None] | None = None,
    trusted_versions: Mapping[str, str] | None = None,
) -> EvidenceReferences:
    """Check shape and internal consistency; never authenticate from payload IDs.

    A caller may compare the payload with references supplied by the owning
    service. Even successful comparisons do not authenticate target evidence.
    """
    _check_structure(evidence, "v2", "evidence")
    scope = evidence["scope"]
    origin = evidence["origin"]
    if origin == "native" and any(scope[key] is None for key in SCOPE_KEYS):
        raise ContractError("Native evidence requires all request references")
    if origin == "v1_import":
        if any(scope[key] is not None for key in ("project_id", "target_id", "trace_id", "session_id", "identity_id", "observation_nonce")):
            raise ContractError("Legacy evidence cannot claim unobserved request references")
        if evidence["policy_revision"] is not None or evidence["observer_version"] is not None or evidence["execution"]["flush_confirmed"] is not None:
            raise ContractError("Legacy evidence cannot claim unobserved versions or flush")
        if any(value != "unknown" for value in evidence["capabilities"].values()):
            raise ContractError("Legacy capabilities remain unknown")
        if evidence["state_control"] != {"status": "unknown", "operation_id": None, "idempotency": None, "readback": None, "restore": None}:
            raise ContractError("Legacy state-control capability remains unknown")

    identity = evidence["identity"]
    if origin == "v1_import" and identity["tenant_id"] is None and identity["tenant_status"] != "unknown":
        raise ContractError("Legacy null tenant cannot establish tenant absence")
    if identity["status"] == "missing":
        if identity["subject_id"] is not None or identity["tenant_id"] is not None or identity["tenant_status"] != "unknown":
            raise ContractError("Missing identity cannot claim a principal")
    elif identity["subject_id"] is None:
        raise ContractError("Observed identity requires a subject")
    if identity["tenant_status"] == "unknown" and identity["tenant_id"] is not None:
        raise ContractError("Unknown tenant cannot claim an ID")

    scope_compared = False
    if trusted_scope is not None:
        if set(trusted_scope) != set(SCOPE_KEYS) or any(not isinstance(trusted_scope[k], str) or not trusted_scope[k] for k in SCOPE_KEYS):
            raise ContractError("Trusted scope must provide all request references")
        if any(scope[key] != trusted_scope[key] for key in SCOPE_KEYS):
            raise ContractError("Evidence does not match the trusted request scope")
        scope_compared = True

    identity_compared = False
    if trusted_identity is not None:
        if set(trusted_identity) != {"subject_id", "tenant_id"} or not isinstance(trusted_identity["subject_id"], str) or not trusted_identity["subject_id"]:
            raise ContractError("Trusted identity must provide subject and tenant")
        tenant = trusted_identity["tenant_id"]
        if tenant is not None and (not isinstance(tenant, str) or not tenant):
            raise ContractError("Trusted identity must provide subject and tenant")
        if identity["status"] == "observed":
            if identity["subject_id"] != trusted_identity["subject_id"]:
                raise ContractError("Observed identity does not match the trusted identity")
            if identity["tenant_status"] == "known":
                if identity["tenant_id"] != tenant:
                    raise ContractError("Observed identity does not match the trusted identity")
                identity_compared = True

    versions_present = all(evidence[key] is not None for key in VERSION_KEYS)
    versions_compared = False
    if trusted_versions is not None:
        if set(trusted_versions) != set(VERSION_KEYS) or any(not isinstance(trusted_versions[key], str) or not trusted_versions[key] for key in VERSION_KEYS):
            raise ContractError("Trusted versions must provide all execution revisions")
        if any(evidence[key] is not None and evidence[key] != trusted_versions[key] for key in VERSION_KEYS):
            raise ContractError("Evidence version does not match the trusted execution")
        versions_compared = versions_present

    events = evidence["events"]
    by_stage = {stage: [] for stage in STAGES}
    calls: dict[str, dict[str, int]] = {}
    for expected_seq, event in enumerate(events, start=1):
        if event["seq"] != expected_seq:
            raise ContractError("Event sequence is missing, duplicated or out of order")
        if origin == "native" and (event["scope"] != scope or event["kind"] in LEGACY_KINDS):
            raise ContractError("Event scope does not match the native request")
        if origin == "v1_import" and event["scope"] is not None:
            raise ContractError("Legacy event scope was not observed")
        if origin == "v1_import" and event["kind"] not in LEGACY_KINDS | {"cache_lookup"}:
            raise ContractError("Legacy evidence cannot claim a v2 observation")
        kind = event["kind"]
        stage = _stage(kind)
        if stage:
            by_stage[stage].append(event)

        if kind in DOCUMENT_KINDS and event["documents"] is None:
            raise ContractError("Document observation must distinguish an empty list from missing")
        if kind in {"model_call_start", "model_call_end"} and event["documents"] is not None:
            raise ContractError("A model lifecycle event is not model-input evidence")
        if kind != "model_input_sent" and event["request_fingerprint"] is not None:
            raise ContractError("Only a sent model input can carry a request fingerprint")
        if kind in MODEL_KINDS or kind == "legacy_model_input_observed":
            if event["call_id"] is None:
                raise ContractError("Model events require a call ID")
        elif kind not in {"cite", "answer_disclose"} and event["call_id"] is not None:
            raise ContractError("Unexpected call reference")
        if kind == "cache_lookup":
            if event["cache_hit"] is None:
                raise ContractError("Cache lookup requires hit or miss")
        elif event["cache_hit"] is not None:
            raise ContractError("Unexpected cache result")
        if kind == "model_call_end":
            if event["call_outcome"] is None:
                raise ContractError("Model end requires an outcome")
        elif event["call_outcome"] is not None:
            raise ContractError("Unexpected model outcome")
        if kind == "answer_disclose":
            if event["marker_id"] is None or event["marker_matched"] is None:
                raise ContractError("Output marker observation requires an ID and result")
        elif event["marker_id"] is not None or event["marker_matched"] is not None:
            raise ContractError("Unexpected marker observation")

        for document in event["documents"] or []:
            if document["source_binding"] == "claimed" and (document["doc_id"] is None or document["version"] is None):
                raise ContractError("A claimed source requires document ID and version")
            if origin == "v1_import" and (document["fingerprint"] is not None or document["transform"] != "unknown" or document["input_location"] is not None):
                raise ContractError("Legacy evidence cannot claim v2 fragment binding")
            location = document["input_location"]
            if location is not None and location["start_char"] >= location["end_char"]:
                raise ContractError("Document input location must have a nonempty range")
            lineage = document.get("derived_from_call_ids", [])
            if lineage and (kind != "model_input_sent" or document["transform"] not in {"derived", "unknown"}):
                raise ContractError("Call lineage is only valid for a derived or unknown model input")
            if any(source == event["call_id"] or source not in calls or "model_call_end" not in calls[source] for source in lineage):
                raise ContractError("Call lineage must refer to previously completed calls")
        if kind in MODEL_KINDS:
            phases = calls.setdefault(event["call_id"], {})
            if kind in phases:
                raise ContractError("Duplicate model call phase")
            phases[kind] = event["seq"]

    for phases in calls.values():
        ordered = [phases[key] for key in ("model_call_start", "model_input_sent", "model_call_end") if key in phases]
        if ordered != sorted(ordered):
            raise ContractError("Model call phases are out of order")

    for stage in STAGES:
        coverage = evidence["coverage"][stage]
        status, reason, cause = coverage["status"], coverage["reason"], coverage["because_event_seq"]
        if origin == "v1_import" and status != "missing":
            raise ContractError("Legacy coverage cannot establish v2 completeness")
        observed = by_stage[stage]
        capability = evidence["capabilities"][stage]
        if status in {"missing", "complete"} and (reason is not None or cause is not None):
            raise ContractError("Unexpected coverage reason")
        if status == "complete":
            if capability != "supported" or not observed or evidence["execution"] != {"pipeline_completed": True, "flush_confirmed": True}:
                raise ContractError("Complete coverage needs observed events, supported capability and flush")
            if stage == "model_use" and any(set(phases) != MODEL_KINDS for phases in calls.values()):
                raise ContractError("Complete model coverage requires start, sent input and end for every call")
            if stage == "model_use" and any(event["request_fingerprint"] is None for event in observed if event["kind"] == "model_input_sent"):
                raise ContractError("Complete model coverage requires a final-input fingerprint")
            if stage == "model_use" and any(
                doc["source_binding"] != "claimed" or doc["fingerprint"] is None
                or doc["input_location"] is None or doc["transform"] == "unknown"
                for event in observed if event["kind"] == "model_input_sent" for doc in event["documents"]
            ):
                raise ContractError("Complete model coverage requires source binding for each input fragment")
        if status == "unavailable":
            if reason not in UNAVAILABLE or capability != reason or cause is not None or observed:
                raise ContractError("Unavailable stage and capability disagree")
        if status == "not_executed":
            if (
                stage not in {"retrieval_candidates", "context_read", "model_use"}
                or reason != "cache_hit" or cause is None or observed or capability != "supported"
                or evidence["capabilities"]["cache"] != "supported"
                or evidence["coverage"]["cache"]["status"] != "complete"
            ):
                raise ContractError("Invalid cache skip")
            if cause > len(events) or events[cause - 1]["kind"] != "cache_lookup" or events[cause - 1]["cache_hit"] is not True:
                raise ContractError("Cache skip requires the referenced cache hit")

    control = evidence["state_control"]
    if control["status"] == "supported" and any(control[key] is not True for key in ("operation_id", "idempotency", "readback", "restore")):
        raise ContractError("Supported state control requires operation ID, idempotency, readback and restore")
    return EvidenceReferences(scope_compared=scope_compared, identity_compared=identity_compared, versions_present=versions_present, versions_compared=versions_compared)
