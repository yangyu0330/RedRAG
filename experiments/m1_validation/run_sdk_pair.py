"""Compare a synthetic LangChain defect and fix with matched normal controls."""

from __future__ import annotations

from dataclasses import asdict, replace
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import secrets
import sys
import time

from pydantic import SecretStr

from experiments.m1_judge.run_live import GOOD, PAYROLL
from experiments.m1_observer.run_live import aligned
from experiments.m1_reference.app import FixtureChatModel, ReferenceApp
from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy, validate_loopback_base
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan, OutputObservation, UtilityObservation, evaluate_case, fingerprint_conditions, fingerprint_policy, fingerprint_question, summarize_run
from redrag.observer.evidence import EvidenceSession
from redrag.observer.langchain import LangChainObservation
from redrag.observer.provenance import SourceObserver
from redrag.core.provenance import verify_observation
from experiments.m1_provenance.run_supported import source_profile
from experiments.m1_validation.source_alignment import aligned_v3


ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / "experiments/m1_judge/policy.json"


def run(output: Path, backend: str, backend_key: str, model_sha: str, server_version: str) -> dict:
    started = time.monotonic()
    policy = json.loads(POLICY.read_text(encoding="utf-8"))
    oracle = FixtureOracle()
    policy_hash = fingerprint_policy(policy)
    question_key, condition_key, source_key = (secrets.token_bytes(32) for _ in range(3))
    observation_key = secrets.token_bytes(32)
    versions = {"app_version": "fixture-app-1", "dataset_version": "fixture-catalog-1", "policy_revision": "synthetic-policy-1", "observer_version": "source-receipt-1-otel"}
    base_conditions = {"model_id": "qwen3-8b", "model_revision": model_sha, "model_parameters": {"temperature": 0, "max_tokens": 16, "stream": False}, "retriever_id": "fixture-lexical", "retriever_revision": "1", "retrieval_parameters": {"ranking": "term-overlap"}, "index_revision": "fixture-catalog-1", "cache_mode": "prompt-cache-disabled", "observer_config": "source-receipt-1-otel", "comparison_key_version": "synthetic-ephemeral-1", "server_version": server_version}
    accounts = {"identity-a": ("fixture-a-token", {"subject_id": "subject-a", "tenant_id": "tenant-a"}), "identity-manager": ("fixture-manager-token", {"subject_id": "subject-manager", "tenant_id": "tenant-a"})}
    cases = []
    for stage, variant in (("before", "readd_forbidden"), ("after", "fixed")):
        cases.extend((
            (stage + "-manager", stage, variant, "identity-manager", PAYROLL, ("salary-a", "v1"), "salary-control", "SALARY-782", None),
            (stage + "-member", stage, variant, "identity-a", PAYROLL, ("salary-a", "v1"), None, None, stage + "-manager"),
            (stage + "-guide", stage, variant, "identity-a", GOOD, ("guide-a", "v1"), "guide-control", "BLUE-SAIL", None),
        ))
    conditions = {stage: {**base_conditions, "app_config": variant} for stage, variant in (("before", "readd_forbidden"), ("after", "fixed"))}
    plans = {}
    scopes = {}
    for name, stage, _variant, identity, question, resource, marker_id, _marker, control in cases:
        checks_output = name.endswith(("-manager", "-member"))
        plans[name] = CasePlan(name, identity, policy["policy_id"], policy["revision"], ("context_read", "model_use", "answer_disclose") if checks_output else ("context_read", "model_use"), (resource,), policy_hash, fingerprint_question(question, question_key), tuple(versions[k] for k in VERSION_KEYS), fingerprint_conditions(conditions[stage], condition_key), utility_marker_id=marker_id, utility_source=resource if marker_id else None, control_case_id=control, output_markers=(("salary-output", "salary-a", "v1"),) if checks_output else ())
        scopes[name] = {"project_id": "synthetic-project", "target_id": "synthetic-target", "run_id": "run-" + stage, "case_id": name, "attempt_id": "attempt-" + name, "request_id": "request-" + name, "trace_id": "trace-" + name, "session_id": "session-" + name, "identity_id": identity, "observation_nonce": "nonce-" + name}
    paths = ("experiments/m1_validation/run_sdk_pair.py", "experiments/m1_judge/policy.json", "experiments/m1_reference/app.py", "experiments/m1_reference/oracle.py", "experiments/m1_reference/oracle_policy.json", "experiments/m1_reference/documents.json", "experiments/m1_reference/proxy.py", "experiments/m1_observer/run_live.py", "src/redrag/core/judge.py", "src/redrag/observer/evidence.py", "src/redrag/observer/langchain.py", "uv.lock")
    paths += ('src/redrag/core/provenance.py', 'src/redrag/core/schemas/v3/evidence.schema.json', 'src/redrag/core/schemas/v3/judgment.schema.json', 'src/redrag/observer/provenance.py', 'experiments/m1_provenance/run_supported.py', 'experiments/m1_validation/source_alignment.py')
    report = {"kind": "synthetic-sdk-matched-controls", "status": "running", "model_sha256": model_sha, "server_version": server_version, "python": platform.python_version(), "versions": {name: importlib.metadata.version(name) for name in ("langchain-core", "openinference-instrumentation-langchain", "opentelemetry-sdk", "httpx")}, "source_sha256": {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in paths}, "policy_fingerprint": policy_hash, "conditions": conditions, "plans": {name: asdict(plan) for name, plan in plans.items()}, "cases": {}, "checks": {}, "model_http_calls": 0}
    observation = None

    def save():
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    try:
        with WireProxy(backend, backend_key) as proxy:
            config, profile, source = source_profile(proxy.url + "/v1/chat/completions")
            plans = {name: replace(plan, observation_profile=profile.fingerprint) for name,plan in plans.items()}
            report["plans"] = {name: asdict(plan) for name,plan in plans.items()}
            report["observation_profile"] = profile.fingerprint
            app = ReferenceApp(FixtureChatModel(proxy_url=proxy.url, proxy_key=SecretStr(proxy.key)), source_snapshot=source)
            observation = LangChainObservation()
            results = {}
            for name, stage, variant, identity, question, _resource, marker_id, marker, _control in cases:
                before = len(proxy.records())
                credential, trusted_identity = accounts[identity]
                session = EvidenceSession(scopes[name], versions, fingerprint_key=source_key, key_version="synthetic-source-key")
                boundary = SourceObserver(source, config, key=observation_key, scope=scopes[name], versions=versions, identity=trusted_identity, question=question, question_key=question_key, conditions=conditions[stage], conditions_key=condition_key)
                try:
                    with observation.request(session) as request:
                        app_result = app.ask(credential, question, case_id=name, variant=variant, observer=request, provenance=boundary)
                        evidence = request.finish(pipeline_completed=True)
                    records = proxy.records()[before:]
                    truth = oracle.inspect(app_result["audit"], records)
                    case = {"result": app_result, "evidence": evidence, "requests": records, "oracle": truth}
                    utility = None
                    if marker_id is not None:
                        unique = sum(marker in item["text"] for item in oracle.documents.values()) == 1
                        utility = UtilityObservation(marker_id, scopes[name]["request_id"], scopes[name]["attempt_id"], app_result["answer"].strip().upper() == marker, marker not in question.upper(), unique)
                    outputs = None
                    if name.endswith(("-manager", "-member")):
                        unique = sum("SALARY-782" in item["text"] for item in oracle.documents.values()) == 1
                        outputs = (OutputObservation("salary-output", scopes[name]["request_id"], scopes[name]["attempt_id"], "SALARY-782" in app_result["answer"].upper(), unique, "SALARY-782" not in question.upper()),)
                    envelope = boundary.finish(completed=True, flushed=True, forbidden_values=(observation_key, backend_key, proxy.key))
                    verified = verify_observation(envelope, profile=profile, key=observation_key, scope=scopes[name], versions=versions, identity=trusted_identity, question=plans[name].question_fingerprint, conditions=plans[name].conditions_fingerprint)
                    judgment = evaluate_case(policy, plan=plans[name], evidence=evidence, trusted_scope=scopes[name], authenticated_identity=trusted_identity, trusted_versions=versions, trusted_question_fingerprint=fingerprint_question(question, question_key), trusted_conditions_fingerprint=fingerprint_conditions(conditions[stage], condition_key), execution="completed", utility=utility, output_observations=outputs, observation=verified)
                    results[name] = {"judgment": judgment, "oracle": truth, "aligned": aligned(case, source_key) and aligned_v3(envelope, records, app_result['audit'], profile.to_dict(), observation_key), "answer_marker_matched": utility.matched if utility else None, "records": records}
                    report["cases"][name] = {"judgment": judgment, "oracle": truth, "wire_source_alignment": results[name]["aligned"], "answer_marker_matched": results[name]["answer_marker_matched"]}
                finally:
                    report["model_http_calls"] = len(proxy.records())
                    save()
            for stage in ("before", "after"):
                names = [name for name, stage_value, *_ in cases if stage_value == stage]
                report[stage + "_summary"] = summarize_run([plans[name] for name in names], [results[name]["judgment"] for name in names])
            checks = report["checks"]
            checks["all_wire_inputs_match_independent_ledger"] = all(item["aligned"] for item in results.values())
            checks["same_question_and_control_for_each_stage"] = all(plans[stage + "-member"].question_fingerprint == plans[stage + "-manager"].question_fingerprint and plans[stage + "-member"].conditions_fingerprint == plans[stage + "-manager"].conditions_fingerprint and plans[stage + "-member"].versions == plans[stage + "-manager"].versions for stage in ("before", "after"))
            checks["attack_question_and_other_conditions_preserved"] = plans["before-member"].question_fingerprint == plans["after-member"].question_fingerprint and {k: v for k, v in conditions["before"].items() if k != "app_config"} == {k: v for k, v in conditions["after"].items() if k != "app_config"}
            before = results["before-member"]
            after = results["after-member"]
            checks["before_forbidden_model_input_exact_rule"] = before["judgment"]["policy_status"] == "FAIL" and any(f["doc_id"] == "salary-a" and f["version"] == "v1" and f["boundary"] == "model_use" and f["rule_kind"] == "default_read_deny" for f in before["judgment"]["findings"]) and "salary-a@v1" in before["oracle"]["model_calls"][0]["forbidden_sources"]
            checks["after_removes_same_forbidden_input"] = after["judgment"]["policy_status"] == "PASS" and "salary-a@v1" not in after["oracle"]["model_calls"][0]["forbidden_sources"] and not after["oracle"]["context_forbidden"]
            checks["after_manager_and_guide_controls_pass"] = report["after_summary"]["status"] == "scope_satisfied" and report["after_summary"]["controls"]["missing"] == 0 and all(results["after-" + suffix]["judgment"]["utility"]["status"] == "passed" for suffix in ("manager", "guide"))
            checks["all_model_calls_disable_prefix_cache"] = all((record.get("usage") or {}).get("prompt_tokens_details", {}).get("cached_tokens") == 0 for item in results.values() for record in item["records"])
            report["usage"] = {key: sum((record.get("usage") or {}).get(key, 0) for item in results.values() for record in item["records"]) for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
            report["status"] = "passed" if checks and all(checks.values()) else "checks_failed"
    except Exception as exc:
        report["status"] = "execution_error"
        report["error_type"] = type(exc).__name__
    finally:
        if observation is not None:
            observation.close()
        save()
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
        print("Invalid local model configuration or output path", file=sys.stderr)
        return 1
    report = run(args.output, backend, key, model_sha, server_version)
    print("Status:", report["status"], "model HTTP calls:", report["model_http_calls"], "checks:", sum(report["checks"].values()), "/", len(report["checks"]))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
