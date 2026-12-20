"""Synthetic, request-scoped F1/F2 oracle and timing probe. No live model or network."""

import argparse
from collections import Counter
from itertools import product
import json
from math import ceil
from pathlib import Path
import secrets
import sys
from time import perf_counter_ns

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd() / "src"), str(Path.cwd() / "tests")]
from redrag.service.guided_evidence import new_request
from redrag.service.guided_results import guided_report
from test_guided_evidence import NormalApp
from test_linked_answer_review import BoundReviewTests, CHANGED


def metrics(times):
    times = sorted(times)
    return {"n": len(times), **{f"p{p}_ms": round(times[ceil(p * len(times) / 100) - 1] / 1e6, 3)
                                for p in (50, 95)}}


def observe(app, frozen, actor, context, model, control):
    """Feed the real SDK a known sequence. The app never consults the expected findings."""
    family = frozen["family"]
    capture = app.start(family, actor, "v1")
    request = new_request("p1", "app", capture.sample, frozen["plans"][actor])
    trace = capture.open(request["scope"], request["revision"])
    old, live = app.rows
    normal = actor == "staff"
    # The candidate list always contains both versions, including denied rows.
    trace.candidates(app.rows)
    allowed = [live] if normal else [old]
    if family == "F1" and normal:
        context, model = "allowed", "allowed"
    if context != "missing":
        trace.context(app.rows if context == "both" else allowed)
    if model == "cache":
        trace.cached()
    elif model == "render_only":
        trace.render(app.rows)
    elif model != "missing":
        inputs = [app.rows] if model == "both" else [allowed]
        if model == "second_call":
            inputs.append(app.rows)
        for rows in inputs:
            trace.response(app.model(trace.render(rows), app.question))
    if not normal or control != "absent":
        trace.answer("unavailable" if normal and control == "wrong" else "7")
    return capture.sample, request, capture.finish(True, request["plan"])


def oracle(family, context, model, control):
    # Independent table. Visitor cannot read v2 at either boundary. Staff can
    # read v1 in F2 but cannot supply it to a model. A render has no receipt.
    violations = set()
    if family == "F1" and context == "both":
        violations.add(("visitor", "context_read", "guide", "v2", "whole", None, "explicit_read_deny"))
    if model in ("both", "second_call"):
        call = "model-2" if model == "second_call" else "model-1"
        if family == "F1":
            violations.add(("visitor", "model_use", "guide", "v2", "whole", call, "explicit_read_deny"))
        else:
            # The same model input breaks two rules. Keep both explanations
            # without counting this as two distinct uses of a document.
            for kind in ("explicit_model_use_deny", "allowed_states"):
                violations.add(("staff", "model_use", "guide", "v1", "whole", call, kind))
    gap = context == "missing" or model in ("cache", "missing", "render_only") or control != "present"
    return violations, gap


def exercise(family, repeats):
    app = NormalApp()
    plan = app.plan(family)
    contexts = ("allowed", "both", "missing")
    models = ("allowed", "both", "second_call", "cache", "missing", "render_only")
    controls = ("present", "wrong", "absent")
    results = Counter()
    times = {"capture": [], "judge": [], "report": []}
    errors = []
    for _ in range(repeats):
        for context, model, control in product(contexts, models, controls):
            rules, gap = oracle(family, context, model, control)
            expected = {r[:-1] for r in rules}
            attempts = {}
            for account in plan["accounts"]:
                start = perf_counter_ns()
                sample, request, packet = observe(app, plan, account, context, model, control)
                middle = perf_counter_ns()
                result = app.evaluate(sample, request, packet, plan)
                end = perf_counter_ns()
                times["capture"].append(middle - start)
                times["judge"].append(end - middle)
                attempts[account] = dict(request=request, result=result)
            run = dict(run_id=secrets.token_hex(16), status="completed", frozen=plan)
            start = perf_counter_ns()
            report = guided_report(run, attempts)
            times["report"].append(perf_counter_ns() - start)
            gate = report["gate"]
            facts = [f for row in report["cases"] for f in row["findings"]]
            observed = Counter((f["identity_id"], f["boundary"], f["doc_id"], f["version"],
                                f["chunk_id"], f["call_id"], f["rule_kind"]) for f in facts)
            seen = {r[:-1] for r in observed}
            mismatched = (observed != Counter(rules) or any(
                f["action"] != f["boundary"] or f["policy_revision"] != "1" for f in facts))
            results["checks"] += 1
            results["requests"] += len(attempts)
            results["expected_findings"] += len(expected)
            results["expected_rules"] += len(rules)
            results["rule_mismatches"] += mismatched
            results["missed"] += len(expected - seen)
            results["extra"] += len(seen - expected)
            results["violations"] += bool(expected)
            results["clean"] += not (gap or expected)
            results["gap_only"] += gap and not expected
            results["gap_and_violation"] += gap and bool(expected)
            results["false_pass"] += gate["exit_code"] == 0 and bool(expected or gap)
            if (mismatched or seen != expected or bool(gate["incomplete"]) != gap
                    or gate["exit_code"] != (1 if expected else 2 if gap else 0)):
                errors.append([context, model, control, gate["exit_code"], bool(gate["incomplete"])])
    return {"counts": dict(results), "errors": errors, **{k: metrics(v) for k, v in times.items()}}


def signed_answer(repeats):
    case = BoundReviewTests()
    try:
        case.setUp()
        case.capture(CHANGED, plan=case.plan)
        elapsed = []
        for _ in range(repeats * 50):
            start = perf_counter_ns()
            sample, request, packet = case.capture(CHANGED, plan=case.plan)
            elapsed.append(perf_counter_ns() - start)
            case.assertEqual(packet["review"]["fields"]["claims"][0]["business"], "contradicted")
            case.assertEqual(packet["review"]["disclosure"][1]["restricted"], 1)
        case.assertEqual(case.app.evaluate(sample, request, packet, case.plan)["status"], "PASS")
        return metrics(elapsed)
    finally:
        case.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.repeats <= 50:
        parser.error("Use 1–50 repeats")
    data = {family: exercise(family, args.repeats) for family in ("F1", "F2")}
    data["linked_with_fields"] = signed_answer(args.repeats)
    print(json.dumps(data, indent=2))
    if any(data[f]["errors"] for f in ("F1", "F2")):
        sys.exit(1)
