"""Offline reproducible breakdown of the 266 Korean dialogue holds and alias preview.

Reads preserved .cache/*.jsonl files strictly read-only. Checked-in JSON stores
only closed hold codes, integer counters, and SHA-256 hashes — no raw answers,
product IDs, field names, or business values.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from redrag.sdk.answer_review import (
    HOLD_REASONS,
    Document,
    Excerpt,
    Field,
    Manifest,
    Page,
    Part,
    ReferenceBook,
    Reviewer,
    Run,
    diagnose_holds,
    preview_aliases,
)
from redrag.sdk.answer_review.fields import GRAMMAR_REVISION

from . import dialogue_eval, natural_units
from . import field_qualification as base

FORMAT = "korean-holds-audit-1"
UNGUIDED = (
    "development",
    "second_model",
    "new_questions",
    "both_new",
    "support_small",
    "support_large",
)
ALIAS_SERIES = ("support_small", "support_large")
ALIAS = {"이용권 유효 기간": ("이용권의 유효 기간",)}
EXISTING_TEXT_ISSUES = ("extra_text", "different_code", "unapproved_limit")


def _review_series(name: str, cache: Path):
    fname, _, _ = dialogue_eval.SERIES[name]
    workload = dialogue_eval.reference(name)
    path = cache / (fname + ".jsonl")
    records = base.replies(path)
    expected = list(workload.cases())
    assert len(records) == len(expected)
    columns = getattr(workload, "COLUMNS", natural_units.COLUMNS)
    fields = tuple(Field(f"field{i}", col[0], col[2]) for i, col in enumerate(columns))
    reports = []
    alias_summary: dict | None = None
    merged_before_holds: Counter[str] = Counter()
    merged_after_holds: Counter[str] = Counter()
    preview_totals: Counter[str] = Counter()
    for kind in base.KINDS:
        with ReferenceBook(project="sentences", collection=kind, groups=("terms",)) as book:
            docs = tuple(
                Document(
                    sku,
                    "terms",
                    (Part("v2", "part", sku, fields[n % len(fields)].name, price, base.DAY, None),),
                )
                for n, (sku, _, price) in enumerate(workload.rows(kind, "v2"))
            )
            count = len(docs)
            book.sync(Manifest(1, None, 1, count, count, count, count), [Page(1, docs)])
            reviewer = Reviewer(book, fields)
            answers = []
            for row, (route, build, n, sku, text, _sent) in zip(records, expected, strict=True):
                if route != kind:
                    continue
                q = workload.question(kind, n)
                conditions = getattr(workload, "MODEL", "qwen3")
                run = Run(
                    "sentences", kind, 1, f"case-{n}", "first", build, sku, base.DAY, "member", conditions
                )
                excerpt = Excerpt((sku, build, "part"), sku, text)
                answer = base.observed_answer(run, q, row, excerpt)
                reports.append(reviewer.review(answer))
                answers.append(answer)
            if name in ALIAS_SERIES:
                preview = preview_aliases(reviewer, answers, ALIAS)
                s = preview.summary()
                for key in (
                    "total",
                    "before_compared",
                    "after_compared",
                    "before_held",
                    "after_held",
                    "unchanged_compared",
                    "changed_existing",
                    "newly_compared",
                    "newly_supported",
                    "newly_contradicted",
                    "still_held",
                ):
                    preview_totals[key] += s[key]
                merged_before_holds.update(s["before_holds"])
                merged_after_holds.update(s["after_holds"])
    if name in ALIAS_SERIES:
        alias_summary = {
            **{k: preview_totals[k] for k in sorted(preview_totals)},
            "before_holds": {
                code: merged_before_holds[code] for code in HOLD_REASONS if merged_before_holds[code]
            },
            "after_holds": {
                code: merged_after_holds[code] for code in HOLD_REASONS if merged_after_holds[code]
            },
        }
    summary = diagnose_holds(reports)
    return {
        "corpus": hashlib.sha256(path.read_bytes()).hexdigest(),
        **summary,
    }, alias_summary


def build(cache: Path, study_path: Path) -> dict:
    raw_study = study_path.read_bytes()
    study = json.loads(raw_study.decode("utf8"))
    series_out: dict[str, dict] = {}
    reason_totals: Counter[str] = Counter()
    total = compared = held = 0
    alias_preview: dict[str, dict] = {}
    alias_totals: Counter[str] = Counter()
    alias_before_holds: Counter[str] = Counter()
    alias_after_holds: Counter[str] = Counter()

    for name in UNGUIDED:
        entry, preview = _review_series(name, cache)
        assert entry["corpus"] == study[name]["corpus"]
        series_out[name] = entry
        total += entry["total"]
        compared += entry["compared"]
        held += entry["held"]
        reason_totals.update(entry["reasons"])
        if preview is not None:
            alias_preview[name] = preview
            for key, value in preview.items():
                if type(value) is int:
                    alias_totals[key] += value
            alias_before_holds.update(preview["before_holds"])
            alias_after_holds.update(preview["after_holds"])

    existing_issue_total = sum(reason_totals[k] for k in EXISTING_TEXT_ISSUES)
    other_holds = held - existing_issue_total
    return {
        "format": FORMAT,
        "grammar": GRAMMAR_REVISION,
        "study_sha256": hashlib.sha256(raw_study).hexdigest(),
        "series": series_out,
        "totals": {
            "total": total,
            "compared": compared,
            "held": held,
            "existing_text_issue": existing_issue_total,
            "other_holds": other_holds,
            "reasons": {code: reason_totals[code] for code in HOLD_REASONS if reason_totals[code]},
        },
        "alias_preview": {
            "series": alias_preview,
            "totals": {
                **{k: alias_totals[k] for k in sorted(alias_totals)},
                "before_holds": {
                    code: alias_before_holds[code] for code in HOLD_REASONS if alias_before_holds[code]
                },
                "after_holds": {
                    code: alias_after_holds[code] for code in HOLD_REASONS if alias_after_holds[code]
                },
            },
        },
    }


def _check_preview_block(block: dict):
    assert block["total"] == block["before_compared"] + block["before_held"]
    assert block["total"] == block["after_compared"] + block["after_held"]
    assert block["changed_existing"] == 0
    assert block["before_compared"] == block["unchanged_compared"] + block["changed_existing"]
    assert block["before_held"] == block["newly_compared"] + block["still_held"]
    assert block["newly_compared"] == block["newly_supported"] + block["newly_contradicted"]
    assert block["before_compared"] + block["newly_compared"] == block["after_compared"]
    assert set(block["before_holds"]) <= set(HOLD_REASONS)
    assert set(block["after_holds"]) <= set(HOLD_REASONS)
    assert sum(block["before_holds"].values()) == block["before_held"]
    assert sum(block["after_holds"].values()) == block["after_held"]


def verify(audit_data: dict, study_data: dict):
    assert audit_data["format"] == FORMAT
    assert audit_data["grammar"] == "korean-fields-8"
    assert set(audit_data["series"]) == set(UNGUIDED)
    agg_reasons: Counter[str] = Counter()
    agg_total = agg_compared = agg_held = 0
    for name in UNGUIDED:
        entry = audit_data["series"][name]
        frozen = study_data[name]
        counts = frozen["after"]["counts"]["all"]
        assert entry["corpus"] == frozen["corpus"]
        assert entry["total"] == counts["total"]
        assert entry["compared"] == counts["compared"]
        assert entry["held"] == counts["held"]
        assert entry["total"] == entry["compared"] + entry["held"]
        assert set(entry["reasons"]) <= set(HOLD_REASONS)
        assert sum(entry["reasons"].values()) == entry["held"]
        for issue in EXISTING_TEXT_ISSUES:
            assert entry["reasons"].get(issue, 0) == counts.get(issue, 0), (name, issue)
        agg_total += entry["total"]
        agg_compared += entry["compared"]
        agg_held += entry["held"]
        agg_reasons.update(entry["reasons"])

    totals = audit_data["totals"]
    assert totals["total"] == agg_total == 960
    assert totals["compared"] == agg_compared == 694
    assert totals["held"] == agg_held == 266
    existing = sum(agg_reasons[k] for k in EXISTING_TEXT_ISSUES)
    assert totals["existing_text_issue"] == existing == 94
    assert totals["other_holds"] == agg_held - existing == 172
    assert sum(totals["reasons"].values()) == 266
    assert dict(agg_reasons) == totals["reasons"]

    preview = audit_data["alias_preview"]
    assert set(preview["series"]) == set(ALIAS_SERIES)
    for name in ALIAS_SERIES:
        block = preview["series"][name]
        _check_preview_block(block)
        assert block["before_compared"] == audit_data["series"][name]["compared"]
        assert block["before_held"] == audit_data["series"][name]["held"]
    ptot = preview["totals"]
    _check_preview_block(ptot)
    assert ptot["before_compared"] == 139 and ptot["after_compared"] == 169
    assert ptot["newly_supported"] == 15 and ptot["newly_contradicted"] == 15
    assert ptot["still_held"] == 71
    print(
        f"Korean holds breakdown {totals['total']}: compared {totals['compared']}, "
        f"held {totals['held']} ({totals['existing_text_issue']} existing + {totals['other_holds']} other)"
    )
    print(
        f"Alias preview (post-hoc) {ptot['total']}: {ptot['before_compared']} -> {ptot['after_compared']} "
        f"(+{ptot['newly_supported']} match, +{ptot['newly_contradicted']} alert, "
        f"{ptot['changed_existing']} changed, {ptot['still_held']} still held)"
    )


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--cache", type=Path, default=Path(".cache"))
    parser.add_argument("--study", type=Path, default=Path(__file__).parent / "results/dialogue-results.json")
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "results/dialogue-holds.json")
    args = parser.parse_args()
    if args.build:
        data = build(args.cache, args.study)
        args.output.write_text(
            json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf8"
        )
        verify(data, json.loads(args.study.read_text("utf8")))
        return
    if args.verify:
        verify(json.loads(args.output.read_text("utf8")), json.loads(args.study.read_text("utf8")))
        return
    parser.error("Specify --build or --verify")


if __name__ == "__main__":
    main()
