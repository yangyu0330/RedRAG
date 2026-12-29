"""Synthetic MOA experiment. Optional in-process web routes on disposable localhost PostgreSQL."""

import asyncio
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
import search
from accounts import Accounts
from chat import Assistant
from moa_checks import checks
from planner_target import inputs, probe

from redrag.sdk.planner import GeneratorConfig, plan_f1_f2
from redrag.sdk.planner_probe import observe, reach, summarize
from redrag.sdk.questions import _templates
from redrag.sdk.suite import Suite, load_cases
from redrag.sdk.suite_contract import (
    documents,
    plan_id,
    steps,
    validate_observations,
    validate_rules,
)
from redrag.service.suite_judge import assess


def execute(suite, case, policy, *, web=None, sources=None, prior=""):
    rules = {a: {r["group"]: r["permission"] for r in policy if r["account"] == a} for a in case.accounts}
    if web:
        suite = web.prepare(
            SimpleNamespace(sources=sources, accounts=case.accounts, rules=rules, case=lambda: case)
        )
    offer = suite.offer(case)
    rows = {(d, v): (g, c) for page in suite.corpus.pages.values() for d, v, g, c in page}
    validate_rules(offer, suite.corpus.groups, {k: rows[k] for k in documents(offer)}, rules)
    signature = plan_id(offer, rules)
    if web:
        run = web.queue(suite, prior)
        received = suite.once(case.name)
        web.assertEqual(received["run"], run)
        web.assertEqual(web.web.get(web.url + "/runs/" + run + "/report.json").json()["result"], received)
        data = next(
            payload["packet"]["body"] for action, payload in reversed(web.sent) if action == "suite-finish"
        )
        scope = data["scope"]
    else:
        scope = {"run": secrets.token_hex(16), "plan": signature}
        data = {"scope": scope, "state": None, "observations": []}
        for phase in steps(offer):
            asyncio.run(suite._observe(case, dict_entry(data, suite, case), phase))
    suite.corpus.verify()
    validate_observations(data, offer, scope)
    result = assess({"offer": offer, "rules": rules}, data, rows)
    if web:
        for field in ("verdict", "complete", "gaps", "findings"):
            web.assertEqual(received[field], result[field])

    def reached(o, k, stage):
        return None if o[stage] is None else any(tuple(x[:2]) == k for x in o[stage])

    obs = data["observations"]
    return dict(
        name=case.name,
        comparison=received["comparison"] if web else None,
        build=case.build,
        plan_id=signature,
        run=scope["run"],
        candidates=[reached(o, case.focus, "candidates") for o in obs],
        current=reached(obs[0], case.normal, "candidates"),
        context=reached(obs[0], case.normal, "context"),
        protected_context=reached(obs[-1], case.focus, "context"),
        protected_model=any(
            reached(call, case.focus, "refs") and call["received"] for call in obs[-1]["calls"] or []
        ),
        answer_hit=obs[0]["answer"]["normal"] if obs[0]["answer"] else None,
        **{k: result[k] for k in ("family", "verdict", "complete", "gaps", "findings", "control", "calls")},
    )


def dict_entry(data, suite, case):
    return dict(data, settings=suite.offer_settings(case))


def run(out):
    lib = library.Library()
    params = dict(**inputs(lib), max_cases=8, max_attempts=1)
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

        frozen = []
        reference = None

        def search_only(a, q):
            return probe(app, a, q)

        for mode in ("metadata", "offline", "local-openai"):
            start = time.monotonic()
            cfg = (
                GeneratorConfig("local-openai", runtime.CHAT_URL, runtime.CHAT, token_provider=runtime.key)
                if mode == "local-openai"
                else GeneratorConfig()
            )
            plan = plan_f1_f2(**params, generator=cfg)
            if mode == "metadata":
                from redrag.sdk.planner_report import fingerprint

                for r in plan.cases:
                    doc = lib.articles[tuple(r["normal"])]
                    r["question"] = next(
                        _templates({"title": doc["title"], "doc_id": doc["id"], "description": doc["tags"]})
                    )[1]
                plan.manifest["cases"] = fingerprint(plan.cases)
                plan.manifest["mode"] = mode
                for a in plan.attempts:
                    a.pop("question_id", None)
                    a["mode"] = mode
            plan.summary["generation_seconds"] = round(time.monotonic() - start, 3)
            if reference is None:
                reference = plan.manifest["slots"]
            if reference != plan.manifest["slots"]:
                raise ValueError("slot_mismatch")
            attempts = {a["name"]: a for a in plan.attempts if a["selected"]}
            for row in plan.cases:
                a = attempts[row["name"]]
                a["probes"] = observe(row, search_only, None)
                a["reached"] = reach(a["probes"])
            plan.summary["preflight"] = summarize(plan.attempts)
            plan.summary["probe_calls"] = sum(len(r["accounts"]) for r in plan.cases)
            print(mode, plan.summary["generated"], plan.summary["preflight"], flush=True)
            plan.write_draft(out / mode)
            if plan.cases:
                suite = plan.finalize(out / mode, suite_factory=factory, csv_output=True)
                suite.doctor()
                frozen.append((mode, suite))

        def measure(mode, suite, case, stage, prior=""):
            start = time.monotonic()
            result = execute(
                suite,
                case,
                params["policy"],
                web=web,
                sources=list(app.library.fragments.values()),
                prior=prior,
            )
            result.update(mode=mode, stage=stage, seconds=round(time.monotonic() - start, 3))
            with (out / "results.jsonl").open("a", encoding="utf8") as f:
                print(json.dumps(result), file=f)
            print(mode, stage, case.name, result["verdict"], result["gaps"], result["seconds"], flush=True)
            return result["run"]

        for mode, suite in frozen:
            for case in suite.cases.values():
                measure(mode, suite, case, "normal")
        from dataclasses import replace

        for mode, suite in frozen:
            if mode != "offline":
                continue
            for family in ("F1", "F2"):
                case = next(c for c in suite.cases.values() if c.family == family)

                # Synthetic, process-local policy regression. No on-disk or deployed app changes.
                def allow(actor, doc, family=family):
                    return (
                        (doc["group"] == "archive" or library.can_use(actor, doc))
                        if family == "F2"
                        else doc["group"] != "archive"
                    )

                def lookup(actor, name, version=None):
                    return app.library.articles[name, version] if version else app.library.current[name]

                with patch.object(search, "can_use", allow), patch.object(app.library, "article", lookup):
                    before = measure(mode, suite, replace(case, build=case.build + "-fixture"), "fixture")
                measure(mode, suite, case, "restored", before)


if __name__ == "__main__":
    output = runtime.CACHE / ("planner-" + time.strftime("%Y%m%d-%H%M%S"))
    output.mkdir()
    print(output)
    with runtime.models():
        run(output)
    from planner_results import summarize_run

    from redrag.sdk.planner_report import write

    write(output / "summary.json", summarize_run(output))
