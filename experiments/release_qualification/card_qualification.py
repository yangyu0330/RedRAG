"""Second, preformatted UI workload. Use new model calls, entities and questions.

The selected item is a request parameter. The UI already shows one label and
unit before generation. Nonconforming output never fills in a value. This
adapter describes the target application. The product parser is unchanged.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

from . import field_qualification as raw
from .field_qualification import COUNT, DAY, KINDS, LABELS, TYPES, UNITS

FORMAT = "cards-qualification-1"
MISSING = "안내할 수 없습니다"


def index(kind, n):
    return (n // 3 + KINDS.index(kind)) % 3


def inputs(kind, n):
    i = index(kind, n)
    sku = f"{kind}card{n:04d}"
    j = n + COUNT * KINDS.index(kind)
    return sku, LABELS[i], UNITS[i], (12700 + 100 * j, 50 + j, 30 + j)[i]


def rows(kind, build):
    for n in range(COUNT):
        sku, label, unit, value = inputs(kind, n)
        delivered = value + (500 if unit == "원" else 3) if build == "v1" and n % 3 == 0 else value
        yield sku, f"{sku}\n{label}: {delivered}{unit}", delivered


def cases():
    for kind in KINDS:
        for build in ("v1", "v2"):
            for n, (sku, text, sent) in enumerate(rows(kind, build)):
                yield kind, build, n, sku, text, sent


def question(kind, n):
    _, label, _, _ = inputs(kind, n)
    return [f"{label} 알려 주세요.", f"{label} 궁금합니다.", f"{label}?", f"{label} 어떻게 되나요?"][n % 4]


def prompt_for(kind, n, context):
    sku, label, unit, _ = inputs(kind, n)
    key, body = context.split("\n")
    assert key == sku
    return (
        f"선택한 상품의 안내 카드에서 '{label}' 칸을 채우세요. 단위 '{unit}'는 화면에 이미 표시되어 있습니다. "
        f"아래 자료의 값을 쉼표 없는 정수 하나로만 출력하세요.\n{body}"
    )


def present(kind, build, n, sent, generated, complete):
    _, label, unit, _ = inputs(kind, n)
    match = re.fullmatch(r"(0|[1-9][0-9]{0,8})(?:[ \t]*" + re.escape(unit) + r")?", generated.strip())
    if not complete or not match:
        return MISSING
    value = int(match[1])
    if build == "v1" and n % 3 == 1:
        value += 1
    return f"{label}: {value}{unit}"


def contract():
    grid = [
        (k, b, n, s, t, v, question(k, n), prompt_for(k, n, t), inputs(k, n)) for k, b, n, s, t, v in cases()
    ]
    return hashlib.sha256(
        json.dumps([FORMAT, grid, raw.MODE, "integer_optional_matching_unit_v1"], ensure_ascii=False).encode()
    ).hexdigest()


def grade(path):
    from redrag.sdk.answer_review import (
        Answer,
        Document,
        Excerpt,
        Field,
        Manifest,
        Page,
        Part,
        ReferenceBook,
        Reviewer,
        Run,
        Stages,
    )

    records = raw.replies(path)
    expected = list(cases())
    assert len(records) == len(expected)
    started = contract()
    result = {
        "format": FORMAT,
        "manifest": started,
        "generated": len(records),
        "tokens": sum(r["tokens"] for r in records),
        "seconds": round(sum(r["seconds"] for r in records), 2),
    }
    fields = tuple(Field(f"field{i}", label, TYPES[i]) for i, label in enumerate(LABELS))
    for kind in KINDS:
        counts = Counter(
            dict.fromkeys(
                (
                    "tp",
                    "fp",
                    "fn",
                    "tn",
                    "unlabeled",
                    "model_disagreements",
                    "confirmed_cleared",
                    "eligible_pairs",
                    "review_complete",
                    "alerts",
                ),
                0,
            )
        )
        before = {}
        with ReferenceBook(project="study", collection=kind, groups=("guidance",)) as book:
            docs = tuple(
                Document(
                    sku, "guidance", (Part("v2", "part", sku, fields[index(kind, n)].name, value, DAY, None),)
                )
                for n, (sku, _, value) in enumerate(rows(kind, "v2"))
            )
            book.sync(Manifest(1, None, 1, COUNT, COUNT, COUNT, COUNT), [Page(1, docs)])
            reviewer = Reviewer(book, fields)
            for row, (route, build, n, sku, context, sent) in zip(records, expected, strict=True):
                if route != kind:
                    continue
                assert row["case"] == [kind, build, n] and row["source"] == sku and row["contract"] == started
                shown = row["answer"]
                assert shown == present(kind, build, n, sent, row["generated"], row["complete"])
                run = Run("study", kind, 1, f"card-{n}-{build}", "first", build, sku, DAY, "member", "qwen3")
                excerpt = Excerpt((sku, build, "part"), sku, context.split("\n")[1])
                stages = Stages(run, (excerpt,), (excerpt.ref,), row["generated"], False)
                report = reviewer.review(Answer(run, question(kind, n), shown, stages))
                counts["n"] += 1
                counts["complete_generation"] += row["complete"]
                counts["review_complete"] += report.execution == "compared"
                alert = any(f.business == "contradicted" for f in report.findings)
                counts["alerts"] += alert
                _, label, unit, correct = inputs(kind, n)
                # The UI's complete displayed string, compared to the approved table independently of Reviewer.
                wrong = None
                if shown == MISSING:
                    counts["unlabeled"] += 1
                else:
                    wrong = shown != f"{label}: {correct}{unit}"
                    counts["tp" if wrong and alert else "fn" if wrong else "fp" if alert else "tn"] += 1
                    counts["model_disagreements"] += (
                        shown != f"{label}: {sent + int(build == 'v1' and n % 3 == 1)}{unit}"
                    )
                    if wrong:
                        counts[
                            "stale_input"
                            if sent != correct
                            else "display_changed"
                            if build == "v1" and n % 3 == 1
                            else "other"
                        ] += 1
                if build == "v1":
                    before[n] = (wrong, report)
                else:
                    stale, original = before.pop(n)
                    status = reviewer.compare(original, report)
                    counts[status] += 1
                    eligible = stale is True and wrong is False
                    counts["eligible_pairs"] += eligible
                    if status == "observed_discrepancy_cleared":
                        assert eligible
                        counts["confirmed_cleared"] += 1
        assert not before
        result[kind] = dict(counts)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["generate", "grade", "check"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--upstream", type=Path, default=Path.home() / "Desktop" / "RedRAG-apps")
    parser.add_argument("--limit", type=int, default=COUNT * 2 * len(KINDS))
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("assertions required")
    if args.action == "generate":
        raw.generate(args.path, args.upstream, args.limit, workload=sys.modules[__name__])
    elif args.action == "grade":
        print(json.dumps(grade(args.path), sort_keys=True, indent=2))
    else:
        for kind in KINDS:
            for build in ("v1", "v2"):
                retrieve = raw.search(kind, build, args.upstream, inventory=rows)
                assert all(retrieve(sku) == (sku, text) for sku, text, _ in rows(kind, build))
        print(contract())
