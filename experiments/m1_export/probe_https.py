"""Send one synthetic evidence fixture to a public HTTP status endpoint.

The bearer value is newly generated and disposable, not a user credential. The
probe does not demonstrate an authenticated RedRAG service or durable storage.
"""

import argparse
import hashlib
import json
from pathlib import Path
import secrets
import sys
import time

from redrag.core.evidence import VERSION_KEYS
from redrag.observer.export import EvidenceExporter, ExportError, ExportPolicy
from redrag.observer.https_sink import EvidenceHttpsSink


ROOT = Path(__file__).resolve().parents[2]
ENDPOINT = "https://httpbin.org/status/204"


def run(output: Path) -> dict:
    started = time.monotonic()
    evidence = json.loads((ROOT / "tests/fixtures/v2/evidence.json").read_text(encoding="utf-8"))
    token = secrets.token_urlsafe(32)
    policy = ExportPolicy(
        trusted_scope=dict(evidence["scope"]), trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"},
        trusted_versions={key: evidence[key] for key in VERSION_KEYS}, registered_sources={("private:salary", "v1", "chunk-1")},
        registered_calls={"call-1"}, registered_key_versions={"synthetic-1"}, forbidden_values=(token, "synthetic-probe-secret"),
    )
    paths = ("experiments/m1_export/probe_https.py", "tests/fixtures/v2/evidence.json", "src/redrag/observer/export.py", "src/redrag/observer/https_sink.py", "src/redrag/connector/transport.py", "src/redrag/core/evidence.py", "src/redrag/core/schemas/v2/evidence.schema.json", "uv.lock")
    report = {"kind": "synthetic-evidence-public-https", "endpoint": ENDPOINT, "status": "running", "http_status": None, "source_sha256": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths}}
    try:
        sink = EvidenceHttpsSink(ENDPOINT, token, policy, permitted_origin="https://httpbin.org")
        result = EvidenceExporter(policy, sink).export(evidence)
        report["http_status"] = sink.last_status
        report["status"] = "passed" if result == "handed_to_sink" and sink.last_status == 204 else "unexpected_response"
    except ExportError as exc:
        report["status"] = "failed"
        report["error_code"] = exc.code
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write('{"status":"initializing"}\n')
    except OSError:
        print("Cannot create new synthetic result file", file=sys.stderr)
        return 1
    result = run(args.output)
    print("Status:", result["status"], "HTTP status:", result["http_status"])
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
