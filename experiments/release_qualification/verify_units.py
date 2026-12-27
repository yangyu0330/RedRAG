"""Offline consistency checks on aggregate counts. No raw data or model required."""

from collections import Counter

from redrag.sdk.answer_review.units import DIAGNOSTIC_REVISION

from . import (
    conversation,
    natural_units,
    particles,
    prompt_controls,
    repeated_unit,
    response_limits,
    unit_prompt,
    unit_review,
)
from . import field_qualification as base

# Immutable v5 experiments are replayed under their recorded reviewer.
# Newer grammar runs have a separate paired audit on the same corpus hashes.
HISTORICAL_GRAMMAR = "korean-fields-5"


def _sum(rows):
    return sum(map(Counter, rows), Counter())


def verify_paired(data, historical):
    assert data["format"] == unit_review.FORMAT and data["grammar"] == HISTORICAL_GRAMMAR
    assert data["diagnostics"] == DIAGNOSTIC_REVISION
    assert data["original"]["score"] == historical
    a, b = data["original"], data["intervention"]
    assert a["corpus"] != b["corpus"] and len(a["corpus"]) == len(b["corpus"]) == 64
    for run, variant in ((a, base), (b, unit_prompt)):
        assert run["score"]["manifest"] == variant.contract()
        assert set(run["routes"]) == set(base.KINDS)
        assert _sum(run["routes"].values()) == Counter(run["total"])
        assert run["total"]["total"] == run["score"]["generated"] == 1008
        summary, measured = run["sdk_summary"], Counter(run["total"])
        for metric, observed in (
            ("records", "total"),
            ("compared", "execution_compared"),
            ("held", "execution_partial"),
            ("missing_units", "final_bare"),
            ("model_missing_units", "raw_bare"),
            ("unexpected_units", "final_unexpected_unit"),
            ("model_unexpected_units", "raw_unexpected_unit"),
            ("display_unit_additions", "display_supplied_unit"),
            ("numeric_checks", "numeric_only"),
            ("numeric_input_matches", "numeric_same_input"),
            ("numeric_differences", "numeric_different_reference"),
            ("numeric_version_checks", "numeric_stale_input"),
        ):
            assert summary[metric] == measured[observed]
        for kind in base.KINDS:
            row = Counter(run["routes"][kind])
            score = Counter(run["score"][kind])
            assert all(type(v) is int and v >= 0 for group in (row, score) for v in group.values())
            assert row["total"] == row["generated_complete"] == score["complete_generation"] == 336
            for phase in ("raw", "final"):
                assert (
                    row[f"{phase}_repeated_unit"] <= row[f"{phase}_unexpected_unit"] <= row[f"{phase}_other"]
                )
                assert (
                    sum(row[f"{phase}_{s}"] for s in ("field", "quantity", "bare", "other")) == row["total"]
                )
            assert row["raw_bare"] == row["final_bare"] + row["display_supplied_unit"]
            assert row["numeric_only"] == row["final_bare"] == score["omitted_units"]
            assert row["numeric_same_reference"] + row["numeric_different_reference"] == row["numeric_only"]
            assert row["numeric_same_input"] <= row["numeric_only"] <= row["execution_partial"]
            assert row["execution_partial"] == row["held_first"] + row["held_recheck"]
            assert (
                row["execution_partial"]
                == row["held_clean"] + row["held_old_input"] + row["held_display_fault"]
            )
            assert row["execution_compared"] == score["review_complete"]
            assert row["execution_compared"] + row["execution_partial"] == row["total"]
            assert sum(score[k] for k in ("tp", "tn", "fp", "fn", "unlabeled")) == row["total"]
            assert score["n"] == row["total"]
            assert score["correct"] == score["tn"] + score["fp"]
            assert score["incorrect"] == score["tp"] + score["fn"]
            assert (
                row["business_alerts"]
                == score["alerts"]
                == score["tp"] + score["fp"] + score["alerts_on_unlabeled"]
            )
            assert (
                score["confirmed_cleared"]
                <= score["alerts_cleared"]
                <= score["eligible_pairs"]
                <= score["tp"]
            )
            assert score["eligible_pairs"] + score["incomplete_pairs"] <= score["n"] // 2
            # These two frozen corpora have independent labels for exactly the
            # completed responses. This does not hold for arbitrary prose.
            assert row["execution_partial"] == score["unlabeled"] and score["alerts_on_unlabeled"] == 0
            assert score["fp"] == score["fn"] == 0
    old, new = Counter(a["total"]), Counter(b["total"])
    assert old["raw_bare"] == 692 and old["display_supplied_unit"] == 112
    assert old["numeric_only"] == old["numeric_same_input"] == old["execution_partial"] == 580
    assert old["numeric_different_reference"] == old["numeric_stale_input"] == old["held_old_input"] == 122
    # For this fixed intervention, a loss of coverage or an all-held run
    # cannot satisfy the stated improvement, even if every subtotal matches.
    assert new["execution_compared"] > old["execution_compared"]
    for kind in base.KINDS:
        before, after = a["score"][kind], b["score"][kind]
        assert after["review_complete"] >= before["review_complete"]
        assert after["tp"] > 0 and after["tn"] > 0
    transitions = Counter(data["matched"])
    assert transitions.total() == 1008
    for state, execution in (("held", "execution_partial"), ("compared", "execution_compared")):
        assert sum(transitions[f"{state}_to_{x}"] for x in ("held", "compared")) == old[execution]
        assert sum(transitions[f"{x}_to_{state}"] for x in ("held", "compared")) == new[execution]
    hints = Counter(data["old_hints"])
    assert hints.total() == old["numeric_only"]
    for key, counter in (("equal", "numeric_same_reference"), ("different", "numeric_different_reference")):
        assert sum(hints[f"{key}_to_{v}"] for v in ("held", "alert", "no_alert")) == old[counter]
    assert hints["equal_to_held"] + hints["different_to_held"] == transitions["held_to_held"]
    assert transitions["compared_to_held"] == 0
    assert hints["different_to_alert"] == old["numeric_different_reference"]
    assert hints["equal_to_alert"] == 0
    assert new["business_alerts"] == old["business_alerts"] + hints["different_to_alert"]
    assert new["execution_partial"] == new["final_repeated_unit"] and new["final_bare"] == 0
    assert sum(b["score"][k]["confirmed_cleared"] for k in base.KINDS) == 335
    print("Korean holds, original and regenerated", old["execution_partial"], new["execution_partial"])


def verify_controls(data):
    assert data["format"] == prompt_controls.FORMAT
    n = len(prompt_controls.selected())
    assert data["unique_requests"] == n and data["additional_calls"] == n * len(prompt_controls.VARIANTS)
    assert set(data["raw_outputs"]) == {"original", "new", *prompt_controls.VARIANTS}
    for key, run in data["raw_outputs"].items():
        if key in prompt_controls.VARIANTS:
            assert run["manifest"] == prompt_controls.Controls(key).contract() and run["tokens"] > 0
            assert len(run["corpus"]) == 64
        assert set(run["routes"]) == set(base.KINDS)
        assert _sum(run["routes"].values()) == Counter(run["total"])
        for vals in run["routes"].values():
            group = Counter(vals)
            assert group["total"] == group["complete"] == n // 3
            assert sum(group[k] for k in ("bare", "quantity", "field", "other")) == group["total"]
            assert 0 <= group["number_changed"] <= group["total"] - group["other"]
            assert 0 <= group["comma"] <= group["total"] - group["bare"] - group["other"]
        old, current = (Counter(data["raw_outputs"][v]["total"]) for v in ("original", key))
        assert old["same_text"] == old["total"] == n
        assert current["bare_to_unit"] <= old["bare"] and current["unit_to_bare"] <= current["bare"]
        if not old["other"] and not current["other"]:
            assert current["bare"] == old["bare"] - current["bare_to_unit"] + current["unit_to_bare"]
    print("Prompt control cases", n, "additional calls", data["additional_calls"])


def verify_particles(data, controls):
    assert data["format"] == particles.FORMAT and data["manifest"] == particles.contract()
    assert data["repeated_corpus"] == controls["raw_outputs"]["repeat"]["corpus"]
    assert len(data["corpus"]) == 64 and data["tokens"] > 0
    assert data["affected"] == 504 and data["held_affected"] == 231
    n = data["additional_calls"]
    assert n == len(particles.cases()) == 72
    old = Counter(data["original"]["total"])
    assert old["total"] == old["same_text"] == n
    for key in ("original", "repeat", "corrected"):
        rows = data[key]["routes"]
        assert set(rows) == {"sqlite", "vectors"}
        counts = Counter(data[key]["total"])
        assert _sum(rows.values()) == counts
        for group in rows.values():
            assert group["total"] == group["complete"] == n // 2
            assert sum(group.get(x, 0) for x in ("bare", "field", "quantity", "other")) == n // 2
        if not old["other"] and not counts["other"]:
            assert counts["bare"] == old["bare"] + counts["unit_to_bare"] - counts["bare_to_unit"]
    print(
        "Single-particle changes", n, "raw omissions", old["bare"], data["corrected"]["total"].get("bare", 0)
    )


SERIES = {
    "sentences": (natural_units, natural_units.FORMAT),
    "neutral": (natural_units.Neutral, natural_units.FORMAT + "-neutral"),
    "fresh": (conversation.Fresh, conversation.FORMAT),
}


def verify_sentences(prior, current, *, series, interim=None):
    workload, fmt = SERIES[series]
    assert prior["grammar"] == "korean-fields-3"
    if interim is not None:
        assert interim["grammar"] == "korean-fields-4"
    assert current["format"] == fmt
    runs = (prior, interim, current) if interim is not None else (prior, current)
    _verify_groups(workload, runs)


def verify_guided(prior, current):
    assert prior["grammar"] == current["grammar"]
    assert prior["format"] == conversation.FORMAT and current["format"] == conversation.FORMAT + "-guided"
    assert prior["manifest"] == conversation.Fresh.contract() and current["corpus"] != prior["corpus"]
    assert list(conversation.Guided.cases()) == list(conversation.Fresh.cases())
    for name, group in current["counts"].items():
        assert all(group[k] == prior["counts"][name][k] for k in ("total", "stale", "current"))
    _verify_groups(conversation.Guided, (current,))


def verify_literal(prior, current):
    assert current["format"] == conversation.FORMAT + "-replay"
    assert prior["grammar"] == current["grammar"] and prior["format"] == natural_units.FORMAT + "-neutral"
    assert all(prior[k] == current[k] for k in ("manifest", "tokens", "seconds", "corpus"))
    shapes = Counter(current["shapes"])
    assert shapes.total() == prior["counts"]["all"]["total"]
    assert shapes["original_label"] == prior["counts"]["all"]["labeled"]
    assert shapes["incomplete"] + shapes["unresolved"] == current["counts"]["all"]["unlabeled"]
    for key, group in current["counts"].items():
        old = Counter(prior["counts"][key])
        for metric in ("total", "stale", "complete", "compared", "no_claim", "question_uncovered"):
            assert Counter(group)[metric] == old[metric]
    _verify_groups(natural_units.Neutral, (current,))


def _verify_groups(workload, runs):
    current = runs[-1]
    assert current["grammar"] == HISTORICAL_GRAMMAR
    assert current["manifest"] == workload.contract()
    validation = Counter(current["counts"]["evaluation"])
    assert validation["tp"] > 0 and validation["tn"] > 0
    assert validation["compared"] >= runs[0]["counts"]["evaluation"].get("compared", 0)
    splits = ("development", "evaluation") if workload is natural_units else ("evaluation",)
    for data in runs:
        assert all(data[k] == current[k] for k in ("corpus", "tokens", "seconds", "manifest", "format"))
        groups = data["counts"]
        total = Counter(groups["all"])
        assert total["total"] == len(list(workload.cases())) == 240 * len(splits)
        assert all(type(v) is int and v >= 0 for group in groups.values() for v in group.values())
        for names in (base.KINDS, [c[2] for c in natural_units.COLUMNS], splits):
            assert _sum(groups[k] for k in names) == total
            for name in names:
                scores = Counter(groups[name])
                n = scores["total"]
                assert scores["compared"] <= scores["complete"] <= n == total["total"] // len(names)
                assert n - scores["complete"] <= scores["unlabeled"]
                assert scores["current"] == scores["stale"] == n // 2
                assert scores["held"] + scores["compared"] == scores["labeled"] + scores["unlabeled"] == n
                assert scores["correct"] == scores["tn"] + scores["fp"] + scores["held_correct"]
                assert scores["incorrect"] == scores["tp"] + scores["fn"] + scores["held_wrong"]
                assert scores["correct"] + scores["incorrect"] == scores["labeled"]
                assert (
                    scores["held_correct"]
                    + scores["held_wrong"]
                    + scores["unlabeled"]
                    - scores["unlabeled_compared"]
                    == scores["held"]
                )
                assert (
                    scores["question_uncovered"] + scores["no_claim"] - scores["uncovered_and_no_claim"]
                    <= scores["held"]
                )
                assert scores["exact_claim"] <= scores["labeled"]
                assert scores["unlabeled_compared"] <= min(scores["unlabeled"], scores["compared"])
                assert scores["unlabeled_alerts"] <= scores["unlabeled"]
                assert scores["held_wrong_alerts"] <= scores["held_wrong"]
                assert scores["held_correct_alerts"] <= scores["held_correct"]
                for k in (
                    "total",
                    "repeated_entity",
                    "correct",
                    "incorrect",
                    "unlabeled",
                    "disagrees_with_input",
                ):
                    assert scores[k] == runs[0]["counts"][name].get(k, 0)
        print(data["format"], data["grammar"], "compared", total["compared"], "held", total["held"])


def verify_limits(result, neutral):
    assert result["format"] == response_limits.FORMAT
    assert result["original"] == neutral["corpus"]
    scores = neutral["counts"]["all"]
    n = result["selected"]
    assert n == scores["total"] - scores["complete"]
    assert set(result["limits"]) == {str(v) for v in response_limits.LIMITS}
    for limit, run in result["limits"].items():
        assert run["grammar"] == HISTORICAL_GRAMMAR
        assert len(run["manifest"]) == len(run["corpus"]) == 64
        row, review = Counter(run["total"]), Counter(run["review"])
        assert 0 <= row["same_text"] <= row["same_prefix"] <= n
        assert row["length"] + row["stopped"] == review["total"] == n
        assert row["stopped"] == review["complete"] >= review["compared"]
        assert review["compared"] + review["held"] == n
        literal = Counter(run["literal_review"])
        assert all(literal[k] == review[k] for k in ("total", "compared", "complete", "held"))
        assert literal["labeled"] + literal["unlabeled"] == n
        assert (
            literal["tp"] + literal["tn"] + literal["fn"] + literal["fp"] + literal["unlabeled_compared"]
            == review["compared"]
        )
        print("Token limit", limit, "completed", row["stopped"], "of", n)


def verify_repeated(result, parent):
    n = len(repeated_unit.sample())
    variants = repeated_unit.VARIANTS
    assert result["format"] == repeated_unit.FORMAT
    assert result["parent"] == parent["corpus"]
    assert result["unique_inputs"] == n // 2 == 6 and result["additional_calls"] == n * len(variants)
    assert set(result["runs"]) == {"initial", *variants}
    initial = Counter(result["runs"]["initial"])
    assert initial["generated_doubled"] == parent["total"]["raw_repeated_unit"] == 2
    assert initial["answer_doubled"] == parent["total"]["final_repeated_unit"] == 1
    assert initial["same_text"] == n and initial["now_exact"] == 0
    for name, run in result["runs"].items():
        if name in variants:
            assert run["manifest"] == repeated_unit.Probe(name).contract() and len(run["corpus"]) == 64
        row = Counter(run)
        assert row["total"] == row["complete"] == n
        assert row["initially_doubled"] == initial["generated_doubled"]
        assert 0 <= row["now_exact"] <= min(row["initially_doubled"], row["generated_matches_source"])
        assert row["bare"] + row["quantity"] + row["field"] + row["other"] == n
        assert row["generated_doubled"] <= row["other"]
        assert row["generated_matches_source"] <= row["quantity"] + row["field"] - row["number_changed"]
        assert row["answer_doubled"] <= row["generated_doubled"]
        assert row["answer_matches_source"] <= row["generated_matches_source"]
    print(
        "Repeated unit, distinct inputs",
        result["unique_inputs"],
        "additional calls",
        result["additional_calls"],
    )


def verify(load):
    paired = load("unit-review.json")
    verify_paired(paired, load("answers-reviewed.json"))
    verify_repeated(load("repeated-unit.json"), paired["intervention"])
    controls = load("prompt-controls.json")
    verify_controls(controls)
    verify_particles(load("question-particles.json"), controls)
    corpora = set()
    for name in SERIES:
        current = load(name + "-reviewed.json")
        verify_sentences(
            load(name + "-prior.json"),
            current,
            interim=load(name + "-interim.json"),
            series=name,
        )
        corpora.add(current["corpus"])
    assert len(corpora) == 3
    verify_guided(load("fresh-reviewed.json"), load("fresh-guided.json"))
    neutral = load("neutral-reviewed.json")
    verify_literal(neutral, load("neutral-literal.json"))
    verify_limits(load("response-limits.json"), neutral)
