"""Post-hoc owner-approved alias. Keep this out of the held-out evaluation."""

import argparse
import json
from collections import Counter
from pathlib import Path

from . import dialogue_eval, natural_units

ALIAS = {"이용권 유효 기간": ("이용권의 유효 기간",)}


def replay(name, cache, frozen):
    test = dialogue_eval.reference(name)
    baseline = dialogue_eval.evaluate(name, cache)
    assert baseline["summary"]["corpus"] == frozen["corpus"]
    assert baseline["summary"]["counts"] == frozen["after"]["counts"]
    old = dict(zip((row[:3] for row in test.cases()), baseline["outcomes"], strict=True))
    changes = Counter()

    def literal(kind, n, answer, complete):
        code, col, _ = test.inputs(kind, n)
        labels = (col[0], *ALIAS.get(col[0], ()))
        possible = {dialogue_eval.literal(code, (label, *col[1:]), answer, complete) for label in labels}
        possible.discard(None)
        assert len(possible) <= 1
        return next(iter(possible), None)

    def observe(case, outcomes):
        _, prior = old.pop(case)
        compared = bool(outcomes["compared"])
        if prior in ("alert", "clear"):
            assert compared and outcomes["tp" if prior == "alert" else "tn"]
        elif compared:
            assert test.inputs(case[0], case[2])[1][0] in ALIAS
            assert outcomes["exact_claim"] and outcomes["tp"] + outcomes["tn"] == 1
            changes["added_alerts" if outcomes["tp"] else "added_matches"] += 1
        else:
            assert not outcomes["tp"] and not outcomes["tn"]

    path = cache / (dialogue_eval.SERIES[name][0] + ".jsonl")
    result = natural_units.grade_cases(path, test, "alias-replay-1", literal, observe=observe, aliases=ALIAS)
    assert not old and result["corpus"] == frozen["corpus"]
    assert result["grammar"] == frozen["after"]["grammar"]
    counts = result["counts"]["all"]
    before = frozen["after"]["counts"]["all"]["compared"]
    assert before + sum(changes.values()) == counts["compared"]
    return dict(changes, before=before, after=counts["compared"], held=counts["held"])


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("--cache", type=Path, default=Path(".cache"))
    parser.add_argument("--study", type=Path, default=Path(__file__).parent / "results/dialogue-results.json")
    args = parser.parse_args()
    study = json.loads(args.study.read_text(encoding="utf8"))
    for series in ("support_small", "support_large"):
        print(series, replay(series, args.cache, study[series]))
