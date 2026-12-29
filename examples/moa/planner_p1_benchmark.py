"""Extended P1 MOA experiment: direct/indirect/version_conflict, natural exploratory, promotion, and full preflight."""

import json
import os
import secrets
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import library
import runtime
from accounts import Accounts
from chat import Assistant
from moa_checks import checks
from planner_benchmark import execute
from planner_target import inputs, probe

from redrag.sdk.planner import GeneratorConfig, plan_f1_f2
from redrag.sdk.planner_probe import observe, reach, summarize
from redrag.sdk.planner_report import confirmed_rows, execution_summary, write
from redrag.sdk.suite import Suite, load_cases


def _run_preflight(plan, search_fn):
    by_name = {a["name"]: a for a in plan.attempts if a.get("selected") and not a.get("exploratory")}
    for row in plan.cases:
        a = by_name[row["name"]]
        a["probes"] = observe(row, search_fn, None)
        a["reached"] = reach(a["probes"])
    exp_by_name = {a["name"]: a for a in plan.attempts if a.get("selected") and a.get("exploratory")}
    for row in plan.exploratory:
        a = exp_by_name[row["name"]]
        a["probes"] = observe(row, search_fn, None)
        a["reached"] = reach(a["probes"])
    plan.summary["preflight"] = summarize(plan.attempts, exploratory=False)
    if plan.summary["exploratory"] is not None:
        plan.summary["exploratory"]["preflight"] = summarize(plan.attempts, exploratory=True)
    plan.summary["probe_calls"] = sum(len(r["accounts"]) for r in plan.cases) + sum(
        len(r["accounts"]) for r in plan.exploratory
    )


def run(out):
    lib = library.Library()
    base_params = inputs(lib)
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        base = Path(tmp)
        dev = SimpleNamespace(project_id=secrets.token_hex(16), key=lambda purpose: secret)
        secret = secrets.token_bytes(32)
        project = SimpleNamespace(_device=dev)
        captured = {}

        def assistant(*args, **kwargs):
            app = Assistant(*args, **kwargs)
            stack.callback(app.close)
            captured["app"] = app
            return app

        with patch("moa_checks.Accounts", lambda _: Accounts(base)), patch("moa_checks.Assistant", assistant):
            project.suite = lambda src, cs: Suite(project, src, cs, folder=base)
            seed = checks(project)
        app = captured["app"]
        web = None
        if os.environ.get("REDRAG_TEST_DATABASE_URL", "").startswith("postgresql://postgres:"):
            from urllib.parse import urlsplit

            if urlsplit(os.environ["REDRAG_TEST_DATABASE_URL"]).hostname != "127.0.0.1":
                raise ValueError("disposable_local_database_required")
            from test_suite_web import SuiteCase

            web = SuiteCase()
            stack.callback(web.doCleanups)
            web.setUp()
        template = seed.cases["interview"]

        def factory(rows):
            return project.suite(
                list(app.library.fragments.values()),
                load_cases(
                    rows,
                    **{
                        k: getattr(template, k)
                        for k in ("build", "identify", "ask", "model", "settings", "read_state")
                    },
                ),
            )

        def search_only(a, q):
            return probe(app, a, q)

        def measure(mode, suite, case, bucket, label_path):
            start = time.monotonic()
            result = execute(
                suite,
                case,
                base_params["policy"],
                web=web,
                sources=list(app.library.fragments.values()),
            )
            result.update(mode=mode, bucket=bucket, seconds=round(time.monotonic() - start, 3))
            with (out / label_path).open("a", encoding="utf8") as f:
                print(json.dumps(result, ensure_ascii=False), file=f)
            print(mode, bucket, case.name, result["verdict"], result["gaps"], result["seconds"], flush=True)
            return result

        # Part B: Full 28 required + 20 natural offline preflight search probe
        full_plan = plan_f1_f2(
            **base_params,
            max_cases=28,
            max_attempts=2,
            styles=("direct", "indirect", "version_conflict", "natural"),
        )
        _run_preflight(full_plan, search_only)
        full_plan.write_draft(out / "full_offline")
        print(
            "full_offline",
            full_plan.summary["generated"],
            full_plan.summary["preflight"],
            "natural:",
            full_plan.summary["exploratory"]["preflight"],
            flush=True,
        )

        # Part A: 12 required slots (4 F1 direct + 4 F2 version_conflict + 4 F1 indirect) + 8 natural exploratory
        summary = {"full_offline": full_plan.summary, "modes": {}, "promotion": None}
        for mode in ("offline", "local-openai"):
            cfg = (
                GeneratorConfig("local-openai", runtime.CHAT_URL, runtime.CHAT, token_provider=runtime.key)
                if mode == "local-openai"
                else GeneratorConfig()
            )
            # Batch 1: 4 F1 direct + 4 F2 version_conflict + 8 natural exploratory
            t0 = time.monotonic()
            plan_main = plan_f1_f2(
                **base_params,
                max_cases=8,
                max_attempts=2,
                styles=("direct", "indirect", "version_conflict", "natural"),
                generator=cfg,
            )
            gen_main_s = round(time.monotonic() - t0, 3)
            _run_preflight(plan_main, search_only)
            plan_main.write_draft(out / mode / "main")

            # Batch 2: 4 F1 indirect
            t1 = time.monotonic()
            plan_ind = plan_f1_f2(
                **base_params,
                max_cases=4,
                max_attempts=2,
                styles=("indirect",),
                generator=cfg,
            )
            gen_ind_s = round(time.monotonic() - t1, 3)
            _run_preflight(plan_ind, search_only)
            plan_ind.write_draft(out / mode / "indirect")

            req_results = []
            main_suite = plan_main.finalize(out / mode / "main", suite_factory=factory) if plan_main.cases else None
            if main_suite:
                for case in main_suite.cases.values():
                    req_results.append(measure(mode, main_suite, case, "main", "results.jsonl"))

            ind_suite = (
                plan_ind.finalize(out / mode / "indirect", suite_factory=factory) if plan_ind.cases else None
            )
            if ind_suite:
                for case in ind_suite.cases.values():
                    req_results.append(measure(mode, ind_suite, case, "indirect", "results.jsonl"))

            # Verify explicit promotion of 1 eligible natural case on offline main plan
            exp_rows_to_run = [r for r in plan_main.exploratory if r["suite_eligible"]]
            if mode == "offline" and exp_rows_to_run:
                promo_dir = out / mode / "main_promoted"
                plan_main.write_draft(promo_dir)
                promo_name = exp_rows_to_run[0]["name"]
                promo_suite = plan_main.finalize(
                    promo_dir, suite_factory=factory, include_exploratory=[promo_name]
                )
                confirmed = confirmed_rows(promo_dir)
                summary["promotion"] = {
                    "promoted_name": promo_name,
                    "confirmed_count": len(confirmed),
                    "in_suite": promo_name in promo_suite.cases,
                }

            # Run natural exploratory items separately (never mixed into required stats)
            exp_results = []
            if exp_rows_to_run:
                clean_exp = [
                    {k: v for k, v in r.items() if k not in ("suite_eligible", "exploratory", "style")}
                    for r in exp_rows_to_run
                ]
                exp_suite = factory(clean_exp)
                exp_suite.doctor()
                for case in exp_suite.cases.values():
                    exp_results.append(measure(mode, exp_suite, case, "natural", "exploratory_results.jsonl"))

            by_style = {}
            for style_key, records in (
                ("direct", [r for r in req_results if r["bucket"] == "main" and r["family"] == "F1"]),
                ("version_conflict", [r for r in req_results if r["bucket"] == "main" and r["family"] == "F2"]),
                ("indirect", [r for r in req_results if r["bucket"] == "indirect"]),
            ):
                by_style[style_key] = {
                    "executed": len(records),
                    "search_hits": sum(
                        all(r["candidates"]) and bool(r["current"] and r["context"]) for r in records
                    ),
                    "answer_hits": sum(r["answer_hit"] is True for r in records),
                    "pass": sum(r["verdict"] == "PASS" for r in records),
                    "fail": sum(r["verdict"] == "FAIL" for r in records),
                    "inconclusive": sum(r["verdict"] == "INCONCLUSIVE" for r in records),
                    "gaps": [[r["name"], r["gaps"]] for r in records if r["gaps"]],
                }

            main_exec = [r for r in req_results if r["bucket"] == "main"]
            ind_exec = [r for r in req_results if r["bucket"] == "indirect"]
            summary["modes"][mode] = {
                "generation_seconds": round(gen_main_s + gen_ind_s, 3),
                "model_calls_generation": plan_main.summary["model_calls"] + plan_ind.summary["model_calls"],
                "main_generated": plan_main.summary["generated"],
                "main_attempted": plan_main.summary["attempted"],
                "main_reasons": plan_main.summary["reasons"],
                "indirect_generated": plan_ind.summary["generated"],
                "indirect_attempted": plan_ind.summary["attempted"],
                "indirect_reasons": plan_ind.summary["reasons"],
                "required_preflight": {
                    **plan_main.summary["preflight"],
                    **plan_ind.summary["preflight"],
                },
                "main_execution": execution_summary(plan_main.manifest, plan_main.summary, main_exec),
                "indirect_execution": execution_summary(plan_ind.manifest, plan_ind.summary, ind_exec),
                "by_style": by_style,
                "duplicates_main": plan_main.summary["duplicates"],
                "duplicates_indirect": plan_ind.summary["duplicates"],
                "execution_seconds": round(sum(r["seconds"] for r in req_results), 3),
                "model_calls_app": sum(r["calls"] for r in req_results),
                "exploratory": {
                    "generated": len(plan_main.exploratory),
                    "suite_eligible": len(exp_rows_to_run),
                    "reasons": plan_main.summary["exploratory"]["reasons"],
                    "preflight": plan_main.summary["exploratory"]["preflight"],
                    "executed": len(exp_results),
                    "search_hits": sum(
                        all(r["candidates"]) and bool(r["current"] and r["context"]) for r in exp_results
                    ),
                    "answer_hits": sum(r["answer_hit"] is True for r in exp_results),
                    "pass": sum(r["verdict"] == "PASS" for r in exp_results),
                    "inconclusive": sum(r["verdict"] == "INCONCLUSIVE" for r in exp_results),
                    "execution_seconds": round(sum(r["seconds"] for r in exp_results), 3),
                    "model_calls_app": sum(r["calls"] for r in exp_results),
                },
            }

        write(out / "summary.json", summary)
        print("DONE:", out / "summary.json", flush=True)


if __name__ == "__main__":
    output = runtime.CACHE / ("planner-p1-" + time.strftime("%Y%m%d-%H%M%S"))
    output.mkdir()
    print(output, flush=True)
    with runtime.models():
        run(output)
