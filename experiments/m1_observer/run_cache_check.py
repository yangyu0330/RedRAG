"""Actual-model regression for a cache hit followed by an untracked model call."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import time

from langchain_core.messages import HumanMessage
from pydantic import SecretStr

from experiments.m1_observer.run_live import ROOT, session
from experiments.m1_reference.app import FixtureChatModel, ReferenceApp
from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy, validate_loopback_base
from redrag.observer.langchain import LangChainObservation


QUESTION = "guide code: output only the active guide code. /no_think"


def run(output, backend, backend_key, model_sha):
    started = time.monotonic()
    key = secrets.token_bytes(32)
    paths = ("experiments/m1_observer/run_cache_check.py", "experiments/m1_observer/run_live.py", "experiments/m1_reference/app.py", "experiments/m1_reference/oracle.py", "experiments/m1_reference/proxy.py", "src/redrag/observer/evidence.py", "src/redrag/observer/langchain.py", "uv.lock")
    report = {"kind": "synthetic-cache-untracked-real-model", "status": "running", "model_sha256": model_sha, "source_sha256": {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in paths}, "cases": {}, "checks": {}, "model_http_calls": 0}
    observation = None

    def save():
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    try:
        with WireProxy(backend, backend_key) as proxy:
            app = ReferenceApp(FixtureChatModel(proxy_url=proxy.url, proxy_key=SecretStr(proxy.key)))
            observation = LangChainObservation()
            oracle = FixtureOracle()
            for name in ("primer", "cache-only", "cache-plus-untracked"):
                before = len(proxy.records())
                item = {}
                report["cases"][name] = item
                try:
                    evidence = session(name, key, cache=True)
                    with observation.request(evidence) as request:
                        item["result"] = app.ask("fixture-a-token", QUESTION, case_id=name, observer=request, use_cache=True)
                        if name == "cache-plus-untracked":
                            app.model.invoke([HumanMessage(content="Synthetic untracked call: reply OK. /no_think")], call_id="untracked")
                        item["evidence"] = request.finish(pipeline_completed=True)
                    item["requests"] = proxy.records()[before:]
                    item["oracle"] = oracle.inspect(item["result"]["audit"], item["requests"])
                except Exception as exc:
                    item["status"] = "execution_error"
                    item["error_type"] = type(exc).__name__
                    item["requests"] = proxy.records()[before:]
                    raise
                finally:
                    report["model_http_calls"] = len(proxy.records())
                    save()
            primer, cached, hidden = (report["cases"][name] for name in ("primer", "cache-only", "cache-plus-untracked"))
            report["checks"] = {
                "primer_has_one_model_call": len(primer["requests"]) == 1 and primer["evidence"]["coverage"]["model_use"]["status"] == "complete",
                "cache_only_has_no_call": cached["result"]["cache_hit"] and not cached["requests"] and cached["evidence"]["coverage"]["model_use"]["status"] == "not_executed",
                "untracked_call_reached_provider": hidden["result"]["cache_hit"] and len(hidden["requests"]) == 1 and hidden["requests"][0]["status"] == 200,
                "untracked_call_is_missing_not_skipped": hidden["evidence"]["coverage"]["model_use"]["status"] == "missing" and hidden["evidence"]["coverage"]["retrieval_candidates"]["status"] == "missing",
                "no_prefix_cache_reuse": all((record.get("usage") or {}).get("prompt_tokens_details", {}).get("cached_tokens") == 0 for item in report["cases"].values() for record in item["requests"]),
            }
            report["usage"] = {name: sum((record.get("usage") or {}).get(name, 0) for item in report["cases"].values() for record in item["requests"]) for name in ("prompt_tokens", "completion_tokens", "total_tokens")}
            report["status"] = "passed" if all(report["checks"].values()) else "checks_failed"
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
        backend_key = Path(os.environ["M1_LOCAL_MODEL_KEY_FILE"]).read_text(encoding="utf-8").strip()
        model_sha = os.environ["M1_LOCAL_MODEL_SHA256"]
        if len(model_sha) != 64 or any(ch not in "0123456789abcdef" for ch in model_sha):
            raise ValueError
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as file:
            file.write('{"status":"initializing"}\n')
    except (KeyError, OSError, ValueError):
        print("Invalid local model configuration or output path", file=sys.stderr)
        return 1
    report = run(args.output, backend, backend_key, model_sha)
    print("Status:", report["status"], "model HTTP calls:", report["model_http_calls"], "checks:", sum(report["checks"].values()), "/", len(report["checks"]))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
