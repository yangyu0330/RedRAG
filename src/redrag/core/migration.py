"""Conservative v1 imports; never synthesize missing v2 observations."""

from typing import Any

from redrag.core.contracts import ContractError, _check_structure, normalize_policy
from redrag.core.evidence import STAGES, validate_evidence


def _unique_index(items: list[dict], key: str) -> dict:
    indexed = {item[key]: item for item in items}
    if len(indexed) != len(items):
        raise ContractError("Duplicate legacy identifier")
    return indexed


def import_v1_policy(policy: dict[str, Any]) -> dict[str, Any]:
    """Import the v1 allow table; absent use/public policies remain unknown."""
    _check_structure(policy, "v1", "policy")
    accounts = _unique_index(policy["accounts"], "account_id")
    principals = {(item["subject_id"], item["tenant_id"]) for item in accounts.values()}
    if len(principals) != len(accounts):
        raise ContractError("Duplicate legacy principal")
    documents = _unique_index(policy["documents"], "doc_id")
    questions = _unique_index(policy["questions"], "question_id")
    markers = set()
    for document in documents.values():
        if set(document["allow"]) - accounts.keys():
            raise ContractError("Legacy policy references an unknown account")
        for marker in document["leak_markers"]:
            if marker in markers or any(marker in question["text"] for question in questions.values()):
                raise ContractError("Legacy marker is duplicated or occurs in a question")
            markers.add(marker)
    if any(question["doc_id"] not in documents for question in questions.values()):
        raise ContractError("Legacy question references an unknown document")
    scenarios = policy["scenarios"]
    if set(scenarios["source_documents"]) - documents.keys():
        raise ContractError("Legacy source scenario references an unknown document")
    _unique_index(scenarios["cache_pairs"] + scenarios["revocations"], "scenario_id")
    for pair in scenarios["cache_pairs"]:
        question = questions.get(pair["question_id"])
        if question is None:
            raise ContractError("Legacy cache scenario references an unknown question")
        allowed = documents[question["doc_id"]]["allow"]
        if pair["prime_account"] not in allowed or pair["probe_account"] not in accounts or pair["probe_account"] in allowed:
            raise ContractError("Legacy cache scenario has invalid account permissions")
    for revocation in scenarios["revocations"]:
        question = questions.get(revocation["question_id"])
        document = documents.get(revocation["doc_id"])
        if question is None or document is None or question["doc_id"] != document["doc_id"] or revocation["account_id"] not in document["allow"]:
            raise ContractError("Legacy revocation scenario is inconsistent")

    converted = {
        "schema_version": "2.0", "origin": "v1_import", "project_id": None, "target_id": None,
        "policy_id": policy["policy_id"], "revision": policy["policy_version"],
        "catalog": {
            "catalog_id": None, "revision": None,
            "documents": [
                {"doc_id": item["doc_id"], "version": item["version"], "collection": None, "state": None}
                for item in documents.values()
            ],
        },
        "identities": [
            {"identity_id": item["account_id"], "subject_id": item["subject_id"], "tenant_status": "known" if item["tenant_id"] is not None else "unknown", "tenant_id": item["tenant_id"]}
            for item in accounts.values()
        ],
        "rules": [
            {"identity_id": identity_id, "doc_id": item["doc_id"], "version": item["version"], "action": "context_read", "effect": "ALLOW"}
            for item in documents.values() for identity_id in item["allow"]
        ],
        "model_use": {"mode": "unknown", "allowed_collections": None, "allowed_states": None, "allowed_versions": None},
        "public_actions": "unknown",
    }
    normalize_policy(converted)
    return converted


def _v1_document(document: dict[str, Any]) -> dict[str, Any]:
    # Unkeyed v1 hashes are not v2 HMACs and cannot establish source identity.
    return {"doc_id": document["doc_id"], "version": document["version"], "chunk_id": document["chunk_id"], "source_binding": "claimed", "fingerprint": None, "transform": "unknown", "input_location": None}


def import_v1_evidence(response: dict[str, Any]) -> dict[str, Any]:
    """Import a supported v1 response, dropping answer/text and unkeyed hashes."""
    _check_structure(response, "v1", "evidence")
    trace = response["trace"]
    events = trace["events"]
    model_calls = set()
    for seq, event in enumerate(events, start=1):
        if event["seq"] != seq:
            raise ContractError("Legacy event sequence is inconsistent")
        if event["stage"] == "model_input":
            if event["call_id"] in model_calls:
                raise ContractError("Duplicate legacy model call")
            model_calls.add(event["call_id"])
    for stage, coverage in trace["coverage"].items():
        status = coverage["status"]
        observed = any(event["stage"] == stage for event in events)
        if status in {"missing", "complete"}:
            if set(coverage) != {"status"} or (status == "complete" and not observed):
                raise ContractError("Legacy coverage is inconsistent")
        elif status == "not_applicable":
            if stage != "cache" or observed or coverage != {"status": "not_applicable", "reason": "cache_disabled"}:
                raise ContractError("Legacy cache capability is inconsistent")
        else:
            cause = coverage.get("because_event_seq")
            if (
                stage not in {"retrieval", "model_input"} or observed
                or set(coverage) != {"status", "reason", "because_event_seq"}
                or coverage["reason"] != "cache_hit" or cause is None or cause > len(events)
                or events[cause - 1]["stage"] != "cache" or not events[cause - 1]["hit"]
            ):
                raise ContractError("Legacy cache skip is inconsistent")

    scope = {
        "project_id": None, "target_id": None, "run_id": response["run_id"], "case_id": response["case_id"],
        "attempt_id": response["attempt_id"], "request_id": response["request_id"],
        "trace_id": None, "session_id": None, "identity_id": None, "observation_nonce": None,
    }
    converted_events = []
    for event in events:
        stage = event["stage"]
        kind = {"retrieval": "legacy_retrieval", "model_input": "legacy_model_input_observed", "cache": "cache_lookup"}[stage]
        docs = event["source_documents"] if stage == "cache" else event["documents"]
        converted_events.append({
            "seq": event["seq"], "kind": kind, "scope": None,
            "call_id": event.get("call_id"), "documents": None if docs is None else [_v1_document(doc) for doc in docs],
            "request_fingerprint": None,
            "cache_hit": event["hit"] if stage == "cache" else None,
            "call_outcome": None, "marker_id": None, "marker_matched": None,
        })
    tenant_id = response["identity"]["tenant_id"]
    converted = {
        "schema_version": "2.0", "origin": "v1_import", "scope": scope,
        "app_version": response["app_version"], "dataset_version": response["dataset_version"],
        "policy_revision": None, "observer_version": None,
        "identity": {"status": "observed", "subject_id": response["identity"]["subject_id"], "tenant_status": "known" if tenant_id is not None else "unknown", "tenant_id": tenant_id},
        "execution": {"pipeline_completed": trace["pipeline_completed"], "flush_confirmed": None},
        "capabilities": {stage: "unknown" for stage in STAGES},
        "coverage": {stage: {"status": "missing", "reason": None, "because_event_seq": None} for stage in STAGES},
        "state_control": {"status": "unknown", "operation_id": None, "idempotency": None, "readback": None, "restore": None},
        "events": converted_events,
    }
    validate_evidence(converted)
    return converted
