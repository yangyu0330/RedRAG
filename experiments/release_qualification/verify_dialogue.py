"""Audit the frozen v5/v7/v8 replays without storing model output or business values."""

import re
from collections import Counter

from . import dialogue, dialogue_eval
from .field_qualification import KINDS

VERSIONS = {"before": 5, "interim": 7, "after": 8}
STATES = {"held", "partial_alert", "clear", "alert"}


def transitions(result):
    expected = Counter()
    trial = dialogue_eval.reference(result["series"])
    for kind, _, n, _, _, sent in trial.cases():
        _, column, approved = trial.inputs(kind, n)
        expected[kind] += 1
        expected[column[2]] += 1
        expected["stale" if sent != approved else "current"] += 1
    seen = set()
    counts = {k: Counter() for k in VERSIONS}
    for truth, first, middle, last, n in result["pairs"]:
        key = truth, first, middle, last
        assert key not in seen and type(n) is int and n > 0
        seen.add(key)
        assert truth in ("wrong", "right", "unknown")
        for version, outcome in zip(VERSIONS, key[1:], strict=True):
            assert outcome in STATES
            c = counts[version]
            c["total"] += n
            compared = outcome in ("clear", "alert")
            c["compared" if compared else "held"] += n
            if truth == "unknown":
                c["unlabeled"] += n
                c["unlabeled_compared"] += n * compared
                c["unlabeled_alerts"] += n * (outcome in ("alert", "partial_alert"))
            else:
                c["labeled"] += n
                c["incorrect" if truth == "wrong" else "correct"] += n
                if compared:
                    predicted = outcome == "alert"
                    event = (
                        ("tp" if predicted else "fn") if truth == "wrong" else ("fp" if predicted else "tn")
                    )
                    c[event] += n
                else:
                    held = "held_wrong" if truth == "wrong" else "held_correct"
                    c[held] += n
                    c[held + "_alerts"] += n * (outcome == "partial_alert")
    for version, epoch in VERSIONS.items():
        assert result[version]["grammar"] == f"korean-fields-{epoch}"
        grouped = result[version]["counts"]
        recorded = Counter(grouped["all"])
        assert recorded["total"] == sum(expected[k] for k in KINDS)
        assert all(recorded[key] == expected[key] for key in ("stale", "current"))
        assert all(type(n) is int and n >= 0 for n in recorded.values())
        assert (
            sum(recorded[k] for k in ("extra_text", "different_code", "unapproved_limit")) <= recorded["held"]
        )
        assert recorded["total"] == recorded["stale"] + recorded["current"]
        assert recorded["compared"] <= recorded["complete"] <= recorded["total"]
        for k in (
            "total",
            "compared",
            "held",
            "tp",
            "fp",
            "tn",
            "fn",
            "incorrect",
            "correct",
            "unlabeled",
            "unlabeled_compared",
            "unlabeled_alerts",
            "labeled",
            "held_correct",
            "held_wrong",
            "held_wrong_alerts",
            "held_correct_alerts",
        ):
            assert counts[version][k] == recorded[k], (version, k)
        units = {col[2] for col in trial.COLUMNS}
        assert set(grouped) == {"all", *KINDS, *units}
        for subs in (KINDS, units):
            totals = Counter()
            for k in subs:
                row = grouped[k]
                assert row["total"] == expected[k]
                assert all(type(n) is int and n >= 0 for n in row.values())
                assert row["total"] == row.get("held", 0) + row.get("compared", 0)
                totals.update(row)
            assert totals == recorded
    return counts


def verify(study):
    assert set(study) == set(dialogue_eval.SERIES)
    for name, (_, _, model) in dialogue_eval.SERIES.items():
        result = study[name]
        assert set(result) == {
            "series",
            "format",
            "model",
            "model_sha256",
            "manifest",
            "corpus",
            "labels",
            "pairs",
            "tokens",
            "seconds",
            *VERSIONS,
        }
        assert type(result["tokens"]) is int and result["tokens"] > 0
        assert type(result["seconds"]) in (int, float) and result["seconds"] > 0
        assert result["series"] == name and result["format"] == dialogue_eval.FORMAT
        assert result["model"] == model and result["model_sha256"] == dialogue.MODELS[model]
        assert result["manifest"] == dialogue_eval.reference(name).contract()
        for k in ("corpus", "labels"):
            assert re.fullmatch("[a-f0-9]{64}", result[k])
        counts = transitions(result)
        print(
            name,
            counts["before"]["compared"],
            "->",
            counts["after"]["compared"],
            "of",
            counts["after"]["total"],
        )
    assert len({r["corpus"] for r in study.values()}) == len(study)
    for original, mode in (("new_questions", "guided_large"), ("both_new", "guided_small")):
        left, right = (dialogue_eval.reference(k) for k in (original, mode))
        assert left.MODEL == right.MODEL and left.MAX_TOKENS == right.MAX_TOKENS
        assert list(left.cases()) == list(right.cases())
        for k, _, n, _, source, _ in left.cases():
            assert left.question(k, n) == right.question(k, n)
            assert left.prompt_for(k, n, source) != right.prompt_for(k, n, source)
