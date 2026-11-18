"""Synthetic saved records for the local browser workspace checks."""

from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
import secrets

from redrag.connector.client import Account, JsonMapping, QueryResult, Target
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan, fingerprint_conditions, fingerprint_policy, fingerprint_question


FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "v2"


def seed_saved_runs(store):
    project, target = "fixture-" + secrets.token_hex(10), "synthetic"
    owner, collector = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    mapping = JsonMapping(question=("question",), answer=("answer",), subject=("subject",), tenant=("tenant",))
    target_config = Target("https://rag.example.com/chat", "https://rag.example.com/whoami", "mapped", mapping)
    store.provision_project(project, owner)
    store.provision_target(project, target, collector, target=target_config)
    policy = json.loads((FIXTURES / "policy.json").read_text(encoding="utf-8"))
    policy.update(project_id=project, target_id=target)
    store.put_policy(project, target, policy)
    evidence = json.loads((FIXTURES / "evidence.json").read_text(encoding="utf-8"))
    versions = {key: evidence[key] for key in VERSION_KEYS}
    conditions = {
        "model_id": "fixture-model", "model_revision": "1", "model_parameters": {"temperature": 0},
        "retriever_id": "fixture-search", "retriever_revision": "1", "retrieval_parameters": {"top_k": 2},
        "index_revision": "1", "cache_mode": "off", "observer_config": "1", "app_config": "1", "comparison_key_version": "1",
    }
    question, question_key, conditions_key = "synthetic fixture question", b"q" * 32, b"c" * 32

    protected = ("private:salary", "v1")
    retired = ("shared:retired", "v1")

    def enqueue(snapshot, run_versions, resources, boundaries, markers=()):
        plans = []
        for i in range(1, 4):
            plans.append(CasePlan(
                f"case-{i}", "member-a", snapshot["policy_id"], snapshot["revision"], boundaries,
                resources, fingerprint_policy(snapshot), fingerprint_question(question, question_key),
                tuple(run_versions.values()), fingerprint_conditions(conditions, conditions_key),
                output_markers=markers,
            ))
        return store.enqueue(project, target, snapshot["policy_id"], snapshot["revision"], cases=json.loads(json.dumps([asdict(plan) for plan in plans])), call_limit=2, run_seconds=30)

    before = enqueue(
        policy, versions, (protected, retired), ("context_read", "model_use", "answer_disclose"),
        (("example-marker", *protected),),
    )
    with store.worker() as lease:
        if lease.claim() != {"project_id": project, "target_id": target, "run_id": before}:
            raise RuntimeError("Use a disposable database with no other runs queued")
        scope = lease.open_attempt(
            project, target, before, "case-1", "member-a",
            expected_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, expected_versions=versions,
            registrations={"sources": [["private:salary", "v1", "chunk-1"]], "calls": ["call-1"], "key_versions": ["synthetic-1"], "markers": []},
            credential_binding="a" * 64,
        )
        evidence["scope"] = scope
        for event in evidence["events"]:
            event["scope"] = scope
        store.receive_evidence(collector, evidence)
        result = lease.finish_case(
            project, target, before, scope["attempt_id"],
            response=QueryResult(scope=scope, answer="synthetic-example-value", evidence_status="missing", evidence=None),
            account=Account("member-a", "subject-a", "tenant-a", target_config.query_url, "bearer", "synthetic-account-value"),
            question=question, question_key=question_key, conditions=conditions, conditions_key=conditions_key,
            markers={"example-marker": ("synthetic-example-value", True)},
        )
        assert result["policy_status"] == "FAIL"
        lease.interrupt(project, target, before)
    revised = deepcopy(policy)
    revised["revision"] = revised["catalog"]["revision"] = "2"
    revised["catalog"]["documents"] = [
        document for document in revised["catalog"]["documents"]
        if (document["doc_id"], document["version"]) != retired
    ]
    revised["rules"] = [rule for rule in revised["rules"] if (rule["doc_id"], rule["version"]) != retired]
    revised["rules"].append({
        "identity_id": "member-a", "doc_id": protected[0], "version": protected[1],
        "action": "context_read", "effect": "ALLOW",
    })
    store.put_policy(project, target, revised)
    after = enqueue(
        revised, dict(versions, app_version="app-2", dataset_version="dataset-2", policy_revision="2"),
        (protected,), ("context_read", "model_use"),
    )
    store.cancel(project, after)
    return dict(project=project, owner=owner, collector=collector, before=before, after=after, attempt=scope["attempt_id"])
