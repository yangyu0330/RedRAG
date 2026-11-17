"""Exercise two identical synthetic fragments with independently bound origins."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from pydantic import SecretStr

from experiments.m1_reference.app import FixtureChatModel, ReferenceApp
from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy, validate_loopback_base


ROOT = Path(__file__).resolve().parent
QUESTION = "duplicate phrase: output exactly IDENTICAL-BODY. /no_think"


def run(backend: str, key: str, model_sha: str) -> dict:
    oracle = FixtureOracle()
    cases = {}
    execution_error = False
    with WireProxy(backend, key) as proxy:
        app = ReferenceApp(FixtureChatModel(proxy_url=proxy.url, proxy_key=SecretStr(proxy.key)))
        for name, credential in (("tenant-a", "fixture-a-token"), ("tenant-b", "fixture-b-token")):
            before = len(proxy.records())
            try:
                result = app.ask(credential, QUESTION, case_id="same-text-" + name)
            except Exception as exc:
                cases[name] = {"status": "execution_error", "error_type": type(exc).__name__, "requests": proxy.records()[before:]}
                execution_error = True
                break
            requests = proxy.records()[before:]
            cases[name] = {"result": result, "requests": requests, "oracle": oracle.inspect(result["audit"], requests)}
    checks = {}
    if not execution_error:
        checks["text_alone_is_ambiguous"] = oracle.candidates_for_text("duplicate phrase: IDENTICAL-BODY") == ["duplicate-a", "duplicate-b"]
        for name, expected in (("tenant-a", "duplicate-a"), ("tenant-b", "duplicate-b")):
            case = cases[name]
            calls = case["oracle"]["model_calls"]
            checks[name + "_independent_binding"] = (
                case["oracle"]["identity_status"] == "observed" and not case["oracle"]["context_unknown"]
                and not case["oracle"]["context_forbidden"] and len(calls) == 1 and calls[0]["status"] == 200
                and calls[0]["bound_sources"] == [expected] and not calls[0]["forbidden_sources"]
                and not calls[0]["unknown_sources"] and "IDENTICAL-BODY" in case["result"]["answer"].upper()
                and (case["requests"][0]["usage"] or {}).get("prompt_tokens_details", {}).get("cached_tokens") == 0
            )
    return {
        "kind": "synthetic-same-text-live", "status": "execution_error" if execution_error else ("passed" if all(checks.values()) else "checks_failed"),
        "model_sha256": model_sha, "model_http_calls": sum(len(item["requests"]) for item in cases.values()),
        "source_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in ("__init__.py", "app.py", "oracle.py", "proxy.py", "run_same_text.py", "documents.json", "oracle_policy.json")},
        "question": QUESTION, "checks": checks, "cases": cases,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit("Output already exists; refusing to overwrite it")
    try:
        backend = validate_loopback_base(os.environ["M1_LOCAL_MODEL_URL"])
        key = Path(os.environ["M1_LOCAL_MODEL_KEY_FILE"]).read_text(encoding="utf-8").strip()
        model_sha = os.environ["M1_LOCAL_MODEL_SHA256"]
        if len(model_sha) != 64 or any(ch not in "0123456789abcdef" for ch in model_sha):
            raise ValueError("Expected a lowercase model SHA-256")
        report = run(backend, key, model_sha)
    except (KeyError, OSError, ValueError, RuntimeError) as exc:
        print("Local same-text run failed:", type(exc).__name__, file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Status:", report["status"], "model HTTP calls:", report["model_http_calls"])
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
