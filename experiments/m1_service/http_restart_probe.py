"""Exercise a real loopback API process using only synthetic test resources."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx
from psycopg.conninfo import conninfo_to_dict


ROOT = Path(__file__).resolve().parents[2]


def wait_ready(client: httpx.Client) -> None:
    for _ in range(60):
        try:
            if client.get("/health").status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError("local API did not start")


def start_api(env: dict) -> subprocess.Popen:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    return subprocess.Popen([sys.executable, "-m", "experiments.m1_service.local_api"], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)


def stop_api(process: subprocess.Popen) -> bytes:
    if process.poll() is None:
        process.terminate()
    try:
        stdout, stderr = process.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate(timeout=5)
    return stdout + stderr


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    conninfo = os.environ.get("REDRAG_TEST_DATABASE_URL", "")
    info = conninfo_to_dict(conninfo)
    if info.get("host") != "127.0.0.1" or info.get("dbname") != "redrag_test" or info.get("user") != "redrag_test":
        raise RuntimeError("isolated local database required")
    sys.path.insert(0, str(ROOT / "tests"))
    from test_service_postgres import ServicePostgresTests

    ServicePostgresTests.setUpClass()
    fixture = ServicePostgresTests("test_synthetic_target_connector_export_and_independent_judge_share_issued_scope")
    fixture.setUp()
    processes = []
    logs = b""
    try:
        fixture.test_synthetic_target_connector_export_and_independent_judge_share_issued_scope()
        if fixture.worker is not None:
            fixture.worker.__exit__(None, None, None)
            fixture.worker = None
        project, run_id = fixture.project, fixture.runs[-1]
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        env = dict(os.environ)
        env["REDRAG_TEST_API_PORT"] = str(port)
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=3, follow_redirects=False, trust_env=False, headers={"Connection": "close"}) as client:
            first = start_api(env); processes.append(first)
            wait_ready(client)
            path = f"/v1/projects/{project}/runs/{run_id}"
            authorized = {"Authorization": "Bearer " + fixture.owner}
            other = {"Authorization": "Bearer " + fixture.other_owner}
            before = client.get(path, headers=authorized)
            if before.status_code != 200 or before.json()["summary"]["status"] != "violations_found" or client.get(path, headers=other).status_code != 404:
                raise RuntimeError("local API authorization or result failed")
            sentinels = [fixture.owner, fixture.other_owner, fixture.collector, "synthetic-token-a", "synthetic question", "SYNTHETIC-TARGET-RESPONSE-418207", info.get("password", "")]
            if any(value and value in before.text for value in sentinels):
                raise RuntimeError("synthetic sentinel appeared in API result")
            before_hash = hashlib.sha256(json.dumps(before.json(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            logs += stop_api(first); processes.remove(first)
            second = start_api(env); processes.append(second)
            wait_ready(client)
            after = client.get(path, headers=authorized)
            if after.status_code != 200 or client.get(path, headers=other).status_code != 404:
                raise RuntimeError("local API restart authorization failed")
            after_hash = hashlib.sha256(json.dumps(after.json(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            logs += stop_api(second); processes.remove(second)
        if before_hash != after_hash or any(value and value.encode() in logs for value in sentinels):
            raise RuntimeError("result changed or synthetic sentinel appeared in logs")
        files = ["experiments/m1_service/local_api.py", "experiments/m1_service/http_restart_probe.py", "tests/test_service_postgres.py", "src/redrag/service/api.py", "src/redrag/service/store.py", "src/redrag/service/runner.py", "src/redrag/connector/client.py", "uv.lock"]
        report = {"kind": "synthetic-local-api-process-restart", "status": "passed", "http_transport": "loopback-only", "authenticated_read": "passed", "cross_project_read": "rejected", "result_sha256_before": before_hash, "result_sha256_after": after_hash, "synthetic_log_sentinels_absent": True, "source_sha256": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in files}}
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2)
            handle.write("\n")
        print("Synthetic authenticated local API result survived process restart")
    finally:
        for process in processes:
            stop_api(process)
        fixture.tearDown()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Local API restart probe failed; no credentials were printed") from None
