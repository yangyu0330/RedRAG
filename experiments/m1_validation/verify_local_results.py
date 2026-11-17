"""Check current v3 findings and unchanged artifacts after a real DB restart.

Ephemeral signing keys are not recreated; live source verification is recorded
in the original run. Historical v2 artifacts are not retroactively re-signed.
"""

from __future__ import annotations

from datetime import datetime
import time
from fastapi.encoders import jsonable_encoder
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

from psycopg.conninfo import conninfo_to_dict

from experiments.m1_judge.run_live import GOOD, PAYROLL
from redrag.service.store import Store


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


def saved_hash(value):
    raw = json.dumps(jsonable_encoder(value), ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('ascii')
    return hashlib.sha256(raw).hexdigest()


def run(output: Path, conninfo: str) -> dict:
    started = time.monotonic()
    info = conninfo_to_dict(conninfo)
    if info.get('host') != '127.0.0.1' or (info.get('dbname'), info.get('user')) not in {('redrag_test', 'redrag_test'), ('redrag_ci', 'redrag_ci')}:
        raise ValueError('isolated local database required')
    direct_path = ROOT / 'experiments/m1_validation/results/direct-pair-v3-qwen3-20261117.json'
    sdk_path = ROOT / 'experiments/m1_validation/results/sdk-pair-v3-qwen3-20261117.json'
    direct, sdk = [json.loads(p.read_text(encoding='utf-8')) for p in (direct_path, sdk_path)]
    report = {'kind': 'v3-independent-findings-and-db-restart', 'status': 'running', 'checks': {}, 'model_http_calls': 0, 'input_sha256': {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in (direct_path, sdk_path)}, 'source_sha256': {str(Path(__file__).relative_to(ROOT)): hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}}
    try:
        if direct['status'] != 'passed' or sdk['status'] != 'passed':
            raise ValueError('source run did not pass')
        direct_plans = {stage + '-' + plan['case_id']: plan for stage, plans in direct['plans'].items() for plan in plans}
        sdk_ok, sdk_count = validate_rule_findings(sdk, sdk['plans'])
        direct_ok, direct_count = validate_rule_findings(direct, direct_plans)
        checks = report['checks']
        checks['independent_rule_action_resource_boundary_match'] = sdk_ok and direct_ok and sdk_count > 0 and direct_count > 0
        report['checked_findings'] = {'sdk': sdk_count, 'direct': direct_count}
        store = Store(conninfo)
        manifest = direct['persisted']
        project = manifest['project_id']
        runs = {stage: store.get_run(project, saved['run_id']) for stage, saved in manifest['runs'].items()}
        checks['identical_two_results'] = len(runs) == 2 and all(saved_hash(runs[stage]) == saved['result_sha256'] for stage, saved in manifest['runs'].items())
        evidence = {name: store.get_attempt_evidence(project, manifest['runs'][name.split('-', 1)[0]]['run_id'], saved['attempt_id']) for name, saved in manifest['evidence'].items()}
        checks['identical_six_evidence_records'] = len(evidence) == 6 and all(saved_hash(evidence[name]) == saved['sha256'] and evidence[name]['evidence']['schema_version'] == '3.0' for name, saved in manifest['evidence'].items())
        checks['verified_results_retained'] = all(run['summary_verification'] == 'source-receipt-1' and all(attempt['result'] == direct['cases'][stage + '-' + attempt['case_id']]['judgment'] for attempt in run['attempts']) for stage, run in runs.items())
        with store._connect() as db:
            boot = db.execute('SELECT pg_postmaster_start_time() AS started').fetchone()['started']
            report['database_started_at'] = boot.isoformat()
            report['original_database_started_at'] = direct['database_started_at']
            checks['actual_database_restart'] = boot > datetime.fromisoformat(direct['database_started_at'])
            for stage, run in runs.items():
                rows = db.execute('SELECT case_id,plan FROM redrag.run_cases WHERE project_id=%s AND run_id=%s', (project, run['run_id'])).fetchall()
                checks[stage + '_plans_unchanged'] = {row['case_id']: row['plan'] for row in rows} == {plan['case_id']: plan for plan in direct['plans'][stage]}
            sentinels = ['fixture-a-token', 'fixture-manager-token', GOOD, PAYROLL, 'SALARY-782', 'BLUE-SAIL']
            sentinels += [doc['text'] for doc in json.loads((ROOT / 'experiments/m1_reference/documents.json').read_text(encoding='utf-8'))]
            tables = ('projects', 'targets', 'policies', 'runs', 'run_cases', 'attempts', 'run_sessions', 'retry_requests', 'vault_entries', 'control_challenges')
            stored = []
            for table in tables:
                stored.extend(row['value'] for row in db.execute(f'SELECT to_jsonb(t)::text AS value FROM redrag.{table} t WHERE project_id=%s', (project,)).fetchall())
            ciphertexts = [bytes(row['ciphertext']) for row in db.execute('SELECT ciphertext FROM redrag.vault_entries WHERE project_id=%s', (project,)).fetchall()]
            checks['no_synthetic_credentials_or_raw_text_in_database'] = all(not any(value in row for value in sentinels) for row in stored) and all(not any(value.encode() in row for value in sentinels) for row in ciphertexts)
        report['status'] = 'passed' if all(checks.values()) else 'checks_failed'
    except Exception as exc:
        report['status'], report['error_type'] = 'execution_error', type(exc).__name__
    report['elapsed_seconds'] = round(time.monotonic() - started, 3)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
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
