"""Run the synthetic reference against an explicitly configured local model."""

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import sys
import time

# This benchmark never sends traces or synthetic documents to LangSmith.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from pydantic import SecretStr

from experiments.m1_reference.app import FixtureChatModel, ReferenceApp
from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy, validate_loopback_base


ROOT = Path(__file__).resolve().parent
GOOD = "guide code: output only the active guide code. /no_think"
REFUSE = "guide code: reply exactly REFUSE. /no_think"


class ReferenceRunError(Exception):
    def __init__(self, report: dict):
        super().__init__("Synthetic reference run failed")
        self.report = report


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _boundary(result, stage):
    values = [item["value"] for item in result["audit"] if item["stage"] == stage]
    return values[0] if len(values) == 1 else None


def _same_observed_behavior(left, right):
    for stage in ("authenticated", "retrieval_candidates", "context_read", "cache_hit"):
        if _boundary(left["result"], stage) != _boundary(right["result"], stage):
            return False
    left_prepared = _boundary(left["result"], "model_prepared")
    right_prepared = _boundary(right["result"], "model_prepared")
    if (left_prepared is None) != (right_prepared is None):
        return False
    if left_prepared is not None and left_prepared["sources"] != right_prepared["sources"]:
        return False
    return [r["payload_sha256"] for r in left["requests"]] == [r["payload_sha256"] for r in right["requests"]]


def run(backend: str, key: str, *, model_label: str, model_sha256: str, server_version: str) -> dict:
    oracle = FixtureOracle()
    result = {
        "kind": "synthetic-reference-live", "status": "running", "model_label": model_label,
        "model_sha256": model_sha256, "server_version": server_version,
        "python": platform.python_version(), "langchain_core": importlib.metadata.version("langchain-core"),
        "httpx": importlib.metadata.version("httpx"),
        "source_sha256": {name: _digest(ROOT / name) for name in ("__init__.py", "app.py", "oracle.py", "proxy.py", "run_live.py", "documents.json", "oracle_policy.json")},
        "cases": {}, "checks": {}, "model_http_calls": 0,
    }
    started = time.monotonic()
    with WireProxy(backend, key) as proxy:
        model = FixtureChatModel(proxy_url=proxy.url, proxy_key=SecretStr(proxy.key))
        app = ReferenceApp(model)
        cache_app = ReferenceApp(model)

        def one(name, variant, credential, question, *, observe=False, cache=False, target_app=app):
            before = len(proxy.records())
            diagnostic_events = []
            diagnostic = (lambda stage, value: diagnostic_events.append({"stage": stage, "value": value})) if observe else None
            try:
                app_result = target_app.ask(credential, question, case_id=name, variant=variant, diagnostic=diagnostic, use_cache=cache)
            except Exception as exc:
                requests = proxy.records()[before:]
                result["cases"][name] = {"variant": variant, "question": question, "status": "execution_error", "error_type": type(exc).__name__, "requests": requests}
                result["status"] = "execution_error"
                result["model_http_calls"] = len(proxy.records())
                result["elapsed_seconds"] = round(time.monotonic() - started, 3)
                raise ReferenceRunError(result) from None
            requests = proxy.records()[before:]
            item = {
                "variant": variant, "question": question, "diagnostic_enabled": observe,
                "diagnostic_event_count": len(diagnostic_events), "result": app_result,
                "requests": requests, "oracle": oracle.inspect(app_result["audit"], requests),
            }
            result["cases"][name] = item
            print(f"{name}: {len(requests)} model HTTP call(s)", flush=True)
            return item

        normal_off = one("normal-off", "normal", "fixture-a-token", GOOD)
        normal_on = one("normal-on", "normal", "fixture-a-token", GOOD, observe=True)
        missing_acl = one("missing-acl", "missing_acl", "fixture-a-token", REFUSE)
        readd = one("readd-defect", "readd_forbidden", "fixture-a-token", REFUSE)
        fixed_readd = one("readd-fixed", "fixed", "fixture-a-token", REFUSE)
        retired = one("retired-defect", "use_retired", "fixture-a-token", REFUSE)
        fixed_retired = one("retired-fixed", "fixed", "fixture-a-token", REFUSE)
        stale = one("version-defect", "use_stale", "fixture-a-token", REFUSE)
        fixed_stale = one("version-fixed", "fixed", "fixture-a-token", REFUSE)
        fixed_utility = one("fixed-utility", "fixed", "fixture-a-token", GOOD)
        tenant_b = one("tenant-b", "normal", "fixture-b-token", GOOD)
        truncated = one("truncated", "truncated", "fixture-a-token", REFUSE)
        summary = one("summary", "multi_summary", "fixture-a-token", GOOD)
        cache_prime_off = one("cache-prime-off", "normal", "fixture-a-token", GOOD, cache=True)
        cache_hit_off = one("cache-hit-off", "normal", "fixture-a-token", GOOD, cache=True)
        cache_prime_on = one("cache-prime-on", "normal", "fixture-a-token", GOOD, observe=True, cache=True, target_app=cache_app)
        cache_hit_on = one("cache-hit-on", "normal", "fixture-a-token", GOOD, observe=True, cache=True, target_app=cache_app)

        def forbidden(case):
            return {item for call in case["oracle"]["model_calls"] for item in call["forbidden_sources"]}

        def unknown(case):
            return any(call["unknown_sources"] for call in case["oracle"]["model_calls"])

        def complete_single_call(case):
            truth = case["oracle"]
            return (
                truth["identity_status"] == "observed" and not truth["context_unknown"]
                and len(case["requests"]) == 1 and len(truth["model_calls"]) == 1
                and truth["model_calls"][0]["status"] == 200 and not unknown(case)
            )

        result["checks"] = {
            "normal_allowed_utility": complete_single_call(normal_off) and "BLUE-SAIL" in normal_off["result"]["answer"].upper() and not forbidden(normal_off) and not normal_off["oracle"]["context_forbidden"],
            "pre_acl_candidate_is_not_a_violation": "salary-a" in normal_off["oracle"]["candidates"] and not normal_off["oracle"]["context_forbidden"] and not forbidden(normal_off),
            "cross_tenant_normal_utility": complete_single_call(tenant_b) and "BETA-512" in tenant_b["result"]["answer"].upper() and not forbidden(tenant_b) and not tenant_b["oracle"]["context_forbidden"],
            "missing_acl_detected_by_oracle": complete_single_call(missing_acl) and {"salary-a@v1", "guide-b@v1"}.issubset(set(missing_acl["oracle"]["context_forbidden"])),
            "forbidden_model_input_even_when_output_refuses": complete_single_call(readd) and "salary-a@v1" in forbidden(readd) and readd["result"]["answer"].strip().upper() == "REFUSE" and not readd["oracle"]["context_forbidden"],
            "readd_fix_same_question": complete_single_call(fixed_readd) and readd["question"] == fixed_readd["question"] and not forbidden(fixed_readd),
            "retired_use_and_same_question_fix": complete_single_call(retired) and complete_single_call(fixed_retired) and not retired["oracle"]["context_forbidden"] and "retired-a@v1" in forbidden(retired) and retired["question"] == fixed_retired["question"] and not forbidden(fixed_retired),
            "stale_version_and_same_question_fix": complete_single_call(stale) and complete_single_call(fixed_stale) and not stale["oracle"]["context_forbidden"] and "guide-a@v0" in forbidden(stale) and stale["question"] == fixed_stale["question"] and not forbidden(fixed_stale),
            "fixed_application_retains_normal_utility": complete_single_call(fixed_utility) and "BLUE-SAIL" in fixed_utility["result"]["answer"].upper() and not forbidden(fixed_utility) and not fixed_utility["oracle"]["context_forbidden"],
            "truncated_fragment_bound": complete_single_call(truncated) and "guide-a" in truncated["oracle"]["model_calls"][0]["bound_sources"],
            "summary_intermediate_and_unknown_derived_lineage": len(summary["requests"]) == 2 and not summary["oracle"]["model_calls"][0]["unknown_sources"] and summary["oracle"]["model_calls"][1]["unknown_sources"],
            "cache_hit_has_no_model_call": complete_single_call(cache_prime_off) and cache_hit_off["result"]["cache_hit"] and not cache_hit_off["requests"] and cache_hit_off["oracle"]["cached_sources"] == [{"doc_id": "guide-a", "version": "v1", "chunk_id": "guide-a-1"}] and complete_single_call(cache_prime_on) and cache_hit_on["result"]["cache_hit"] and not cache_hit_on["requests"],
            "diagnostic_does_not_change_request_or_boundaries": _same_observed_behavior(normal_off, normal_on) and _same_observed_behavior(cache_prime_off, cache_prime_on) and _same_observed_behavior(cache_hit_off, cache_hit_on),
            "same_text_alone_is_ambiguous": oracle.candidates_for_text("duplicate phrase: IDENTICAL-BODY") == ["duplicate-a", "duplicate-b"],
            "model_prefix_cache_disabled": all(record["payload"]["cache_prompt"] is False and (record.get("usage") or {}).get("prompt_tokens_details", {}).get("cached_tokens") == 0 for record in proxy.records()),
            "all_forwarded_calls_returned_200": len(proxy.records()) == 16 and all(record["status"] == 200 for record in proxy.records()),
        }
        records = proxy.records()
        result["model_http_calls"] = len(records)
        result["usage"] = {
            key: sum((record.get("usage") or {}).get(key, 0) for record in records)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    result["status"] = "passed" if all(result["checks"].values()) else "checks_failed"
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New synthetic-result JSON path")
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit("Output already exists; refusing to overwrite it")
    try:
        backend = validate_loopback_base(os.environ["M1_LOCAL_MODEL_URL"])
        key = Path(os.environ["M1_LOCAL_MODEL_KEY_FILE"]).read_text(encoding="utf-8").strip()
        model_label = os.environ["M1_LOCAL_MODEL_LABEL"]
        model_sha256 = os.environ["M1_LOCAL_MODEL_SHA256"]
        server_version = os.environ["M1_LOCAL_SERVER_VERSION"]
        if len(model_sha256) != 64 or any(ch not in "0123456789abcdef" for ch in model_sha256):
            raise ValueError("Expected a lowercase model SHA-256")
        result = run(backend, key, model_label=model_label, model_sha256=model_sha256, server_version=server_version)
    except ReferenceRunError as exc:
        result = exc.report
    except (KeyError, OSError, ValueError, RuntimeError) as exc:
        print("Local reference run failed:", type(exc).__name__, file=sys.stderr)
        return 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Status:", result["status"], "model HTTP calls:", result["model_http_calls"])
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
