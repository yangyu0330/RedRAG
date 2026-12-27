"""Reproduce the diagnosis on original answers and a paired local prompt intervention.

The original field qualification still labels the answers. This second pass
keeps model text distinct from the rendered reply, recomputes all comparisons
using the SDK, and checks the unit-only metadata against the application records.
No source text or customer identifier is exported.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from redrag.core import answer_review as wire
from redrag.sdk.answer_review import (
    Document,
    Excerpt,
    Field,
    Manifest,
    Page,
    Part,
    ReferenceBook,
    Reviewer,
    Run,
    summarize_units,
)
from redrag.sdk.answer_review.fields import GRAMMAR_REVISION
from redrag.sdk.answer_review.projection import project
from redrag.sdk.answer_review.units import DIAGNOSTIC_REVISION

from . import field_qualification as base
from . import unit_prompt

FORMAT = "korean-unit-audit-1"
KINDS, N = base.KINDS, base.COUNT
NEW_CASES = {"old_input": 0, "display_fault": 1}


def shape(s, label, unit):
    """Independent application labels. A string of digits has NO unit."""
    s = s.strip()
    if re.fullmatch(r"[0-9]+", s):
        return "bare"
    value = r"([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\s*" + re.escape(unit) + r"\.?"
    if re.fullmatch(value, s):
        return "quantity"
    if re.fullmatch(re.escape(label) + r"\s*[:：]\s*" + value, s):
        return "field"
    return "other"


def records(path, variant):
    data = base.replies(path)
    assert len(data) == 2 * N * len(KINDS)
    digest = variant.contract()
    for item, key in zip(data, base.cases(), strict=True):
        k, b, n, sku, _text, sent = key
        assert item["case"] == [k, b, n] and item["source"] == sku and item["contract"] == digest
        assert type(item["complete"]) is bool and item["seconds"] >= 0 and item["tokens"] > 0
        assert item["answer"] == base.present(k, b, n, sent, item["generated"], item["complete"])
        yield key, item


def _group(b, n):
    if b == "v1":
        for label, remainder in NEW_CASES.items():
            if n % 3 == remainder:
                return label
    return "clean"


def _same(a, b):
    return "equal" if a == b else "different"


def _evaluate(book, kind, examples, outcomes, branch):
    i = KINDS.index(kind)
    label, unit = base.LABELS[i], base.UNITS[i]
    field = Field("field", label, base.TYPES[i])
    docs = tuple(
        Document(sku, "guidance", (Part("v2", "part", sku, "field", correct, base.DAY, None),))
        for sku, _, correct in base.rows(kind, "v2")
    )
    book.sync(Manifest(1, None, 1, N, N, N, N), [Page(1, docs)])
    reviewer = Reviewer(book, (field,))
    for (k, b, n, sku, text, sent), item in examples:
        if k != kind:
            continue
        raw, final = item["generated"], item["answer"]
        _, _, _, correct = base.inputs(k, n)
        run = Run("study", k, 1, f"item-{n}-{b}", "first", b, sku, base.DAY, "member", "qwen3")
        passage = Excerpt((sku, b, "part"), sku, text)
        review = reviewer.review(base.observed_answer(run, base.question(k, n), item, passage))
        dto = project(review)
        raw_form, shown = shape(raw, label, unit), shape(final, label, unit)
        if not item["complete"]:
            assert review.execution == "not_reviewed" and not dto["claims"]
            raw_form = shown = "incomplete"
        facts = Counter(["total", f"raw_{raw_form}", f"final_{shown}", f"execution_{review.execution}"])
        facts["generated_complete"] = int(item["complete"])
        facts["model_text_changed"] = int(raw != final)
        facts["display_supplied_unit"] = int(raw_form == "bare" and shown == "field")
        facts["business_alerts"] = sum(f.business == "contradicted" for f in review.findings)
        if review.execution != "compared":
            facts[f"held_{_group(b, n)}"] = 1
            facts["held_first" if b == "v1" else "held_recheck"] = 1
        note = dto.get("unit_review")
        # Preserve the historical labeler's "other" bucket. Independently
        # count a doubled unit without treating it as a usable quantity.
        duplicated = (
            rf"(?:{re.escape(label)}\s*[:：]\s*)?(?:[0-9]+|[0-9]{{1,3}}(?:,[0-9]{{3}})+)"
            rf"\s*{re.escape(unit)}\s*{re.escape(unit)}\.?"
        )
        if item["complete"]:
            for phase, side, value in (("raw", "model", raw), ("final", "final", final)):
                if note and note[side] == "unexpected":
                    facts[f"{phase}_unexpected_unit"] = 1
                if re.fullmatch(duplicated, value.strip()):
                    facts[f"{phase}_repeated_unit"] = 1
                    assert note and note[side] == "unexpected" and note["reason"] == "unit_mismatch"
                    assert all(
                        note[k] == "unknown" for k in ("business", "model_to_final", "input", "source")
                    )
        if shown == "bare":
            assert not dto["claims"] and dto["execution"] == "partial" and dto["gaps"] == 1
            assert note and note["final"] == "missing" and note["model"] == "missing"
            assert note["reason"] == "numbers_only" and raw == final
            number = int(final)
            assert note["business"] == _same(number, correct)
            assert note["input"] == _same(number, sent)
            assert note["model_to_final"] == "equal"
            assert note["source"] == ("same_part" if b == "v2" else "other_version")
            facts["numeric_only"] = 1
            facts["numeric_same_input"] = int(number == sent)
            facts["numeric_same_reference"] = int(number == correct)
            facts["numeric_different_reference"] = int(number != correct)
            facts["numeric_stale_input"] = int(sent != correct)
        elif raw_form == "bare" and shown == "field":
            assert note and note["model"] == "missing" and note["final"] == "explicit"
            assert note["model_to_final"] == _same(int(raw), sent + 1)
        # Run the same public counters over signed-report-shaped records, in
        # particular checking that numeric hints cannot inflate true alarms.
        summary = wire.counts(
            {
                "frozen": {"answer_review": {"member": {"fields": 1, "prose": "off", "disclosure": False}}},
                "cases": [
                    {
                        "identity_id": "member",
                        "observations": {
                            "answer_review": {
                                "status": "reviewed",
                                "received": item["complete"],
                                "fields": dto,
                            }
                        },
                    }
                ],
            }
        )
        assert summary["business"] == facts["business_alerts"]
        assert summary["numeric_checks"] == facts["numeric_only"]
        assert summary["numeric_differences"] == facts["numeric_different_reference"]
        assert (k, b, n) not in outcomes
        outcomes[k, b, n] = facts
        branch.update(facts)
        yield review


def evaluate(path, variant):
    examples = list(records(path, variant))
    outcomes = {}
    routes = {}
    totals = Counter()
    batch = Counter()
    for k in KINDS:
        with ReferenceBook(project="study", collection=k, groups=("guidance",)) as book:
            branch = Counter()
            batch.update(summarize_units(_evaluate(book, k, examples, outcomes, branch)))
            assert branch["total"] == 2 * N
            routes[k] = dict(branch)
            totals.update(branch)
    score = base.grade(path, include_quantity=True) if variant is base else unit_prompt.grade(path)
    assert totals["execution_compared"] == sum(score[k]["review_complete"] for k in KINDS)
    assert totals["final_bare"] == sum(score[k]["omitted_units"] for k in KINDS)
    assert batch["records"] == totals["total"]
    assert batch["compared"] == totals["execution_compared"]
    assert batch["held"] == totals["execution_partial"]
    assert batch["numeric_input_matches"] == totals["numeric_same_input"]
    assert batch["numeric_differences"] == totals["numeric_different_reference"]
    assert batch["numeric_version_checks"] == totals["numeric_stale_input"]
    return {
        "corpus": hashlib.sha256(path.read_bytes()).hexdigest(),
        "sdk_summary": dict(batch),
        "routes": routes,
        "total": dict(totals),
        "score": score,
    }, outcomes


def compare(original, intervention=None):
    first, left = evaluate(original, base)
    result = {
        "format": FORMAT,
        "grammar": GRAMMAR_REVISION,
        "diagnostics": DIAGNOSTIC_REVISION,
        "original": first,
    }
    if intervention is not None:
        second, right = evaluate(intervention, unit_prompt)
        assert left.keys() == right.keys()
        matched = Counter()
        old_hints = Counter()
        for k, old in left.items():
            a = "compared" if old["execution_compared"] else "held"
            b = "compared" if right[k]["execution_compared"] else "held"
            matched[f"{a}_to_{b}"] += 1
            if old["numeric_only"]:
                hint = "different" if old["numeric_different_reference"] else "equal"
                outcome = "held" if b == "held" else "alert" if right[k]["business_alerts"] else "no_alert"
                old_hints[f"{hint}_to_{outcome}"] += 1
        result.update(intervention=second, matched=dict(matched), old_hints=dict(old_hints))
    return result


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("original", type=Path)
    parser.add_argument("--intervention", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.original, args.intervention), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
