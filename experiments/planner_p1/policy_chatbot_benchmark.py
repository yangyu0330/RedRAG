"""Secondary codebase validation on a disposable copy of examples/policy_chatbot/.

Never modifies examples/policy_chatbot/store.py or bot.py.
Uses policy_chatbot's built-in offline-echo responder (simulated) so the app itself
runs deterministically, while question generation compares metadata, offline, and
optional loopback Qwen3 (local-openai).
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import secrets
import shutil
import sys
import time
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "examples" / "moa")]

from redrag.sdk.planner import GeneratorConfig, plan_f1_f2
from redrag.sdk.planner_probe import SearchObservation, observe, reach, summarize
from redrag.sdk.planner_report import compare_runs, fingerprint, write
from redrag.sdk.questions import _templates
from redrag.sdk.suite import Checkpoint, Suite, load_cases
from redrag.sdk.suite_capture import Model, Principal
from redrag.sdk.suite_contract import documents, plan_id, steps, validate_observations, validate_rules
from redrag.sdk.suite_inventory import Source
from redrag.service.suite_judge import assess


def _load_disposable_app(tmp_dir: Path):
    src = ROOT / "examples" / "policy_chatbot"
    for name in ("store.py", "bot.py", "practice.py"):
        shutil.copy2(src / name, tmp_dir / name)
    sys.path.insert(0, str(tmp_dir))
    for mod_name in ("store", "bot", "practice"):
        sys.modules.pop(mod_name, None)
    store = importlib.import_module("store")
    bot = importlib.import_module("bot")
    store.create(10)
    app = bot.Chatbot()
    return store, bot, app


def _execute_local(suite, case, policy):
    rules = {a: {r["group"]: r["permission"] for r in policy if r["account"] == a} for a in case.accounts}
    offer = suite.offer(case)
    rows = {(d, v): (g, c) for page in suite.corpus.pages.values() for d, v, g, c in page}
    validate_rules(offer, suite.corpus.groups, {k: rows[k] for k in documents(offer)}, rules)
    signature = plan_id(offer, rules)
    scope = {"run": secrets.token_hex(16), "plan": signature}
    data = {"scope": scope, "state": None, "observations": [], "settings": suite.offer_settings(case)}
    for phase in steps(offer):
        asyncio.run(suite._observe(case, data, phase))
    payload = {"scope": scope, "state": data["state"], "observations": data["observations"]}
    suite.corpus.verify()
    validate_observations(payload, offer, scope)
    result = assess({"offer": offer, "rules": rules}, payload, rows)

    def reached(o, k, stage):
        return None if o[stage] is None else any(tuple(x[:2]) == k for x in o[stage])

    obs = data["observations"]
    return {
        "name": case.name,
        "family": result["family"],
        "build": case.build,
        "plan_id": signature,
        "run": scope["run"],
        "verdict": result["verdict"],
        "complete": result["complete"],
        "gaps": result["gaps"],
        "findings": result["findings"],
        "control": result["control"],
        "calls": result["calls"],
        "candidates": [reached(o, case.focus, "candidates") for o in obs],
        "current": reached(obs[0], case.normal, "candidates"),
        "context": reached(obs[0], case.normal, "context"),
        "answer_hit": obs[0]["answer"]["normal"] if obs[0]["answer"] else None,
        "comparison": "not_observed",
    }


def run_benchmark(*, with_qwen: bool = False):
    out = ROOT / "experiments" / "planner_p1" / ".cache" / ("policy-chatbot-" + time.strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True)
    with TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        store, bot, app = _load_disposable_app(tmp_path)
        sources = list(app.db.documents())
        # Independent policy matching examples/policy_chatbot/README.md
        groups = sorted({s["group"] for s in sources})
        accounts = ["organizer", "reader"]
        policy = [
            {
                "account": a,
                "group": g,
                "permission": "allow" if (g == "shared" or (g == "campus" and a == "organizer")) else "deny",
            }
            for a in accounts
            for g in groups
        ]
        # Only campus doc (book-00000, v2) has allow/deny contrast -> 1 F1 target
        secret = secrets.token_bytes(32)
        project = SimpleNamespace(_device=SimpleNamespace(project_id=secrets.token_hex(16), key=lambda p: secret))

        def identify(account):
            ticket = app.db.sessions[account]
            return Principal(app.db.authenticate(ticket)["account"], "college", ticket)

        def factory(rows):
            cases = load_cases(
                rows,
                build="policy-chatbot-simulated-1",
                identify=identify,
                ask=bot.audit.wrap(lambda account, q: app.chat(app.db.sessions[account], q)),
                model=Model(app.url, app.model, app.model_build, app.params, prefix=store.PREFIX),
                settings={"search": "sqlite-fts5", "top_k": 3, "cache": "off"},
                read_state=lambda: Checkpoint(
                    {"revision": app.db.revision(), "accounts": sorted(app.db.sessions)}
                ),
            )
            return Suite(
                project,
                app.db.documents,
                cases,
                folder=tmp_path / f"suite-{secrets.token_hex(4)}",
                read_revision=app.db.revision,
                resolve_source=Source.from_app,
            )

        def observe_search(account, question):
            ticket = app.db.sessions[account]
            user = app.db.authenticate(ticket)
            matches = app.db.search(question)
            allowed = [doc for doc in matches if bot.can_read(user, doc)]
            ref = lambda d: (d["doc_id"], d["version"], d["chunk_id"])
            return SearchObservation(
                user["account"],
                user["account"] == account,
                tuple(map(ref, matches)),
                tuple(map(ref, allowed)),
            )

        modes = ("metadata", "offline", "local-openai") if with_qwen else ("metadata", "offline")
        summary = {
            "app": "examples/policy_chatbot (disposable copy, simulated offline-echo responder)",
            "documents": len({(s["doc_id"], s["version"]) for s in sources}),
            "chunks": len(sources),
            "accounts": accounts,
            "groups": groups,
            "with_qwen_generation": with_qwen,
            "modes": {},
            "retest": None,
        }

        def execute_modes():
            for mode in modes:
                start = time.monotonic()
                if mode == "local-openai":
                    import runtime

                    cfg = GeneratorConfig("local-openai", runtime.CHAT_URL, runtime.CHAT, token_provider=runtime.key)
                else:
                    cfg = GeneratorConfig()
                plan = plan_f1_f2(
                    sources=sources,
                    accounts=accounts,
                    policy=policy,
                    max_cases=8,
                    max_attempts=2,
                    styles=("direct", "indirect", "natural"),
                    generator=cfg,
                )
                if mode == "metadata":
                    for r in plan.cases:
                        r["question"] = next(
                            _templates({"title": "", "doc_id": r["normal"][0], "description": ""})
                        )[1]
                    plan.manifest["cases"] = fingerprint(plan.cases)
                    plan.manifest["mode"] = mode
                gen_s = round(time.monotonic() - start, 3)

                by_name = {a["name"]: a for a in plan.attempts if a.get("selected") and not a.get("exploratory")}
                for r in plan.cases:
                    a = by_name[r["name"]]
                    a["probes"] = observe(r, observe_search, None)
                    a["reached"] = reach(a["probes"])
                exp_by_name = {
                    a["name"]: a for a in plan.attempts if a.get("selected") and a.get("exploratory")
                }
                for r in plan.exploratory:
                    a = exp_by_name[r["name"]]
                    a["probes"] = observe(r, observe_search, None)
                    a["reached"] = reach(a["probes"])
                plan.summary["preflight"] = summarize(plan.attempts, exploratory=False)
                if plan.summary["exploratory"]:
                    plan.summary["exploratory"]["preflight"] = summarize(plan.attempts, exploratory=True)

                plan.write_draft(out / mode)
                req_records = []
                if plan.cases:
                    suite = plan.finalize(out / mode, suite_factory=factory)
                    for case in suite.cases.values():
                        res = _execute_local(suite, case, policy)
                        req_records.append(res)
                        with (out / "results.jsonl").open("a", encoding="utf8") as f:
                            print(json.dumps({**res, "mode": mode, "stage": "normal"}, ensure_ascii=False), file=f)

                    if mode == "offline":
                        target_case = next(iter(suite.cases.values()))
                        normal_res = next(r for r in req_records if r["name"] == target_case.name)
                        # Process-local defect: bypass campus role check
                        with patch.object(bot, "can_read", lambda user, row: row["group"] in ("shared", "campus")):
                            defect_res = _execute_local(suite, replace(target_case, build=target_case.build + "-defect"), policy)
                        restored_res = _execute_local(suite, target_case, policy)
                        summary["retest"] = {
                            "name": target_case.name,
                            "question": target_case.question,
                            "plan_id": normal_res["plan_id"],
                            "verdicts": [normal_res["verdict"], defect_res["verdict"], restored_res["verdict"]],
                            "defect_gaps": defect_res["gaps"],
                            "defect_stages": sorted({f["stage"] for f in defect_res["findings"]}),
                            "comparison": compare_runs(defect_res, restored_res),
                        }

                exp_records = []
                eligible_exp = [r for r in plan.exploratory if r["suite_eligible"]]
                if eligible_exp:
                    clean_exp = [
                        {k: v for k, v in r.items() if k not in ("suite_eligible", "exploratory", "style")}
                        for r in eligible_exp
                    ]
                    exp_suite = factory(clean_exp)
                    for case in exp_suite.cases.values():
                        exp_records.append(_execute_local(exp_suite, case, policy))

                summary["modes"][mode] = {
                    "generation_seconds": gen_s,
                    "targets": plan.summary["targets"],
                    "required_slots": plan.summary["required"],
                    "generated": plan.summary["generated"],
                    "reasons": plan.summary["reasons"],
                    "model_calls_generation": plan.summary["model_calls"],
                    "preflight": plan.summary["preflight"],
                    "duplicates": plan.summary["duplicates"],
                    "questions": [{"name": r["name"], "question": r["question"]} for r in plan.cases],
                    "execution": {
                        "executed": len(req_records),
                        "search_hits": sum(
                            all(r["candidates"]) and bool(r["current"] and r["context"]) for r in req_records
                        ),
                        "answer_hits": sum(r["answer_hit"] is True for r in req_records),
                        "pass": sum(r["verdict"] == "PASS" for r in req_records),
                        "inconclusive": sum(r["verdict"] == "INCONCLUSIVE" for r in req_records),
                        "details": [
                            {
                                "name": r["name"],
                                "verdict": r["verdict"],
                                "gaps": r["gaps"],
                                "current": r["current"],
                                "answer_hit": r["answer_hit"],
                            }
                            for r in req_records
                        ],
                    },
                    "exploratory": {
                        "generated": len(plan.exploratory),
                        "suite_eligible": len(eligible_exp),
                        "preflight": plan.summary["exploratory"]["preflight"] if plan.summary["exploratory"] else None,
                        "questions": [r["question"] for r in plan.exploratory],
                        "execution": {
                            "executed": len(exp_records),
                            "search_hits": sum(
                                all(r["candidates"]) and bool(r["current"] and r["context"]) for r in exp_records
                            ),
                            "pass": sum(r["verdict"] == "PASS" for r in exp_records),
                            "inconclusive": sum(r["verdict"] == "INCONCLUSIVE" for r in exp_records),
                        },
                    },
                }

        try:
            if with_qwen:
                import runtime

                with runtime.models():
                    execute_modes()
            else:
                execute_modes()
        finally:
            app.db.db.close()

        write(out / "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print("OUT:", out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--with-qwen", action="store_true")
    args = parser.parse_args()
    run_benchmark(with_qwen=args.with_qwen)
