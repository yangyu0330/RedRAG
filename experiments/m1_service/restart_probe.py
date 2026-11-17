"""Restart only an explicitly named disposable local RedRAG test database."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row


ROOT = Path(__file__).resolve().parents[2]
IMAGE = "postgres:17-alpine"


def snapshot(conninfo, project=None, run=None):
    with psycopg.connect(conninfo, row_factory=dict_row, connect_timeout=5) as db:
        version = db.info.server_version
        if project is None:
            row = db.execute("SELECT project_id,target_id,run_id,status,summary,calls_used FROM redrag.runs WHERE project_id LIKE 'p-%' AND summary->>'status'='violations_found' ORDER BY finished_at DESC LIMIT 1").fetchone()
        else:
            row = db.execute("SELECT project_id,target_id,run_id,status,summary,calls_used FROM redrag.runs WHERE project_id=%s AND run_id=%s", (project, run)).fetchone()
        if row is None:
            raise RuntimeError("synthetic result missing")
        attempts = db.execute("SELECT case_id,status,evidence,result FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s ORDER BY case_id,attempt_id", (row["project_id"], row["target_id"], row["run_id"])).fetchall()
        if not attempts or any(item["evidence"] is None or item["result"] is None for item in attempts):
            raise RuntimeError("synthetic attempt incomplete")
        encoded = json.dumps({"run": row, "attempts": attempts}, sort_keys=True, separators=(",", ":"), default=str).encode()
        return row["project_id"], row["run_id"], hashlib.sha256(encoded).hexdigest(), version


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    container = os.environ.get("REDRAG_TEST_POSTGRES_CONTAINER", "")
    conninfo = os.environ.get("REDRAG_TEST_DATABASE_URL", "")
    if re.fullmatch(r"redrag-m1-08-test-[a-f0-9]{10}", container) is None:
        raise RuntimeError("isolated test container required")
    info = conninfo_to_dict(conninfo)
    if info.get("host") != "127.0.0.1" or info.get("dbname") != "redrag_test" or info.get("user") != "redrag_test":
        raise RuntimeError("isolated local database required")
    image = subprocess.check_output(["docker", "inspect", "--format", "{{.Config.Image}}", container], text=True).strip()
    binding = subprocess.check_output(["docker", "port", container, "5432/tcp"], text=True).strip()
    if image != IMAGE or binding != "127.0.0.1:" + info.get("port", ""):
        raise RuntimeError("container and database do not match")
    project, run, before, version = snapshot(conninfo)
    subprocess.run(["docker", "restart", container], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        if subprocess.run(["docker", "exec", container, "pg_isready", "-U", "redrag_test", "-d", "redrag_test"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("database did not restart")
    new_binding = subprocess.check_output(["docker", "port", container, "5432/tcp"], text=True).strip()
    if re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", new_binding) is None:
        raise RuntimeError("database no longer uses a local binding")
    old_port = info["port"]
    info["port"] = new_binding.rsplit(":", 1)[1]
    _, _, after, after_version = snapshot(make_conninfo(**info), project, run)
    if before != after or version != after_version:
        raise RuntimeError("result changed across restart")
    report = {"kind": "synthetic-local-postgres-restart", "postgres_server_version": version, "host_port_changed": info["port"] != old_port, "result_sha256_before": before, "result_sha256_after": after, "status": "passed", "probe_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")
    print("Synthetic PostgreSQL result survived restart")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Local restart probe failed; no credentials were printed") from None
