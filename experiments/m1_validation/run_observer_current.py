"""Repeat the current observer's synthetic model cases and save a minimal report."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

from experiments.m1_observer.run_live import execute
from experiments.m1_reference.proxy import validate_loopback_base


ROOT = Path(__file__).resolve().parents[2]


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
        local_dir = ROOT / ".cache/redrag-m1-10-observer"
        local_dir.mkdir(parents=True, exist_ok=True)
        raw_path = local_dir / (uuid4().hex + ".synthetic.json")
        with raw_path.open("x", encoding="utf-8") as handle:
            handle.write('{"status":"initializing"}\n')
    except (KeyError, OSError, ValueError):
        print("Invalid local model or output configuration", file=sys.stderr)
        return 1
    raw = execute(raw_path, backend, key, model_sha, server_version)
    report = {name: raw.get(name) for name in ("kind", "status", "model_sha256", "server_version", "python", "versions", "source_sha256", "checks", "model_http_calls", "usage", "elapsed_seconds", "error_type") if name in raw}
    report["kind"] = "synthetic-current-observer-minimal-report"
    report["source_sha256"]["experiments/m1_validation/run_observer_current.py"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    report["local_synthetic_raw_sha256"] = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    report["case_names"] = sorted(raw.get("cases", {}))
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Status:", report["status"], "model HTTP calls:", report["model_http_calls"], "checks:", sum(report["checks"].values()), "/", len(report["checks"]))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
