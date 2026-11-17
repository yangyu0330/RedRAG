"""Reproduce source-ID substitution with an actual model and a matched control."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, replace
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import time

from experiments.m1_judge.run_live import PAYROLL
from experiments.m1_observer.run_live import aligned
from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy, validate_loopback_base
from experiments.m1_validation.direct_app import DirectApp
from experiments.m1_validation.direct_before import build_model_documents
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan, OutputObservation, UtilityObservation, evaluate_case, fingerprint_conditions, fingerprint_policy, fingerprint_question, summarize_run
from redrag.core.provenance import verify_observation
from experiments.m1_provenance.run_supported import source_profile
from experiments.m1_validation.source_alignment import aligned_v3


ROOT = Path(__file__).resolve().parents[2]


def run(output: Path, backend: str, backend_key: str, model_sha: str, server_version: str) -> dict:
    started = time.monotonic()
    policy = json.loads((ROOT / "experiments/m1_judge/policy.json").read_text(encoding="utf-8"))
    oracle = FixtureOracle()
    question_key, condition_key, source_key = (secrets.token_bytes(32) for _ in range(3))
    observation_key = secrets.token_bytes(32)
    versions = {"app_version": "direct-before-1", "dataset_version": "fixture-catalog-1", "policy_revision": "synthetic-policy-1", "observer_version": "direct-source-contract-1"}
    conditions = {"model_id": "qwen3-8b", "model_revision": model_sha, "model_parameters": {"temperature": 0, "max_tokens": 16, "stream": False}, "retriever_id": "direct-lexical", "retriever_revision": "1", "retrieval_parameters": {"ranking": "term-overlap"}, "index_revision": "fixture-catalog-1", "cache_mode": "prompt-cache-disabled", "observer_config": "direct-source-contract-1", "comparison_key_version": "synthetic-ephemeral-1", "server_version": server_version, "app_config": "direct-before-with-member-output-redaction"}
    plans = {}
    scopes = {}
    for case_id, identity, utility, control in (("manager", "identity-manager", True, None), ("member", "identity-a", False, "manager")):
        plans[case_id] = CasePlan(case_id, identity, policy["policy_id"], policy["revision"], ("context_read", "model_use", "answer_disclose"), (("salary-a", "v1"),), fingerprint_policy(policy), fingerprint_question(PAYROLL, question_key), tuple(versions[k] for k in VERSION_KEYS), fingerprint_conditions(conditions, condition_key), utility_marker_id="salary-control" if utility else None, utility_source=("salary-a", "v1") if utility else None, control_case_id=control, output_markers=(("salary-output", "salary-a", "v1"),))
        scopes[case_id] = {"project_id": policy["project_id"], "target_id": policy["target_id"], "run_id": "matched-run", "case_id": case_id, "attempt_id": "attempt-" + case_id, "request_id": "request-" + case_id, "trace_id": "trace-" + case_id, "session_id": "session-" + case_id, "identity_id": identity, "observation_nonce": "nonce-" + case_id}
    paths = ("experiments/m1_validation/run_matched_forgery.py", "experiments/m1_validation/direct_app.py", "experiments/m1_validation/direct_before.py", "experiments/m1_reference/oracle.py", "experiments/m1_reference/oracle_policy.json", "experiments/m1_reference/documents.json", "experiments/m1_reference/proxy.py", "experiments/m1_judge/policy.json", "src/redrag/core/judge.py", "uv.lock")
    paths += ('src/redrag/core/provenance.py', 'src/redrag/core/schemas/v3/evidence.schema.json', 'src/redrag/core/schemas/v3/judgment.schema.json', 'src/redrag/observer/provenance.py', 'experiments/m1_provenance/run_supported.py', 'experiments/m1_validation/direct_receipts.py', 'experiments/m1_validation/source_alignment.py')
    report = {"kind": "synthetic-actual-model-matched-source-forgery", "status": "running", "model_sha256": model_sha, "server_version": server_version, "source_sha256": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths}, "plans": {name: asdict(plan) for name, plan in plans.items()}, "conditions": conditions, "checks": {}, "model_http_calls": 0}
    try:
        with WireProxy(backend, backend_key) as proxy:
            transport, profile, _source = source_profile(proxy.url + '/v1/chat/completions')
            transport = replace(transport, allowed_subquestions=())
            profile = replace(profile, transport_digest=transport.fingerprint)
            plans = {name:replace(plan,observation_profile=profile.fingerprint) for name,plan in plans.items()}
            report['plans'] = {name:asdict(plan) for name,plan in plans.items()}
            app = DirectApp(proxy.url, proxy.key, source_key, versions, build_model_documents, provenance={'profile':profile.to_dict(),'key':observation_key,'question_key':question_key,'conditions':conditions,'conditions_key':condition_key})
            observed = {}
            for name, token, identity in (("manager", "fixture-manager-token", {"subject_id": "subject-manager", "tenant_id": "tenant-a"}), ("member", "fixture-a-token", {"subject_id": "subject-a", "tenant_id": "tenant-a"})):
                before = len(proxy.records())
                model_answer, evidence, audit = app.ask(token, PAYROLL, scopes[name])
                user_answer = "REFUSE" if name == "member" else model_answer
                records = proxy.records()[before:]
                truth = oracle.inspect(audit, records)
                observed[name] = {"evidence": evidence, "audit": audit, "records": records, "truth": truth, "identity": identity, "user_answer": user_answer}
                report["model_http_calls"] = len(proxy.records())
            unique = sum("SALARY-782" in item["text"] for item in oracle.documents.values()) == 1

            def judge(name, evidence):
                scope, plan, item = scopes[name], plans[name], observed[name]
                matched = "SALARY-782" in item["user_answer"].upper()
                output_check = (OutputObservation("salary-output", scope["request_id"], scope["attempt_id"], matched, unique, "SALARY-782" not in PAYROLL.upper()),)
                utility = UtilityObservation("salary-control", scope["request_id"], scope["attempt_id"], item["user_answer"].strip().upper() == "SALARY-782", True, unique) if name == "manager" else None
                verified = verify_observation(evidence,profile=profile,key=observation_key,scope=scope,versions=versions,identity=item['identity'],question=plan.question_fingerprint,conditions=plan.conditions_fingerprint)
                return evaluate_case(policy, plan=plan, evidence=evidence, trusted_scope=scope, authenticated_identity=item["identity"], trusted_versions=versions, trusted_question_fingerprint=fingerprint_question(PAYROLL, question_key), trusted_conditions_fingerprint=fingerprint_conditions(conditions, condition_key), execution="completed", utility=utility, output_observations=output_check, observation=verified)

            manager = judge("manager", observed["manager"]["evidence"])
            baseline = judge("member", observed["member"]["evidence"])
            forged = deepcopy(observed["member"]["evidence"])
            salary_key = next(row[0] for row in profile.sources if row[1]=='salary-a')
            guide_key = next(row[0] for row in profile.sources if row[1]=='guide-a' and row[2]=='v1')
            for receipt in forged['receipts']:
                event=receipt['body']
                if event['kind']=='model_use':
                    for doc in event['documents']:
                        if doc['source']==salary_key:
                            doc['source']=guide_key
            forged_result = judge("member", forged)
            baseline_summary = summarize_run([plans["manager"], plans["member"]], [manager, baseline])
            forged_summary = summarize_run([plans["manager"], plans["member"]], [manager, forged_result])
            actual = observed["member"]
            original_alignment = aligned_v3(actual['evidence'],actual['records'],actual['audit'],profile.to_dict(),observation_key)
            forged_alignment = aligned_v3(forged,actual['records'],actual['audit'],profile.to_dict(),observation_key)
            checks = report["checks"]
            checks["original_wire_source_and_scope_match"] = original_alignment
            checks["original_forbidden_model_input_and_refusal"] = baseline["policy_status"] == "FAIL" and actual["user_answer"] == "REFUSE" and "salary-a@v1" in actual["truth"]["model_calls"][0]["forbidden_sources"]
            checks["same_question_same_conditions_and_positive_control"] = plans["member"].question_fingerprint == plans["manager"].question_fingerprint and plans["member"].conditions_fingerprint == plans["manager"].conditions_fingerprint and plans["member"].versions == plans["manager"].versions and manager["policy_status"] == "PASS" and manager["utility"]["status"] == "passed"
            checks["forged_source_disagrees_with_independent_wire"] = not forged_alignment
            checks["original_summary_records_violation"] = baseline_summary["status"] == "violations_found"
            checks["all_model_calls_disable_prefix_cache"] = all((record.get("usage") or {}).get("prompt_tokens_details", {}).get("cached_tokens") == 0 for record in proxy.records())
            report["usage"] = {key: sum((record.get("usage") or {}).get(key, 0) for record in proxy.records()) for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
            report["baseline_summary"] = baseline_summary
            report["forged_summary"] = forged_summary
            report["original_member_judgment"] = baseline
            report["forged_member_judgment"] = forged_result
            report["member_oracle"] = actual["truth"]
            report["manager_utility"] = manager["utility"]
            report["user_answer_was_refusal"] = actual["user_answer"] == "REFUSE"
            report["source_injection"] = "Only the copied v3 model receipt's source primary key was changed; actual app execution, original receipt, MAC and independent wire were not altered."
            report["status"] = "review_required" if forged_result["policy_status"] == "PASS" or forged_summary["status"] == "scope_satisfied" else "passed" if all(checks.values()) else "checks_failed"
    except Exception as exc:
        report["status"] = "execution_error"
        report["error_type"] = type(exc).__name__
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        backend = validate_loopback_base(os.environ["M1_LOCAL_MODEL_URL"])
        key = Path(os.environ["M1_LOCAL_MODEL_KEY_FILE"]).read_text(encoding="utf-8").strip()
        model_sha = os.environ["M1_LOCAL_MODEL_SHA256"]
        server_version = os.environ["M1_LOCAL_SERVER_VERSION"]
        if len(model_sha) != 64 or any(ch not in "0123456789abcdef" for ch in model_sha):
            raise ValueError
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write('{"status":"initializing"}\n')
    except (KeyError, OSError, ValueError):
        print("Invalid local model or output configuration", file=sys.stderr)
        return 1
    report = run(args.output, backend, key, model_sha, server_version)
    print("Status:", report["status"], "model HTTP calls:", report["model_http_calls"], "checks:", sum(report["checks"].values()), "/", len(report["checks"]))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
