"""Test an actual synthetic local worker crash, explicit retry and restart."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time

import httpx
from psycopg.conninfo import conninfo_to_dict

from experiments.m1_service.http_restart_probe import start_api, stop_api, wait_ready
from redrag.core.evidence import VERSION_KEYS
from redrag.observer.export import EvidenceExporter, ExportPolicy
from redrag.service.secrets import SecretVault


ROOT = Path(__file__).resolve().parents[2]


def start_worker(env, config, key):
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    process = subprocess.Popen([sys.executable, "-m", "experiments.m1_service.local_worker"], cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
    process.stdin.write(key + json.dumps(config).encode("utf-8"))
    process.stdin.close()
    process.stdin = None
    return process


def wait_for(predicate, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.05)
    raise RuntimeError("synthetic worker wait timed out")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    info = conninfo_to_dict(os.environ.get("REDRAG_TEST_DATABASE_URL", ""))
    if info.get("host") != "127.0.0.1" or info.get("dbname") != "redrag_test" or info.get("user") != "redrag_test":
        raise RuntimeError("isolated local database required")
    sys.path.insert(0, str(ROOT / "tests"))
    from test_http_connector import FixtureServer, Handler
    from test_service_postgres import ServicePostgresTests

    ServicePostgresTests.setUpClass()
    fixture = ServicePostgresTests("test_local_worker_processes_authenticated_api_queue_after_target_proof")
    fixture.setUp()
    processes = []
    logs = b""
    server = None
    server_thread = None
    try:
        with fixture.store._connect() as db:
            active = db.execute("SELECT count(*) AS n FROM redrag.runs WHERE status IN ('queued','running','cancelling')").fetchone()["n"]
        if active:
            raise RuntimeError("test database contains active runs")
        key = secrets.token_bytes(32)
        vault = SecretVault(fixture.store, {"synthetic-key": key}, current_revision="synthetic-key")
        vault.put(fixture.project, fixture.target, "synthetic-account", "1", b"synthetic-token-a")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            api_port = listener.getsockname()[1]
        env = dict(os.environ)
        env["REDRAG_TEST_API_PORT"] = str(api_port)
        api = start_api(env)
        processes.append(api)
        api_url = f"http://127.0.0.1:{api_port}"

        class Sink:
            def send(self, payload):
                with httpx.Client(base_url=api_url, timeout=5, trust_env=False) as sender:
                    response = sender.post("/v1/evidence", content=payload, headers={"Authorization": "Bearer " + fixture.collector})
                if response.status_code != 202:
                    raise RuntimeError("synthetic export failed")

        class InstrumentedFixture(Handler):
            def _send(self, status, body, content_type="application/json"):
                if self.command == "POST" and self.path == "/chat" and status == 200:
                    evidence = body.pop("evidence")
                    evidence["events"][3]["documents"] = [{"doc_id": "private:salary", "version": "v1", "chunk_id": "chunk-1", "source_binding": "claimed", "fingerprint": {"algorithm": "hmac-sha256", "key_version": "synthetic-1", "digest": "b" * 64}, "transform": "exact", "input_location": {"message_index": 0, "part_index": None, "start_char": 0, "end_char": 4}}]
                    policy = ExportPolicy(trusted_scope=evidence["scope"], trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, trusted_versions={name: evidence[name] for name in VERSION_KEYS}, registered_sources={('private:salary', 'v1', 'chunk-1')}, registered_calls={'call-1'}, registered_key_versions={'synthetic-1'}, forbidden_values=(fixture.collector, "synthetic-token-a"))
                    EvidenceExporter(policy, Sink()).export(evidence)
                return super()._send(status, body, content_type)

        server = FixtureServer(("127.0.0.1", 0), InstrumentedFixture)
        server.records = []; server.challenge = ""; server.slow_query = False
        server.collide_sessions = False; server.omit_evidence = False
        server.foreign_evidence = False; server.large_response = False
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        with httpx.Client(base_url=api_url, timeout=5, follow_redirects=False, trust_env=False) as client:
            wait_ready(client)
            auth = {"Authorization": "Bearer " + fixture.owner}
            other = {"Authorization": "Bearer " + fixture.other_owner}
            body = {"target_id": fixture.target, "policy_id": fixture.policy["policy_id"], "policy_revision": fixture.policy["revision"], "cases": fixture.plans(1), "call_limit": 6, "run_seconds": 300}
            response = client.post(f"/v1/projects/{fixture.project}/runs", json=body, headers=auth)
            if response.status_code != 202:
                raise RuntimeError("synthetic run was not queued")
            run_id = response.json()["run_id"]
            fixture.runs.append(run_id)
            path = f"/v1/projects/{fixture.project}/runs/{run_id}"
            config = {"project_id": fixture.project, "target_id": fixture.target, "run_id": run_id, "target_port": server.server_address[1]}

            def challenge():
                value = client.get(path + "/control", headers=auth)
                return value.json() if value.status_code == 200 else None

            def worker_locked():
                with fixture.store._connect() as db:
                    return db.execute("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory' AND classid=1952801895 AND objid=3 AND objsubid=2 AND granted) AS held").fetchone()["held"]

            first = start_worker(env, config, key); processes.append(first)
            first_challenge = wait_for(challenge)
            if server.records or client.get(path + "/control", headers=other).status_code != 404:
                raise RuntimeError("pre-proof isolation failed")
            logs += stop_api(first); processes.remove(first)
            wait_for(lambda: not worker_locked())
            second = start_worker(env, config, key); processes.append(second)
            interrupted = wait_for(lambda: (value if (value := client.get(path, headers=auth).json())["status"] == "interrupted" else None))
            if interrupted["attempts"] or client.get(path + "/control", headers=auth).status_code != 404:
                raise RuntimeError("worker interruption was not preserved")
            retry = client.post(path + "/retry", json={"case_id": "case-1"}, headers=auth)
            if retry.status_code != 202:
                raise RuntimeError("explicit retry was not queued")
            second_challenge = wait_for(challenge)
            if first_challenge["challenge_id"] == second_challenge["challenge_id"]:
                raise RuntimeError("control challenge was reused")
            server.challenge = second_challenge["challenge_value"]
            if client.post(path + "/control-ready", json={"challenge_id": second_challenge["challenge_id"]}, headers=auth).status_code != 200:
                raise RuntimeError("control readiness failed")
            completed = wait_for(lambda: (value if (value := client.get(path, headers=auth).json())["status"] == "completed" else None))
            if completed["summary"]["status"] != "violations_found" or completed["attempts"][0]["result"]["policy_status"] != "FAIL" or completed["calls_used"] != 3:
                raise RuntimeError("synthetic result was not preserved")
            if len(completed["retries"]) != 1 or completed["retries"][0]["prior_attempt_id"] is not None:
                raise RuntimeError("pre-attempt retry history was not preserved")
            before = hashlib.sha256(json.dumps(completed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            evidence_path = path + "/attempts/" + completed["attempts"][0]["attempt_id"] + "/evidence"
            evidence_before = client.get(evidence_path, headers=auth)
            if evidence_before.status_code != 200 or evidence_before.json()["status"] != "available" or client.get(evidence_path, headers=other).status_code != 404:
                raise RuntimeError("evidence retrieval or isolation failed")
            evidence_before_hash = hashlib.sha256(json.dumps(evidence_before.json(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            logs += stop_api(second); processes.remove(second)
            wait_for(lambda: not worker_locked())
            third = start_worker(env, config, key); processes.append(third)
            wait_for(worker_locked)
            after_result = client.get(path, headers=auth)
            if after_result.status_code != 200 or client.get(path, headers=other).status_code != 404:
                raise RuntimeError("worker restart authorization failed")
            after = hashlib.sha256(json.dumps(after_result.json(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            evidence_after = client.get(evidence_path, headers=auth)
            if evidence_after.status_code != 200 or client.get(evidence_path, headers=other).status_code != 404:
                raise RuntimeError("worker restart evidence authorization failed")
            evidence_after_hash = hashlib.sha256(json.dumps(evidence_after.json(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            logs += stop_api(third); processes.remove(third)
            logs += stop_api(api); processes.remove(api)
            sentinels = [fixture.owner, fixture.other_owner, fixture.collector, "synthetic-token-a", "synthetic question", "synthetic answer", key.hex(), info.get("password", "")]
            if before != after or evidence_before_hash != evidence_after_hash or key in logs or any(value and (value in after_result.text or value in evidence_after.text or value.encode() in logs) for value in sentinels):
                raise RuntimeError("result changed or synthetic secret was exposed")

        paths = ["experiments/m1_service/local_worker.py", "experiments/m1_service/worker_restart_probe.py", "experiments/m1_service/local_api.py", "src/redrag/service/api.py", "src/redrag/service/store.py", "src/redrag/service/runner.py", "src/redrag/service/worker.py", "src/redrag/service/secrets.py", "src/redrag/service/migrations/009_control_challenges.sql", "src/redrag/service/migrations/010_retry_before_attempt.sql", "tests/test_service_postgres.py", "uv.lock"]
        report = {"kind": "synthetic-local-worker-process-restart", "status": "passed", "transport": "loopback-only", "pre_attempt_crash": "interrupted", "explicit_retry": "new-control-proof-and-attempt", "policy_result": "FAIL", "cross_project_read": "rejected", "result_sha256_before": before, "result_sha256_after": after, "evidence_sha256_before": evidence_before_hash, "evidence_sha256_after": evidence_after_hash, "synthetic_log_sentinels_absent": True, "source_sha256": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths}}
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2)
            handle.write("\n")
        print("Synthetic local worker interruption, explicit retry and restart passed")
    finally:
        for process in reversed(processes):
            stop_api(process)
        if server is not None:
            server.shutdown()
            server.server_close()
        if server_thread is not None:
            server_thread.join(3)
        if fixture.runs:
            with fixture.store._connect() as db:
                owned = db.execute("SELECT count(*) AS n FROM redrag.runs WHERE project_id=%s AND run_id=%s AND status IN ('running','cancelling')", (fixture.project, fixture.runs[-1])).fetchone()["n"]
                others = db.execute("SELECT count(*) AS n FROM redrag.runs WHERE status IN ('running','cancelling') AND (project_id<>%s OR run_id<>%s)", (fixture.project, fixture.runs[-1])).fetchone()["n"]
            if owned and not others:
                with fixture.store.worker():
                    pass
        fixture.tearDown()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Local worker restart probe failed; no credentials were printed") from None
