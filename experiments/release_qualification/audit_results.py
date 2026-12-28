"""Fail if the checked-in release evidence is incomplete or uses inconsistent denominators.

Run from the repository root. Only the shipped aggregates and source code are
needed. This checks consistency and the frozen labels, not the original runs.
"""

from __future__ import annotations

import ast
import hashlib
import json
import statistics
from collections import Counter
from pathlib import Path

from . import card_qualification, field_qualification, hold_audit, verify_dialogue, verify_units
from .comparison import BUILDS, EXPECTED, FAMILIES, counts

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE.parents[1] / "examples" / "policy_chatbot"
RESULTS = HERE / "results"


def load(file):
    return json.loads((RESULTS / file).read_text("utf-8-sig"))


def verify_policy(run):
    assert set(run["setups"]) == set(FAMILIES)
    assert run["omitted"]["stage"] == "candidates"
    for data, builds, partial in ((run, BUILDS, False), (run["omitted"], ("normal", "fault"), True)):
        rows = data["records"]
        expected = {(a, f, b) for a, families in FAMILIES.items() for f in families for b in builds}
        assert len(rows) == data["checks"] == len(expected)
        assert {(r["app"], r["family"], r["build"]) for r in rows} == expected
        assert data["requests"] == sum(r["calls"] for r in rows)
        assert data["tokens"] == sum(r["tokens"] for r in rows)
        assert data["unknown"] == sum(r["unknown"] for r in rows) == 0
        for row in rows:
            fault = row["build"] == "fault"
            assert row["expected"] == fault
            assert row["complete"] == (not partial)
            assert (not partial and not row["gaps"]) or (partial and "candidates_missing" in row["gaps"])
            assert row["comparison"] == (
                "held" if partial else "not_observed" if row["build"] == "fixed" else "no_baseline"
            )
            assert row["verdict"] == ("FAIL" if fault else "INCONCLUSIVE" if partial else "PASS")
            assert row["redrag"] is (True if fault else None if partial else False)
            assert set(row["stages"]) - {"answer"} == (set(EXPECTED[row["family"]]) if fault else set())
            assert bool(row["model_call_numbers"]) == ("model" in row["stages"])
            assert all(1 <= call <= row["calls"] for call in row["model_call_numbers"])
            assert row["tokens"] > 0 and row["seconds"] > 0
        measured = counts(rows)
        assert data["totals"] == (measured["redrag"] if partial else measured)
    baseline = run["replay"]
    script = (HERE / "assertions.cjs").read_bytes().replace(b"\r\n", b"\n")
    assert baseline["assertion_sha256"] == hashlib.sha256(script).hexdigest()
    assert baseline["checks"] == len(run["records"]) * 2 and baseline["additional_model_calls"] == 0
    assert baseline["exit"] == 100 and baseline["promptfoo"] == "0.126.0"
    for method in ("rules", "output"):
        assert baseline["totals"][method] == run["totals"][method]
    print("Policy comparison", run["checks"], run["totals"])
    print("Missing candidates", run["omitted"]["checks"], run["omitted"]["totals"])
    print("Fixed pairs", sum(r["comparison"] == "not_observed" for r in run["records"]))
    for app, startup in run["setups"].items():
        rows = [r for r in run["records"] if r["app"] == app]

        def median(k, sample=rows):
            return round(statistics.median(r[k] for r in sample), 3)

        print(
            app,
            startup,
            "configuration median",
            median("configure_seconds"),
            "execution median",
            median("seconds"),
        )
    for family in EXPECTED:
        rows = [r for r in run["records"] if r["family"] == family and r["expected"]]
        print(
            family,
            "faults",
            len(rows),
            "detected from output",
            sum(r["output"] for r in rows),
            "detected with policy & evidence",
            sum(r["redrag"] for r in rows),
        )


def verify_repeat(run, previous):
    """A second run of the very same cases is a regression check, not more samples."""
    assert run["revisions"] == previous["revisions"] and run["packages"] == previous["packages"]
    assert run["replay"]["test_inputs_sha256"] == previous["replay"]["test_inputs_sha256"]
    assert run["replay"]["totals"] == previous["replay"]["totals"]

    def stable(record):
        return {k: v for k, v in record.items() if k not in ("seconds", "configure_seconds")}

    for part, prior in ((run, previous), (run["omitted"], previous["omitted"])):
        assert part["checks"] == prior["checks"] and part["totals"] == prior["totals"]
        assert list(map(stable, part["records"])) == list(map(stable, prior["records"]))
    print("Repeat matched", run["checks"] + run["omitted"]["checks"])


def verify_answers():
    initial, revised, cards = (
        load(f) for f in ("answers-initial.json", "answers-reviewed.json", "cards.json")
    )
    assert initial["manifest"] == revised["manifest"] == field_qualification.contract()
    assert cards["manifest"] == card_qualification.contract()
    assert initial["tokens"] == revised["tokens"] and initial["seconds"] == revised["seconds"]
    for item in (initial, revised, cards):
        values = [item[k] for k in ("faq", "sqlite", "vectors")]
        assert all(v["n"] == 336 and v["complete_generation"] == 336 for v in values)
        for v in values:
            assert sum(v[k] for k in ("tp", "fp", "tn", "fn", "unlabeled")) == v["n"]
            assert v["confirmed_cleared"] <= v["eligible_pairs"] <= v["tp"]
            assert v["review_complete"] <= v["n"] - v["unlabeled"]
            if item is cards:
                assert v["display_changed"] == v["stale_input"] == 56
                assert v["eligible_pairs"] + v["no_previous_discrepancy"] == v["n"] // 2
                assert v["review_complete"] + v["unlabeled"] == v["n"]
            else:
                assert v["eligible_pairs"] + v["incomplete_pairs"] <= v["n"] // 2
                # Counter omits labels with zero observations in the original run.
                assert v.get("incorrect", 0) == v["tp"] + v["fn"]
                assert v.get("correct", 0) == v["tn"] + v["fp"]
        assert item["generated"] == 1008
        keys = ("tp", "fp", "tn", "fn", "unlabeled", "review_complete", "confirmed_cleared")
        print(item["format"], {k: sum(v[k] for v in values) for k in keys})


def source_size(path):
    return sum(
        bool(line.strip()) and not line.strip().startswith(("#", "//"))
        for line in path.read_text("utf8").splitlines()
    )


def verify_hands(wheel, prefix=""):
    for module, filename in (("bot", "practice.json"), ("workflow", "graph.json")):
        run = load(prefix + filename)
        assert run["model"] == "qwen3-8b" and run["image"] and run["wheel"] == wheel
        assert run["timings"]["restart_https_and_resync"] > 0
        if module == "bot":
            assert run["document_ids"] == 10000 and run["initial_pages"] == 128
            assert run["application"] == "practice"
        else:
            assert run["application"] == "workflow" and run["document_ids"] == 10
        assert run["changed_pages"] in range(1, 6)
        failed, fixed, incomplete = run["paths"]
        assert failed["build"] != fixed["build"] and not failed["gaps"] and not fixed["gaps"]
        assert "candidates_missing" in incomplete["gaps"]
        assert failed["verdict"] == "FAIL" and set(failed["stages"]) == {"context", "model", "answer"}
        assert fixed["verdict"] == "PASS" and fixed["comparison"] == "not_observed"
        assert incomplete["verdict"] == "INCONCLUSIVE" and incomplete["comparison"] == "held"
        assert all(r["tokens"] > 0 for r in run["paths"])
        tree = ast.parse((EXAMPLES / (module + ".py")).read_text("utf8"))
        hooks = Counter(
            c.func.attr
            for c in ast.walk(tree)
            if isinstance(c, ast.Call)
            and isinstance(c.func, ast.Attribute)
            and isinstance(c.func.value, ast.Name)
            and c.func.value.id == "audit"
        )
        print(prefix + module, "audit call sites", sum(hooks.values()), dict(hooks))
        print("measured seconds on the test PC", run["timings"])
    print("Practice configuration lines", source_size(EXAMPLES / "practice.py"))
    print("Promptfoo assertion lines", source_size(HERE / "assertions.cjs"))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Use Python with assertions enabled")
    policy = load("policy.json")
    verify_policy(policy)
    verify_repeat(policy, load("policy-previous.json"))
    verify_answers()
    verify_units.verify(load)
    dialogue_study = load("dialogue-results.json")
    verify_dialogue.verify(dialogue_study)
    hold_audit.verify(load("dialogue-holds.json"), dialogue_study)
    verify_hands(policy["wheel"])
    updated = load("units-practice.json")["wheel"]
    assert len(updated) == 64 and bytes.fromhex(updated).hex() == updated
    verify_hands(updated, prefix="units-")
