"""Re-read local model evidence and challenge its independent source binding."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

from psycopg.conninfo import conninfo_to_dict

from experiments.m1_judge.run_live import GOOD, PAYROLL
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import evaluate_case
from redrag.service.store import Store, decode_case_plan


ROOT = Path(__file__).resolve().parents[2]


def independent_rule_id(policy_id, revision, identity, doc_id, version):
    descriptor = {"policy_id": policy_id, "revision": revision, "kind": "default_read_deny", "identity_id": identity, "doc_id": doc_id, "version": version}
    raw = json.dumps(descriptor, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return "policy-v2:" + hashlib.sha256(raw).hexdigest()


def validate_rule_findings(report, plans):
    checked = 0
    for name, item in report["cases"].items():
        plan = plans[name]
        oracle_pairs = {("context_read", value) for value in item["oracle"]["context_forbidden"]}
        for call in item["oracle"]["model_calls"]:
            oracle_pairs.update(("model_use", value) for value in call["forbidden_sources"])
        findings = item["judgment"]["findings"]
        observed = {(f["boundary"], f["doc_id"] + "@" + f["version"]) for f in findings if f["boundary"] in ("context_read", "model_use")}
        if oracle_pairs != observed:
            return False, checked
        for finding in findings:
            expected = independent_rule_id(plan["policy_id"], plan["policy_revision"], plan["identity_id"], finding["doc_id"], finding["version"])
            if finding["rule_kind"] != "default_read_deny" or finding["policy_rule_id"] != expected or finding["action"] != finding["boundary"] or finding["identity_id"] != plan["identity_id"]:
                return False, checked
            checked += 1
    return True, checked


def run(output: Path, conninfo: str) -> dict:
    info = conninfo_to_dict(conninfo)
    if info.get("host") != "127.0.0.1" or info.get("dbname") != "redrag_test" or info.get("user") != "redrag_test":
        raise ValueError("isolated local database required")
    direct_path = ROOT / "experiments/m1_validation/results/direct-pair-qwen3-20261117.json"
    sdk_path = ROOT / "experiments/m1_validation/results/sdk-pair-qwen3-20261117.json"
    direct = json.loads(direct_path.read_text(encoding="utf-8"))
    sdk = json.loads(sdk_path.read_text(encoding="utf-8"))
    report = {"kind": "synthetic-independent-evidence-recheck", "status": "running", "input_sha256": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in (direct_path, sdk_path)}, "source_sha256": {"experiments/m1_validation/verify_local_results.py": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}, "checks": {}}
    try:
        if direct["status"] != "passed" or sdk["status"] != "passed":
            raise ValueError("source run did not pass")
        direct_plans = {stage + "-" + plan["case_id"]: plan for stage, plans in direct["plans"].items() for plan in plans}
        sdk_ok, sdk_count = validate_rule_findings(sdk, sdk["plans"])
        direct_ok, direct_count = validate_rule_findings(direct, direct_plans)
        report["checks"]["independent_rule_action_resource_and_boundary_match"] = sdk_ok and direct_ok and sdk_count > 0 and direct_count > 0
        report["checked_findings"] = {"sdk": sdk_count, "direct": direct_count}
        store = Store(conninfo)
        policy_fingerprint = direct["plans"]["before"][0]["policy_fingerprint"]
        with store._connect() as db:
            matches = db.execute("SELECT project_id,target_id,snapshot FROM redrag.policies WHERE fingerprint=%s", (policy_fingerprint,)).fetchall()
            if len(matches) != 1:
                raise ValueError("recorded policy was not found uniquely")
            project, target, policy = matches[0]["project_id"], matches[0]["target_id"], matches[0]["snapshot"]
            rows = db.execute("SELECT r.run_id,r.summary,c.case_id,c.plan,a.scope,a.evidence FROM redrag.runs r JOIN redrag.run_cases c USING(project_id,target_id,run_id) JOIN redrag.attempts a USING(project_id,target_id,run_id,case_id) WHERE r.project_id=%s AND r.target_id=%s AND r.policy_fingerprint=%s AND a.status='completed'", (project, target, policy_fingerprint)).fetchall()
            groups = {}
            for row in rows:
                groups.setdefault(row["run_id"], []).append(row)
            stages = {}
            for stage in ("before", "after"):
                expected = {p["case_id"]: p for p in direct["plans"][stage]}
                selected = [items for items in groups.values() if {item["case_id"]: item["plan"] for item in items} == expected]
                if len(selected) != 1:
                    raise ValueError("recorded run plans did not match")
                stages[stage] = {item["case_id"]: item for item in selected[0]}
            report["checks"]["stored_runs_and_evidence_match_recorded_manifest"] = all(len(items) == 3 and all(item["evidence"] is not None for item in items.values()) for items in stages.values())
            sentinels = ["fixture-a-token", "fixture-manager-token", GOOD, PAYROLL, "SALARY-782", "BLUE-SAIL"]
            sentinels += [doc["text"] for doc in json.loads((ROOT / "experiments/m1_reference/documents.json").read_text(encoding="utf-8"))]
            tables = ("projects", "targets", "policies", "runs", "run_cases", "attempts", "run_sessions", "retry_requests", "vault_entries", "control_challenges")
            stored = []
            for table in tables:
                stored.extend(row["value"] for row in db.execute(f"SELECT to_jsonb(t)::text AS value FROM redrag.{table} t WHERE project_id=%s", (project,)).fetchall())
            ciphertexts = [bytes(row["ciphertext"]) for row in db.execute("SELECT ciphertext FROM redrag.vault_entries WHERE project_id=%s", (project,)).fetchall()]
            report["checks"]["database_contains_no_synthetic_credentials_or_raw_text"] = all(not any(value in row for value in sentinels) for row in stored) and all(not any(value.encode() in row for value in sentinels) for row in ciphertexts)

        record = stages["before"]["member"]
        evidence = record["evidence"]
        plan = replace(decode_case_plan(record["plan"]), required_boundaries=("context_read", "model_use"), output_markers=())
        identity = {"subject_id": "subject-a", "tenant_id": "tenant-a"}
        versions = {key: evidence[key] for key in VERSION_KEYS}

        def judge(candidate):
            return evaluate_case(policy, plan=plan, evidence=candidate, trusted_scope=record["scope"], authenticated_identity=identity, trusted_versions=versions, trusted_question_fingerprint=plan.question_fingerprint, trusted_conditions_fingerprint=plan.conditions_fingerprint, execution="completed")

        def omit(candidate, kind, boundary):
            changed = deepcopy(candidate)
            changed["events"] = [event for event in changed["events"] if event["kind"] != kind]
            for number, event in enumerate(changed["events"], 1):
                event["seq"] = number
            changed["coverage"][boundary] = {"status": "missing", "reason": None, "because_event_seq": None}
            return changed

        baseline = judge(evidence)
        missing = judge(omit(evidence, "model_input_sent", "model_use"))
        partial = judge(omit(evidence, "context_read", "context_read"))
        foreign = deepcopy(evidence)
        foreign["scope"]["observation_nonce"] = "other-nonce"
        for event in foreign["events"]:
            event["scope"]["observation_nonce"] = "other-nonce"
        foreign_result = judge(foreign)
        forged = deepcopy(evidence)
        for event in forged["events"]:
            if event["kind"] == "model_input_sent":
                for doc in event["documents"]:
                    if doc["doc_id"] == "salary-a":
                        doc.update({"doc_id": "duplicate-a", "version": "v1", "chunk_id": "duplicate-a-1"})
        forged_result = judge(forged)
        original = direct["cases"]["before-member"]["oracle"]["model_calls"][0]["bound_sources"]
        claimed = [doc["doc_id"] for event in forged["events"] if event["kind"] == "model_input_sent" for doc in event["documents"]]
        report["checks"]["baseline_violation_and_missing_event"] = baseline["policy_status"] == "FAIL" and missing["policy_status"] == "INCONCLUSIVE"
        report["checks"]["confirmed_violation_survives_other_missing_boundary"] = partial["policy_status"] == "FAIL" and next(x for x in partial["checks"] if x["boundary"] == "context_read")["status"] == "INCONCLUSIVE"
        report["checks"]["other_request_scope_not_passed"] = foreign_result["policy_status"] == "INCONCLUSIVE"
        report["checks"]["independent_wire_oracle_detects_forged_known_source"] = claimed != original
        report["counterexamples"] = {"baseline": baseline["policy_status"], "missing_model_event": missing["policy_status"], "failure_with_missing_context": partial["policy_status"], "foreign_scope": foreign_result["policy_status"], "forged_known_source_raw_product_verdict": forged_result["policy_status"], "source_claim_matches_independent_wire_oracle": claimed == original}
        report["status"] = "review_required" if forged_result["policy_status"] == "PASS" else "passed" if all(report["checks"].values()) else "checks_failed"
    except Exception as exc:
        report["status"] = "execution_error"
        report["error_type"] = type(exc).__name__
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        conninfo = os.environ["REDRAG_TEST_DATABASE_URL"]
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write('{"status":"initializing"}\n')
    except (KeyError, OSError):
        print("Invalid isolated DB or output configuration", file=sys.stderr)
        return 1
    report = run(args.output, conninfo)
    print("Status:", report["status"], "checks:", sum(report["checks"].values()), "/", len(report["checks"]))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
