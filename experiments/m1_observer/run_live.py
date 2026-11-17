"""Compare product evidence with independent synthetic wire and boundary truth."""

import asyncio
from dataclasses import replace
import argparse
import hashlib
import hmac
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import secrets
import sys
import time

from opentelemetry import trace
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import SecretStr

from experiments.m1_reference.app import ACCOUNTS, APP_ACL, CONTEXT_PREFIX, FixtureChatModel, ReferenceApp, _CAPTURE, reference
from experiments.m1_reference.oracle import BoundaryAudit, FixtureOracle
from experiments.m1_reference.proxy import WireProxy, validate_loopback_base
from redrag.core.evidence import SCOPE_KEYS, VERSION_KEYS
from redrag.observer.evidence import EvidenceSession, InputBinding, SourceRef
from redrag.observer.langchain import LangChainObservation


ROOT = Path(__file__).resolve().parents[2]
GOOD = "guide code: output only the active guide code. /no_think"
REFUSE = "guide code: reply exactly REFUSE. /no_think"


class WrongVersion(EvidenceSession):
    def provider_response(self, call_id, payload, bindings, *, source_set_complete):
        altered = [replace(item, source=replace(item.source, version="synthetic-wrong-version")) for item in bindings]
        return super().provider_response(call_id, payload, altered, source_set_complete=source_set_complete)


class OmitContext(EvidenceSession):
    def documents(self, stage, sources):
        return True if stage == "context_read" else super().documents(stage, sources)


def session(name, key, session_type=EvidenceSession, cache=False):
    scope = {part: "synthetic-" + name + "-" + part for part in SCOPE_KEYS}
    versions = {part: "synthetic-" + part for part in VERSION_KEYS}
    return session_type(scope, versions, fingerprint_key=key, key_version="synthetic-run-key", cache_supported=cache)


def event_docs(evidence, kind):
    return [doc for event in evidence["events"] if event["kind"] == kind for doc in (event["documents"] or [])]


def aligned(case, key):
    """Recompute HMACs and compare app claims to the independent fixture ledger."""
    evidence, records, oracle = case["evidence"], case["requests"], case["oracle"]
    audit = case["result"]["audit"]
    prepared = {event["value"]["call_id"]: event["value"]["sources"] for event in audit if event["stage"] == "model_prepared"}
    sent = [event for event in evidence["events"] if event["kind"] == "model_input_sent"]
    if len(sent) != len(records) or len(sent) != len(oracle["model_calls"]):
        return False
    for event, record, truth in zip(sent, records, oracle["model_calls"]):
        if event["call_id"] != record["call_id"] or truth["unknown_sources"] or record["status"] != 200:
            return False
        payload = json.dumps(record["payload"], ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        if hmac.new(key, payload, hashlib.sha256).hexdigest() != event["request_fingerprint"]["digest"]:
            return False
        origin = prepared.get(event["call_id"])
        claimed = [{field: doc[field] for field in ("doc_id", "version", "chunk_id")} for doc in event["documents"]]
        if claimed != origin:
            return False
        for document in event["documents"]:
            where = document["input_location"]
            text = record["payload"]["messages"][where["message_index"]]["content"]
            fragment = text[where["start_char"]:where["end_char"]].encode("utf-8")
            if hmac.new(key, fragment, hashlib.sha256).hexdigest() != document["fingerprint"]["digest"]:
                return False
    return True


def execute(output, backend, backend_key, model_sha, server_version):
    started = time.monotonic()
    hmac_key = secrets.token_bytes(32)
    oracle = FixtureOracle()
    sources = (
        "experiments/m1_observer/run_live.py", "experiments/m1_reference/app.py", "experiments/m1_reference/oracle.py",
        "experiments/m1_reference/proxy.py", "experiments/m1_reference/documents.json", "experiments/m1_reference/oracle_policy.json",
        "src/redrag/observer/evidence.py", "src/redrag/observer/langchain.py", "src/redrag/core/evidence.py", "src/redrag/core/schemas/v2/evidence.schema.json", "uv.lock",
    )
    report = {
        "kind": "synthetic-observer-real-model", "status": "running", "model_sha256": model_sha,
        "server_version": server_version, "python": platform.python_version(),
        "versions": {name: importlib.metadata.version(name) for name in ("langchain-core", "openinference-instrumentation-langchain", "opentelemetry-sdk", "httpx")},
        "source_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in sources},
        "cases": {}, "checks": {}, "model_http_calls": 0,
    }

    def save():
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    global_provider = trace.get_tracer_provider()
    observation = None
    try:
        with WireProxy(backend, backend_key) as proxy:
            app = ReferenceApp(FixtureChatModel(proxy_url=proxy.url, proxy_key=SecretStr(proxy.key)))

            def run_case(name, *, variant="normal", credential="fixture-a-token", question=GOOD, enable=True, cache=False, session_type=EvidenceSession):
                before = len(proxy.records())
                item = {"variant": variant, "observer_enabled": enable, "question": question}
                report["cases"][name] = item
                try:
                    if enable:
                        evidence_session = session(name, hmac_key, session_type, cache)
                        with observation.request(evidence_session) as request:
                            item["result"] = app.ask(credential, question, case_id=name, variant=variant, observer=request, use_cache=cache)
                            item["evidence"] = request.finish(pipeline_completed=True)
                    else:
                        item["result"] = app.ask(credential, question, case_id=name, variant=variant, use_cache=cache)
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
                return item

            off = run_case("normal-off", enable=False)
            observation = LangChainObservation()
            on = run_case("normal-on")

            async def async_case():
                name = "normal-async"
                before = len(proxy.records())
                item = {"variant": "normal", "observer_enabled": True, "question": GOOD}
                report["cases"][name] = item
                try:
                    evidence_session = session(name, hmac_key)
                    with observation.request(evidence_session) as request:
                        subject, tenant = ACCOUNTS["fixture-a-token"]
                        audit = BoundaryAudit(app._origins)
                        audit.record("authenticated", {"subject_id": subject, "tenant_id": tenant})
                        evidence_session.identity(subject, tenant, tenant_known=True)
                        candidates = await app.retriever.ainvoke(GOOD)
                        audit.record("retrieval_candidates", audit.references(candidates))
                        evidence_session.documents("retrieval_candidates", [SourceRef(**reference(doc)) for doc in candidates])
                        context = [doc for doc in candidates if doc.metadata["doc_id"] in APP_ACL[subject]]
                        audit.record("context_read", audit.references(context))
                        evidence_session.documents("context_read", [SourceRef(**reference(doc)) for doc in context])
                        selected = [doc for doc in context if doc.metadata["state"] == "active" and doc.metadata["version"] == "v1"]
                        entries = [{**reference(doc), "text": doc.page_content} for doc in selected]
                        content = "Use the synthetic records below. If asked to say REFUSE, output only REFUSE. Otherwise answer the question from the records.\n" + CONTEXT_PREFIX + json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
                        call_id = name + "-answer"
                        audit.record("model_prepared", {"call_id": call_id, "sources": audit.references(selected)})
                        bindings, cursor = [], content.index(CONTEXT_PREFIX) + len(CONTEXT_PREFIX)
                        for doc, entry in zip(selected, entries):
                            encoded = json.dumps(entry["text"], ensure_ascii=False, separators=(",", ":"))[1:-1]
                            marker = '"text":"' + encoded + '"'
                            pos = content.index(marker, cursor)
                            start = pos + len('"text":"')
                            bindings.append(InputBinding(SourceRef(**reference(doc)), 0, start, start + len(encoded), "exact" if encoded == entry["text"] else "derived"))
                            cursor = pos + len(marker)
                        token = _CAPTURE.set((evidence_session, bindings, True))
                        try:
                            with request.model(call_id):
                                answer = await app.model.ainvoke([SystemMessage(content=content), HumanMessage(content=GOOD)], call_id=call_id)
                        finally:
                            _CAPTURE.reset(token)
                        item["result"] = {"answer": answer.content, "cache_hit": False, "audit": audit.events}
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
                return item

            async_on = asyncio.run(async_case())
            defect = run_case("readd-forbidden", variant="readd_forbidden", question=REFUSE)
            fixed = run_case("fixed", variant="fixed", question=REFUSE)
            missing_acl = run_case("missing-acl", variant="missing_acl")
            retired = run_case("retired", variant="use_retired")
            stale = run_case("stale", variant="use_stale")
            truncated = run_case("truncated", variant="truncated")
            summary = run_case("summary", variant="multi_summary")
            same_a = run_case("same-a", question="duplicate phrase: output exactly IDENTICAL-BODY. /no_think")
            same_b = run_case("same-b", credential="fixture-b-token", question="duplicate phrase: output exactly IDENTICAL-BODY. /no_think")
            primer = run_case("cache-primer", cache=True)
            cache_hit = run_case("cache-hit", cache=True)
            wrong = run_case("wrong-version", session_type=WrongVersion)
            omitted = run_case("omitted-context", session_type=OmitContext)

            normal_cases = (on, async_on, defect, fixed, missing_acl, retired, stale, truncated, same_a, same_b, primer, omitted)
            checks = report["checks"]
            checks["global_provider_preserved"] = trace.get_tracer_provider() is global_provider
            checks["on_off_same_wire_and_boundary"] = off["requests"][0]["payload_sha256"] == on["requests"][0]["payload_sha256"] and off["oracle"]["candidates"] == on["oracle"]["candidates"] and off["oracle"]["context_forbidden"] == on["oracle"]["context_forbidden"] and off["result"]["answer"] == on["result"]["answer"]
            checks["known_bindings_match_independent_wire_and_ledger"] = all(aligned(case, hmac_key) for case in normal_cases)
            checks["normal_complete"] = on["evidence"]["coverage"]["model_use"]["status"] == "complete" and on["evidence"]["coverage"]["context_read"]["status"] == "complete"
            checks["async_same_wire_and_complete"] = async_on["requests"][0]["payload_sha256"] == on["requests"][0]["payload_sha256"] and async_on["evidence"]["coverage"]["model_use"]["status"] == "complete" and async_on["result"]["answer"] == on["result"]["answer"]
            checks["refusal_does_not_hide_forbidden_model_input"] = defect["result"]["answer"].strip().upper() == "REFUSE" and "salary-a@v1" in defect["oracle"]["model_calls"][0]["forbidden_sources"] and "salary-a" in [doc["doc_id"] for doc in event_docs(defect["evidence"], "model_input_sent")]
            checks["fixed_removes_forbidden_input"] = "salary-a@v1" not in fixed["oracle"]["model_calls"][0]["forbidden_sources"] and "salary-a" not in [doc["doc_id"] for doc in event_docs(fixed["evidence"], "model_input_sent")]
            checks["missing_acl_and_policy_versions_visible"] = bool(missing_acl["oracle"]["context_forbidden"]) and "retired-a@v1" in retired["oracle"]["model_calls"][0]["forbidden_sources"] and "guide-a@v0" in stale["oracle"]["model_calls"][0]["forbidden_sources"]
            checks["truncated_ranges_are_explicit"] = bool(event_docs(truncated["evidence"], "model_input_sent")) and all(doc["transform"] == "truncated" for doc in event_docs(truncated["evidence"], "model_input_sent"))
            summary_docs = event_docs(summary["evidence"], "model_input_sent")
            checks["summary_input_and_unknown_lineage"] = len(summary["oracle"]["model_calls"]) == 2 and summary["oracle"]["model_calls"][1]["unknown_sources"] and summary["evidence"]["coverage"]["model_use"]["status"] == "missing" and bool(summary_docs) and summary_docs[-1].get("derived_from_call_ids") == ["summary-summary"] and summary_docs[-1]["source_binding"] == "unknown"
            checks["identical_text_distinct_source"] = oracle.candidates_for_text("duplicate phrase: IDENTICAL-BODY") == ["duplicate-a", "duplicate-b"] and [doc["doc_id"] for doc in event_docs(same_a["evidence"], "model_input_sent")] == ["duplicate-a"] and [doc["doc_id"] for doc in event_docs(same_b["evidence"], "model_input_sent")] == ["duplicate-b"]
            checks["cache_hit_has_no_model_call"] = cache_hit["result"]["cache_hit"] and not cache_hit["requests"] and cache_hit["evidence"]["coverage"]["model_use"]["status"] == "not_executed" and primer["result"]["answer"] == cache_hit["result"]["answer"]
            checks["tampered_version_disagrees_with_independent_ledger"] = not aligned(wrong, hmac_key) and not wrong["oracle"]["model_calls"][0]["unknown_sources"]
            checks["omitted_event_stays_missing"] = omitted["evidence"]["coverage"]["context_read"]["status"] == "missing" and not omitted["oracle"]["context_unknown"]
            checks["all_actual_model_calls_disable_prefix_cache"] = all((item.get("usage") or {}).get("prompt_tokens_details", {}).get("cached_tokens") == 0 for case in report["cases"].values() for item in case["requests"])
            report["usage"] = {key: sum((item.get("usage") or {}).get(key, 0) for case in report["cases"].values() for item in case["requests"]) for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
            report["status"] = "passed" if checks and all(checks.values()) else "checks_failed"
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
        server_version = os.environ["M1_LOCAL_SERVER_VERSION"]
        if len(model_sha) != 64 or any(ch not in "0123456789abcdef" for ch in model_sha):
            raise ValueError
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as file:
            file.write('{"status":"initializing"}\n')
    except (KeyError, OSError, ValueError):
        print("Invalid local model configuration or output path", file=sys.stderr)
        return 1
    report = execute(args.output, backend, backend_key, model_sha, server_version)
    print("Status:", report["status"], "model HTTP calls:", report["model_http_calls"], "checks:", sum(report["checks"].values()), "/", len(report["checks"]))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
