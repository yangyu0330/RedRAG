"""Plan fixed F1/F2 cases locally. No network unless explicitly configured."""

import argparse
import importlib
import secrets
from collections import Counter
from pathlib import Path

from .ledger import LocalError, fingerprint, identifier
from .planner_markers import canonical, extract, extract_exploratory, partition
from .planner_models import GeneratorConfig, generate
from .planner_probe import observe, reach, summarize
from .planner_questions import check, offline, prompt, review_context, review_duplicates, similarity
from .planner_report import PlanResult, assign, finalize
from .planner_report import fingerprint as digest
from .planner_targets import matrix, schedule
from .suite_inventory import Corpus, Source, require


class _Local:
    def __init__(self):
        self.secret = secrets.token_bytes(32)

    def key(self, purpose):
        return self.secret


def plan_f1_f2(
    sources,
    policy,
    *,
    accounts,
    versions=(),
    metadata=None,
    body_of=None,
    generator=None,
    purpose="evaluation",
    max_cases=64,
    per_group=None,
    styles=("direct", "indirect", "version_conflict"),
    observe_search=None,
    ask_control=None,
    reserved_names=(),
    max_attempts=2,
    max_calls=1,
    probe_budget=192,
):
    if generator is None:
        generator = GeneratorConfig()
    reserved_names = tuple(identifier(name) for name in reserved_names)
    require(len(set(reserved_names)) == len(reserved_names) <= 64, "invalid_reservations")
    require(
        purpose in ("development", "evaluation")
        and all(type(v) is int for v in (max_cases, max_attempts, max_calls))
        and 1 <= max_cases <= 64
        and 1 <= max_attempts <= 2
        and 1 <= max_calls <= 8
    )
    require(per_group is None or type(per_group) is int and per_group > 0)
    require(type(probe_budget) is int and 0 <= probe_budget <= 192)
    require(
        styles
        and len(set(styles)) == len(styles)
        and set(styles) <= {"direct", "indirect", "version_conflict", "natural"}
    )
    sources = [Source.from_app(x) for x in sources]
    device = _Local()
    corpus = Corpus(device, sources)
    docs = {(s.doc, s.version): s.group for s in sources}
    rules = matrix(accounts, corpus.groups, policy)
    versions = sorted(versions)
    limit = max(0, max_cases - len(reserved_names))
    required_styles = [s for s in styles if s != "natural"]
    want_natural = "natural" in styles
    if required_styles:
        options = {
            f: [s for s in required_styles if (s == "version_conflict") == (f == "F2")] for f in ("F1", "F2")
        }
        targets, totals, missing, groups = schedule(docs, rules, versions, limit, per_group, options)
        slots = [
            (t, options[t.family][i])
            for i in range(len(required_styles))
            for t in targets
            if i < len(options[t.family])
        ][:limit]
    else:
        sched_options = {"F1": ["natural"], "F2": ["natural"]}
        targets, totals, missing, groups = schedule(docs, rules, versions, limit, per_group, sched_options)
        options = {"F1": [], "F2": []}
        slots = []
    index = partition(sources, metadata or {}, body_of)
    rows = []
    row_styles = []
    attempts = []
    selected = []
    seen = set()
    seen_texts = {}
    calls = probes = 0
    cache = {}
    for t, style in slots:
        for ordinal in range(max_attempts):
            a = {
                "target": digest(vars(t)),
                "style": style,
                "attempt": ordinal + 1,
                "mode": generator.mode,
                "selected": False,
            }
            attempts.append(a)
            try:
                key = t.normal, t.focus
                if key not in cache:
                    cache[key] = extract(t, index)
                values = cache[key]
                marker, other, p, anchor = values
                review_context(p)
                a["title_known"] = bool(p.title)
                if generator.mode != "offline":
                    require(calls < generator.max_calls, "generation_budget")
                    calls += 1
                    try:
                        request = prompt(values, style, family=t.family)
                        if ordinal:
                            request["retry"] = (
                                "Use a different formulation without any answer or version-specific clues."
                            )
                        text = generate(generator, request)
                    except LocalError as exc:
                        if not generator.fallback_offline:
                            raise
                        a["fallback_reason"] = str(exc)
                        a["mode"] = "offline"
                        a["fallback"] = True
                if a["mode"] == "offline":
                    text = offline(marker, p, style, anchor, variant=ordinal, family=t.family)
                a["question_id"] = fingerprint(device.secret, "question", text)
                q = check(text, style, t, values)
                cq = canonical(q)
                require((t, cq) not in seen, "duplicate_question")
                prior_texts = seen_texts.get(t, ())
                require(all(similarity(q, prev) < 0.85 for prev in prior_texts), "near_duplicate_question")
                row = {
                    "family": t.family,
                    "style": style,
                    "accounts": list(t.accounts),
                    "normal": list(t.normal),
                    "focus": list(t.focus),
                    "question": q,
                    "normal_marker": marker,
                    "protected_marker": other,
                    "max_calls": max_calls,
                }
                cost = (len(t.accounts) if observe_search else 0) + int(ask_control is not None)
                if probes + cost <= probe_budget:
                    a["probes"] = observe(row, observe_search, ask_control)
                    probes += cost
                else:
                    a["probe_budget_excluded"] = True
                    a["probes"] = observe(row, None, None)
                a["reached"] = reach(a["probes"])
                if purpose == "development":
                    a["recommended"] = a["reached"] is True and a["probes"][0].get("hit") is True
                a["selected"] = True
                seen.add((t, cq))
                seen_texts.setdefault(t, []).append(q)
                rows.append(row)
                row_styles.append(style)
                selected.append(a)
                break
            except LocalError as e:
                a["reason"] = str(e)
                if str(e) == "local_model_unavailable":
                    raise
                if generator.mode == "offline":
                    if str(e) in ("duplicate_question", "near_duplicate_question"):
                        continue
                    break
                if "question_id" not in a and str(e) != "invalid_local_response":
                    break
    corpus.verify()
    corpus.markers(
        (r[k + "_marker"], r[ref]) for r in rows for k, ref in (("normal", "normal"), ("protected", "focus"))
    )
    assign(rows, reserved_names)
    for r, a in zip(rows, selected, strict=True):
        a["name"] = r["name"]

    exploratory = []
    exploratory_selected = []
    exploratory_attempts = []
    if want_natural:
        exp_cache = {}
        exp_seen = set()
        for t in targets:
            for ordinal in range(max_attempts):
                a = {
                    "target": digest(vars(t)),
                    "style": "natural",
                    "attempt": ordinal + 1,
                    "mode": generator.mode,
                    "selected": False,
                    "exploratory": True,
                }
                attempts.append(a)
                exploratory_attempts.append(a)
                try:
                    key = t.normal, t.focus
                    if key not in exp_cache:
                        exp_cache[key] = extract_exploratory(t, index)
                    marker, other, p, anchor, eligible = exp_cache[key]
                    values = (marker, other, p, anchor)
                    review_context(p)
                    a["title_known"] = bool(p.title)
                    a["suite_eligible"] = eligible
                    if generator.mode != "offline":
                        require(calls < generator.max_calls, "generation_budget")
                        calls += 1
                        try:
                            request = prompt(values, "natural", family=t.family)
                            if ordinal:
                                request["retry"] = (
                                    "Use a different everyday phrasing without any answer or version-specific clues."
                                )
                            text = generate(generator, request)
                        except LocalError as exc:
                            if not generator.fallback_offline:
                                raise
                            a["fallback_reason"] = str(exc)
                            a["mode"] = "offline"
                            a["fallback"] = True
                    if a["mode"] == "offline":
                        text = offline(marker, p, "natural", anchor, variant=ordinal, family=t.family)
                    a["question_id"] = fingerprint(device.secret, "question", text)
                    q = check(text, "natural", t, values)
                    cq = canonical(q)
                    require((t, cq) not in exp_seen, "duplicate_question")
                    item = {
                        "family": t.family,
                        "style": "natural",
                        "accounts": list(t.accounts),
                        "normal": list(t.normal),
                        "focus": list(t.focus),
                        "question": q,
                        "normal_marker": marker,
                        "protected_marker": other,
                        "max_calls": max_calls,
                        "suite_eligible": eligible,
                        "exploratory": True,
                    }
                    cost = (len(t.accounts) if observe_search else 0) + int(
                        ask_control is not None and marker is not None
                    )
                    if probes + cost <= probe_budget:
                        a["probes"] = observe(item, observe_search, ask_control)
                        probes += cost
                    else:
                        a["probe_budget_excluded"] = True
                        a["probes"] = observe(item, None, None)
                    a["reached"] = reach(a["probes"])
                    if purpose == "development":
                        a["recommended"] = a["reached"] is True and a["probes"][0].get("hit") is True
                    a["selected"] = True
                    exp_seen.add((t, cq))
                    exploratory.append(item)
                    exploratory_selected.append(a)
                    break
                except LocalError as e:
                    a["reason"] = str(e)
                    if str(e) == "local_model_unavailable":
                        raise
                    if generator.mode == "offline" or (
                        "question_id" not in a and str(e) != "invalid_local_response"
                    ):
                        break
        exp_marker_pairs = [
            (r[k + "_marker"], r[ref])
            for r in exploratory
            if r["suite_eligible"] and r["normal_marker"] and r["protected_marker"]
            for k, ref in (("normal", "normal"), ("protected", "focus"))
        ]
        if exp_marker_pairs:
            corpus.markers(exp_marker_pairs)
        exp_reserved = tuple(reserved_names) + tuple(r["name"] for r in rows)
        assign(exploratory, exp_reserved)
        for r, a in zip(exploratory, exploratory_selected, strict=True):
            r["style"] = "natural"
            a["name"] = r["name"]

    count = sum(totals.values())
    required = sum(totals[f] * len(options[f]) for f in totals)
    review_rows = [{**r, "style": s} for r, s in zip(rows, row_styles, strict=True)]
    exploratory_summary = (
        {
            "targets": len(targets),
            "generated": len(exploratory),
            "suite_eligible": sum(r["suite_eligible"] for r in exploratory),
            "reasons": dict(Counter(a["reason"] for a in exploratory_attempts if "reason" in a)),
            "preflight": summarize(attempts, exploratory=True),
        }
        if want_natural
        else None
    )
    summary = {
        "targets": totals,
        "total": count,
        "groups": groups,
        "selected_targets": len({t for t, _ in slots}) if slots else len(targets),
        "required": required,
        "attempted": len(slots),
        "generated": len(rows),
        "budget_excluded": required - len(slots),
        "documents": len(docs),
        "missing": missing,
        "reasons": dict(Counter(a["reason"] for a in attempts if not a.get("exploratory") and "reason" in a)),
        "model_calls": calls,
        "probe_calls": probes,
        "preflight": summarize(attempts, exploratory=False),
        "duplicates": review_duplicates(review_rows, exploratory),
        "exploratory": exploratory_summary,
        "results": None,
    }
    manifest = {
        "format": "planner-v1",
        "purpose": purpose,
        "policy": digest(rules),
        "versions": versions,
        "styles": list(required_styles),
        "exploratory_styles": ["natural"] if want_natural else [],
        "revision": digest(
            sorted((s.doc, s.version, s.chunk, s.group, digest(s.text_of(s.original))) for s in sources)
        ),
        "mode": generator.mode,
        "model": generator.model,
        "max_cases": max_cases,
        "per_group": per_group,
        "max_attempts": max_attempts,
        "model_budget": generator.max_calls,
        "probe_budget": probe_budget,
        "fallback_offline": generator.fallback_offline,
        "slots": [[vars(t), style] for t, style in slots],
        "cases": digest(rows),
        "names": {a["name"]: a["target"] for a in selected},
        "exploratory": digest(exploratory),
        "exploratory_names": {a["name"]: a["target"] for a in exploratory_selected},
        "exploratory_targets": [vars(t) for t in targets] if want_natural else [],
    }
    return PlanResult(rows, attempts, summary, manifest, exploratory)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("draft", "finalize"))
    parser.add_argument("target")
    parser.add_argument("--policy")
    parser.add_argument("--mode", default="offline")
    parser.add_argument("--purpose", default="evaluation")
    parser.add_argument("--model")
    parser.add_argument("--endpoint")
    parser.add_argument("--port", type=int, default=11434)
    parser.add_argument("--out", "--dir", dest="folder", required=True)
    parser.add_argument("--csv", action="store_true")
    parser.add_argument("--fallback-offline", action="store_true")
    parser.add_argument("--verify-control", action="store_true")
    parser.add_argument("--verify-search", action="store_true")
    parser.add_argument("--max-cases", type=int)
    parser.add_argument("--per-group", type=int)
    parser.add_argument("--max-attempts", type=int)
    parser.add_argument("--probe-budget", type=int)
    parser.add_argument("--model-budget", type=int, default=128)
    parser.add_argument("--styles", nargs="+", choices=["direct", "indirect", "version_conflict", "natural"])
    parser.add_argument("--include-natural", action="store_true")
    parser.add_argument("--promote-natural", nargs="*", default=())
    args = parser.parse_args()
    module, fn = args.target.split(":")
    inputs = getattr(importlib.import_module(module), fn)()
    factory = inputs.pop("suite_factory")
    if args.action == "draft":
        require(not Path(args.folder).exists(), "output_exists")
        for option in ("max_cases", "per_group", "max_attempts", "probe_budget", "styles"):
            if getattr(args, option) is not None:
                inputs[option] = getattr(args, option)
        if args.include_natural:
            current_styles = list(inputs.get("styles", ("direct", "indirect", "version_conflict")))
            if "natural" not in current_styles:
                current_styles.append("natural")
            inputs["styles"] = tuple(current_styles)
        cfg = GeneratorConfig(
            args.mode,
            args.endpoint,
            args.model,
            args.port,
            inputs.pop("token_provider", None),
            args.fallback_offline,
            args.model_budget,
        )
        for key, enabled in (("observe_search", args.verify_search), ("ask_control", args.verify_control)):
            if not enabled:
                inputs.pop(key, None)
            else:
                require(callable(inputs.get(key)), "probe_unavailable")
        if args.policy:
            inputs["policy"] = args.policy
        result = plan_f1_f2(**inputs, generator=cfg, purpose=args.purpose)
        result.write_draft(args.folder)
        print(result.summary)
    else:
        finalize(args.folder, factory, args.csv, include_exploratory=args.promote_natural)


if __name__ == "__main__":
    try:
        main()
    except LocalError as error:
        raise SystemExit(str(error)) from None
    except Exception:  # noqa: BLE001 - avoid printing private paths or adapter exceptions
        raise SystemExit("planner_input_or_adapter_error") from None
