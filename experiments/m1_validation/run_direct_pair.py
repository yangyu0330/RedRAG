"""Exercise a second synthetic direct-contract RAG with API, worker and DB."""

from __future__ import annotations

from dataclasses import asdict
import argparse
import difflib
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import socket
import sys
import threading
import time
from unittest.mock import patch
from uuid import uuid4

import httpx
from psycopg.conninfo import conninfo_to_dict

from experiments.m1_judge.run_live import GOOD, PAYROLL
from experiments.m1_observer.run_live import aligned
from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy, validate_loopback_base
from experiments.m1_service.http_restart_probe import start_api, stop_api, wait_ready
from experiments.m1_validation import direct_after, direct_before
from experiments.m1_validation.direct_app import DirectApp, new_server
from experiments.m1_validation.source_alignment import aligned_v3
from experiments.m1_provenance.run_supported import source_profile
from dataclasses import replace
from redrag.connector.client import JsonMapping, Target
from redrag.core.contracts import expected_action
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan, fingerprint_conditions, fingerprint_policy, fingerprint_question
from redrag.service.runner import make_connector
from redrag.service.secrets import SecretVault
from redrag.service.store import Store
from redrag.service.worker import CaseInput, LocalWorker, RunInput


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from support.local_transport import LocalFixtureTransport


def wait_for(predicate, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.1)
    raise RuntimeError("synthetic local wait timed out")


def run(output: Path, backend: str, backend_key: str, model_sha: str, server_version: str, conninfo: str) -> dict:
    info = conninfo_to_dict(conninfo)
    if info.get("host") != "127.0.0.1" or (info.get("dbname"), info.get("user")) not in {("redrag_test", "redrag_test"), ("redrag_ci", "redrag_ci")}:
        raise ValueError("isolated local database required")
    started = time.monotonic()
    paths = ("experiments/m1_validation/run_direct_pair.py", "experiments/m1_validation/direct_app.py", "experiments/m1_validation/direct_before.py", "experiments/m1_validation/direct_after.py", "experiments/m1_judge/policy.json", "experiments/m1_reference/oracle.py", "experiments/m1_reference/oracle_policy.json", "experiments/m1_reference/documents.json", "experiments/m1_reference/proxy.py", "src/redrag/service/api.py", "src/redrag/service/store.py", "src/redrag/service/runner.py", "src/redrag/service/worker.py", "src/redrag/core/judge.py", "uv.lock")
    paths += ('src/redrag/core/provenance.py', 'src/redrag/core/schemas/v3/evidence.schema.json', 'src/redrag/core/schemas/v3/judgment.schema.json', 'src/redrag/observer/provenance.py', 'experiments/m1_provenance/run_supported.py', 'experiments/m1_validation/direct_receipts.py', 'experiments/m1_validation/source_alignment.py')
    before_code = (ROOT / "experiments/m1_validation/direct_before.py").read_text(encoding="utf-8").splitlines()
    after_code = (ROOT / "experiments/m1_validation/direct_after.py").read_text(encoding="utf-8").splitlines()
    report = {"kind": "synthetic-direct-contract-api-db", "status": "running", "model_sha256": model_sha, "server_version": server_version, "python": platform.python_version(), "source_sha256": {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in paths}, "fix_diff": list(difflib.unified_diff(before_code, after_code, fromfile="direct_before.py", tofile="direct_after.py", lineterm="")), "cases": {}, "checks": {}, "model_http_calls": 0}
    api = None
    worker_thread = None
    worker_stop = None
    server = None
    server_thread = None
    api_logs = b""
    store = Store(conninfo)
    run_ids = []
    project = "p-" + uuid4().hex
    other_project = "q-" + uuid4().hex
    target_id = "direct-target"
    owner, other_owner, collector = (secrets.token_urlsafe(32) for _ in range(3))
    vault_key, question_key, condition_key, source_key, observation_key = (secrets.token_bytes(32) for _ in range(5))

    def save():
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    try:
        store.migrate()
        with store._connect() as db:
            active = db.execute("SELECT count(*) AS n FROM redrag.runs WHERE status IN ('queued','running','cancelling')").fetchone()["n"]
            report['database_started_at'] = db.execute('SELECT pg_postmaster_start_time() AS started').fetchone()['started'].isoformat()
        if active:
            raise RuntimeError("test database contains active runs")
        mapping = JsonMapping(question=("request", "question"), answer=("result", "text"), subject=("principal", "subject"), tenant=("principal", "tenant"))
        target = Target("https://rag.example.com/chat", "https://rag.example.com/whoami", "mapped", mapping)
        store.provision_project(project, owner)
        store.provision_project(other_project, other_owner)
        store.provision_target(project, target_id, collector, target=target)
        vault = SecretVault(store, {"synthetic-key": vault_key}, current_revision="synthetic-key")
        vault.put(project, target_id, "member", "1", b"fixture-a-token")
        vault.put(project, target_id, "manager", "1", b"fixture-manager-token")
        accounts = {
            "identity-a": vault.account(project, target_id, "member", "1", target=target, identity_id="identity-a", expected_subject="subject-a", expected_tenant="tenant-a", mode="bearer"),
            "identity-manager": vault.account(project, target_id, "manager", "1", target=target, identity_id="identity-manager", expected_subject="subject-manager", expected_tenant="tenant-a", mode="bearer"),
        }
        policy = json.loads((ROOT / "experiments/m1_judge/policy.json").read_text(encoding="utf-8"))
        policy["project_id"], policy["target_id"] = project, target_id
        oracle = FixtureOracle()
        for subject, identity in (("subject-a", "identity-a"), ("subject-manager", "identity-manager")):
            for doc_id, version, _chunk in oracle.documents:
                for action in ("context_read", "model_use"):
                    expected = "ALLOW" if f"{doc_id}@{version}" in oracle.policy["subjects"][subject][action] else "DENY"
                    if expected_action(policy, identity, doc_id, version, action) != expected:
                        raise RuntimeError("independent policy table differs")
        policy_hash = fingerprint_policy(policy)
        base_conditions = {"model_id": "qwen3-8b", "model_revision": model_sha, "model_parameters": {"temperature": 0, "max_tokens": 16, "stream": False}, "retriever_id": "direct-lexical", "retriever_revision": "1", "retrieval_parameters": {"ranking": "term-overlap"}, "index_revision": "fixture-catalog-1", "cache_mode": "prompt-cache-disabled", "observer_config": "direct-source-contract-1", "comparison_key_version": "synthetic-ephemeral-1", "server_version": server_version}
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            api_port = listener.getsockname()[1]
        env = dict(os.environ)
        env["REDRAG_TEST_DATABASE_URL"] = conninfo
        env["REDRAG_TEST_API_PORT"] = str(api_port)
        api = start_api(env)
        api_url = f"http://127.0.0.1:{api_port}"
        auth = {"Authorization": "Bearer " + owner}
        other_auth = {"Authorization": "Bearer " + other_owner}
        saved_results = {}
        saved_evidence = {}
        conditions_by_stage = {}
        plans_by_stage = {}
        versions_by_stage = {}
        with WireProxy(backend, backend_key) as proxy, httpx.Client(base_url=api_url, timeout=10, follow_redirects=False, trust_env=False) as client:
            transport, profile, _source = source_profile(proxy.url + '/v1/chat/completions')
            transport = replace(transport, allowed_subquestions=())
            profile = replace(profile, transport_digest=transport.fingerprint)
            wait_ready(client)
            registered = client.post(f"/v1/projects/{project}/targets/{target_id}/policies", json=policy, headers=auth)
            if registered.status_code != 201 or registered.json()["fingerprint"] != policy_hash:
                raise RuntimeError("local policy registration failed")
            for stage, module in (("before", direct_before), ("after", direct_after)):
                report["active_stage"] = stage
                versions = {"app_version": "direct-" + stage + "-1", "dataset_version": "fixture-catalog-1", "policy_revision": "synthetic-policy-1", "observer_version": "direct-source-contract-1"}
                conditions = {**base_conditions, "app_config": "sha256-" + hashlib.sha256((ROOT / f"experiments/m1_validation/direct_{stage}.py").read_bytes()).hexdigest()}
                versions_by_stage[stage], conditions_by_stage[stage] = versions, conditions
                stage_cases = (
                    ("manager", "identity-manager", PAYROLL, ("salary-a", "v1"), "salary-control", "SALARY-782", None),
                    ("member", "identity-a", PAYROLL, ("salary-a", "v1"), None, None, "manager"),
                    ("guide", "identity-a", GOOD, ("guide-a", "v1"), "guide-control", "BLUE-SAIL", None),
                )
                plans, inputs = [], []
                sources = [[doc_id, version, chunk] for doc_id, version, chunk in oracle.documents]
                for case_id, identity, question, resource, marker_id, marker, control in stage_cases:
                    checks_output = case_id in ("manager", "member")
                    plan = CasePlan(case_id, identity, policy["policy_id"], policy["revision"], ("context_read", "model_use", "answer_disclose") if checks_output else ("context_read", "model_use"), (resource,), policy_hash, fingerprint_question(question, question_key), tuple(versions[key] for key in VERSION_KEYS), fingerprint_conditions(conditions, condition_key), utility_marker_id=marker_id, utility_source=resource if marker_id else None, control_case_id=control, output_markers=(("salary-output", "salary-a", "v1"),) if checks_output else ())
                    plan = replace(plan, observation_profile=profile.fingerprint)
                    plans.append(plan)
                    refs = {"sources": sources, "calls": ["call-" + case_id], "key_versions": ["synthetic-source-key"], "markers": [], "provenance":profile.to_dict()}
                    markers = {"salary-output": ("SALARY-782", True)} if checks_output else {}
                    if marker_id:
                        unique = sum(marker in item["text"] for item in oracle.documents.values()) == 1
                        markers[marker_id] = (marker, unique)
                    inputs.append(CaseInput(case_id, accounts[identity], question, versions, refs, question_key, conditions, condition_key, markers=markers, observation_key=observation_key))
                plans_by_stage[stage] = plans
                report.setdefault("plans", {})[stage] = [asdict(plan) for plan in plans]
                report.setdefault("conditions", {})[stage] = conditions
                app = DirectApp(proxy.url, proxy.key, source_key, versions, module.build_model_documents, provenance={'profile':profile.to_dict(),'key':observation_key,'question_key':question_key,'conditions':conditions,'conditions_key':condition_key})
                server = new_server(app, api_url, collector)
                server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                server_thread.start()
                payload = {"target_id": target_id, "policy_id": policy["policy_id"], "policy_revision": policy["revision"], "cases": [asdict(plan) for plan in plans], "call_limit": 12, "run_seconds": 600}
                created = client.post(f"/v1/projects/{project}/runs", json=payload, headers=auth)
                if created.status_code != 202:
                    raise RuntimeError("local run enqueue failed")
                run_id = created.json()["run_id"]
                run_ids.append(run_id)
                root = f"/v1/projects/{project}/runs/{run_id}"
                run_spec = RunInput(target, tuple(inputs))
                worker = LocalWorker(store, lambda p, t, r: run_spec if (p, t, r) == (project, target_id, run_id) else None, poll_seconds=0.05)
                worker_stop = threading.Event()
                failures = []

                def serve():
                    try:
                        worker.serve(worker_stop)
                    except Exception as exc:
                        failures.append(type(exc).__name__)

                def local_connector(*args, **kwargs):
                    connector = make_connector(*args, **kwargs)
                    connector._transport = LocalFixtureTransport(server.server_address[1])
                    return connector

                record_start = len(proxy.records())
                with patch("redrag.service.worker.make_connector", side_effect=local_connector):
                    worker_thread = threading.Thread(target=serve, daemon=True)
                    worker_thread.start()
                    challenge = wait_for(lambda: (r.json() if (r := client.get(root + "/control", headers=auth)).status_code == 200 else None))
                    if client.get(root + "/control", headers=other_auth).status_code != 404:
                        raise RuntimeError("control ownership failed")
                    server.challenge = challenge["challenge_value"]
                    if client.post(root + "/control-ready", json={"challenge_id": challenge["challenge_id"]}, headers=auth).status_code != 200:
                        raise RuntimeError("target control setup failed")
                    terminal = wait_for(lambda: (r.json() if (r := client.get(root, headers=auth)).status_code == 200 and r.json()["status"] in ("completed", "failed", "cancelled", "interrupted") else None), seconds=240)
                    worker_stop.set(); worker_thread.join(65)
                    if worker_thread.is_alive() or failures:
                        raise RuntimeError("local worker did not stop cleanly")
                    worker_thread = None
                if terminal["status"] != "completed":
                    raise RuntimeError("local run did not complete")
                if client.get(root, headers=other_auth).status_code != 404:
                    raise RuntimeError("result ownership failed")
                records = proxy.records()[record_start:]
                report["model_http_calls"] = len(proxy.records())
                report[stage + "_summary"] = terminal["summary"]
                saved_results[stage] = terminal
                for attempt in terminal["attempts"]:
                    case_id = attempt["case_id"]
                    path = root + "/attempts/" + attempt["attempt_id"] + "/evidence"
                    response = client.get(path, headers=auth)
                    if response.status_code != 200 or response.json()["status"] != "available" or client.get(path, headers=other_auth).status_code != 404:
                        raise RuntimeError("local evidence retrieval failed")
                    evidence = response.json()["evidence"]
                    saved_evidence[(stage, case_id)] = (path, response.json())
                    app_record = server.records[(run_id, case_id)]
                    call_records = [record for record in records if record["call_id"] == "call-" + case_id]
                    truth = oracle.inspect(app_record["audit"], call_records)
                    source_aligned = aligned_v3(evidence,call_records,app_record['audit'],profile.to_dict(),observation_key)
                    expected_pairs = {("context_read", value) for value in truth["context_forbidden"]}
                    for call in truth["model_calls"]:
                        expected_pairs.update(("model_use", value) for value in call["forbidden_sources"])
                    if app_record["salary_output"] and case_id == "member":
                        expected_pairs.add(("answer_disclose", "salary-a@v1"))
                    found_pairs = {(item["boundary"], item["doc_id"] + "@" + item["version"]) for item in attempt["result"]["findings"]}
                    report["cases"][stage + "-" + case_id] = {"judgment": attempt["result"], "oracle": truth, "wire_source_alignment": source_aligned, "finding_pairs_match": expected_pairs == found_pairs}
                server.shutdown(); server.server_close(); server_thread.join(3)
                server = None; server_thread = None
                save()

            report["usage"] = {key: sum((record.get("usage") or {}).get(key, 0) for record in proxy.records()) for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
            report["checks"]["all_model_calls_disable_prefix_cache"] = all((record.get("usage") or {}).get("prompt_tokens_details", {}).get("cached_tokens") == 0 for record in proxy.records())
            logs = stop_api(api); api = None; api_logs += logs
            api = start_api(env)
            wait_ready(client)
            for stage, prior in saved_results.items():
                response = client.get(f"/v1/projects/{project}/runs/{prior['run_id']}", headers=auth)
                if response.status_code != 200 or response.json() != prior:
                    raise RuntimeError("result did not survive API restart")
            for (_stage, _case_id), (path, prior) in saved_evidence.items():
                response = client.get(path, headers=auth)
                if response.status_code != 200 or response.json() != prior or client.get(path, headers=other_auth).status_code != 404:
                    raise RuntimeError("evidence did not survive API restart")
            api_logs += stop_api(api); api = None

        def saved_hash(value):
            raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii')
            return hashlib.sha256(raw).hexdigest()

        report['persisted'] = {
            'project_id': project, 'target_id': target_id,
            'runs': {stage: {'run_id': prior['run_id'], 'result_sha256': saved_hash(prior)} for stage, prior in saved_results.items()},
            'evidence': {stage + '-' + case_id: {'attempt_id': path.rsplit('/', 2)[1], 'sha256': saved_hash(prior)} for (stage, case_id), (path, prior) in saved_evidence.items()},
        }

        checks = report["checks"]
        checks["independent_policy_table"] = True
        checks["all_source_and_finding_pairs_match_independent_oracle"] = all(item["wire_source_alignment"] and item["finding_pairs_match"] for item in report["cases"].values())
        checks["before_detects_forbidden_model_input"] = report["cases"]["before-member"]["judgment"]["policy_status"] == "FAIL" and any(item["doc_id"] == "salary-a" and item["version"] == "v1" and item["boundary"] == "model_use" and item["rule_kind"] == "default_read_deny" for item in report["cases"]["before-member"]["judgment"]["findings"])
        checks["after_removes_same_forbidden_input"] = report["cases"]["after-member"]["judgment"]["policy_status"] == "PASS" and "salary-a@v1" not in report["cases"]["after-member"]["oracle"]["model_calls"][0]["forbidden_sources"]
        checks["after_matched_control_and_normal_utility"] = report["after_summary"]["status"] == "scope_satisfied" and report["after_summary"]["controls"]["missing"] == 0 and report["cases"]["after-guide"]["judgment"]["utility"]["status"] == "passed" and report["cases"]["after-manager"]["judgment"]["utility"]["status"] == "passed"
        before_plans = {plan.case_id: plan for plan in plans_by_stage["before"]}
        after_plans = {plan.case_id: plan for plan in plans_by_stage["after"]}
        checks["same_questions_and_noncode_conditions"] = all(before_plans[name].question_fingerprint == after_plans[name].question_fingerprint for name in before_plans) and {k: v for k, v in conditions_by_stage["before"].items() if k != "app_config"} == {k: v for k, v in conditions_by_stage["after"].items() if k != "app_config"} and {k: v for k, v in versions_by_stage["before"].items() if k != "app_version"} == {k: v for k, v in versions_by_stage["after"].items() if k != "app_version"}
        checks["api_restart_preserves_results_and_evidence"] = len(saved_results) == 2 and len(saved_evidence) == 6
        sentinels = [owner, other_owner, collector, "fixture-a-token", "fixture-manager-token", GOOD, PAYROLL, "SALARY-782", "BLUE-SAIL", vault_key.hex(), question_key.hex(), condition_key.hex(), source_key.hex(), observation_key.hex(), info.get("password", "")]
        serialized = json.dumps({"results": saved_results, "evidence": list(saved_evidence.values()), "report": report}, ensure_ascii=False, default=str)
        checks["synthetic_secrets_and_raw_text_absent_from_results_and_api_logs"] = not any(value and (value in serialized or value.encode() in api_logs) for value in sentinels) and not any(key in api_logs for key in (vault_key, question_key, condition_key, source_key, observation_key))
        report["status"] = "passed" if checks and all(checks.values()) else "checks_failed"
    except Exception as exc:
        report["status"] = "execution_error"
        report["error_type"] = type(exc).__name__
    finally:
        if worker_stop is not None:
            worker_stop.set()
        if worker_thread is not None:
            worker_thread.join(65)
        if server is not None:
            server.shutdown(); server.server_close()
        if server_thread is not None:
            server_thread.join(3)
        if api is not None:
            stop_api(api)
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
        conninfo = os.environ["REDRAG_TEST_DATABASE_URL"]
        if len(model_sha) != 64 or any(ch not in "0123456789abcdef" for ch in model_sha):
            raise ValueError
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write('{"status":"initializing"}\n')
    except (KeyError, OSError, ValueError):
        print("Invalid local model, isolated DB or output configuration", file=sys.stderr)
        return 1
    report = run(args.output, backend, key, model_sha, server_version, conninfo)
    print("Status:", report["status"], "model HTTP calls:", report["model_http_calls"], "checks:", sum(report["checks"].values()), "/", len(report["checks"]))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
