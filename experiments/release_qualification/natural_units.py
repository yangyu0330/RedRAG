"""A second, prospectively specified Korean single-field experiment.

Unmodified responses, new entities, mixed units on every retrieval path. The
application oracle is deliberately independent from RedRAG and can abstain.
First half for development and second half sealed for evaluation. No cloud API.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

from . import field_qualification as base

FORMAT = "korean-sentences-1"
# label, unit, schema type, topic, subject and object particles, question
COLUMNS = (
    ("택배 요금", "원", "KRW", "은", "이", "을", "몇 원인가요"),
    ("최대 주문 수량", "개", "items", "은", "이", "을", "몇 개인가요"),
    ("예약 변경 기한", "일", "calendar_days", "은", "이", "을", "며칠인가요"),
    ("처리 소요 기간", "영업일", "business_days", "은", "이", "을", "몇 영업일인가요"),
    ("보증 기간", "개월", "months", "은", "이", "을", "몇 개월인가요"),
)
BATCH = 8 * len(COLUMNS)
PER_ROUTE = BATCH * 4
INSTRUCTION = (
    "안내 자료를 참고해 문의에 한국어 한 문장으로 간단히 답해주세요. "
    "항목명과 수치, 단위를 함께 알려주세요. 상품 코드를 반복할 필요는 없습니다."
)


def inputs(kind, n):
    col = n % len(COLUMNS)
    offset = n // len(COLUMNS) + 13 * base.KINDS.index(kind)
    value = (1750 + 125 * offset, 3 + offset % 57, 7 + offset % 18, 2 + offset % 12, 6 + offset % 29)[col]
    sku = f"order{kind}{n + 5100}"
    return sku, COLUMNS[col], value


def question(kind, n):
    sku, (label, unit, _, topic, subject, obj, how), _ = inputs(kind, n)
    return (
        f"{sku}의 {label}{topic}?",
        f"{sku} {label}{obj} 알려 주세요.",
        f"{sku} 문의입니다. {label}{subject} 어떻게 되죠?",
        f"{sku} {label}{topic} {how}?",
        f"{sku}의 {label} 확인해 주세요.",
        f"{sku} {label} 알려 줄 수 있나요?",
        f"{sku}의 {label}{obj} {unit} 단위로 알려 주세요.",
        f"{sku} {label}{subject} 궁금합니다.",
        f"{sku} {label} 확인 부탁합니다.",
        f"{sku}의 {label}{topic} 어떻게 되나요?",
        f"{sku} {label} 알려줘.",
        f"{sku} 문의입니다. {label} {how}?",
        f"{sku} {label}{obj} 알려 주실 수 있을까요?",
        f"{sku} {label}{subject} 궁금해요.",
        f"{sku} {label} 확인 부탁드려요.",
        f"{sku}의 {label}{topic} {unit} 단위로 알려주세요.",
    )[n // len(COLUMNS) % 16]


def rows(kind, build):
    for n in range(PER_ROUTE):
        sku, (label, unit, *_), value = inputs(kind, n)
        sent = value + (250 if unit == "원" else 2) if build == "v1" else value
        digits = f"{sent:,}" if (n + base.KINDS.index(kind)) % 2 else str(sent)
        yield sku, f"{sku} {label}: {digits}{unit}", sent


def cases():
    # Each sentence form is asked of both stale and current data on disjoint
    # entities. The second half uses different questions from development.
    for split in range(2):
        for kind in base.KINDS:
            for b, build in enumerate(("v1", "v2")):
                block = split + b * 2
                for n, (sku, text, sent) in enumerate(rows(kind, build)):
                    if n // BATCH == block:
                        yield kind, build, n, sku, text, sent


def prompt_for(kind, n, context):
    return INSTRUCTION + "\n" + context


def present(kind, build, n, sent, generated, complete):
    return generated


def label_answer(kind, n, text, complete):
    """Strict independent full-sentence oracle. No expected number in this expression."""
    if not complete:
        return None
    sku, (label, unit, _, topic, subject, *_), _ = inputs(kind, n)
    label = r"[ \t]*".join(map(re.escape, label.split()))
    heading = rf"(?:{re.escape(sku)}(?:의)?[ \t]+)?{label}(?:[ \t]*(?:{topic}|{subject}|[:：])[ \t]*|[ \t]+)"
    digits = r"(0|[1-9][0-9]{0,14}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,4})"
    value = digits + r"[ \t]*" + re.escape(unit)
    tail = r"(?:[ \t]*(?:입니다|이에요|예요|이다))?[.!]?"
    match = re.fullmatch(rf"(?:{heading})?{value}{tail}", text.strip())
    return int(match[1].replace(",", "")) if match else None


def contract():
    grid = [(k, b, n, s, t, v, inputs(k, n), question(k, n)) for k, b, n, s, t, v in cases()]
    spec = [FORMAT, base.MODE, 0, 28, False, INSTRUCTION, "identity", grid]
    return hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()


class Neutral:
    """Repeat the unseen half without asking for a unit, a format, or a length."""

    instruction = "아래 안내 자료를 참고해 사용자의 질문에 한국어로 답해주세요."
    rows = staticmethod(rows)
    question = staticmethod(question)
    present = staticmethod(present)

    @staticmethod
    def cases():
        return (r for r in cases() if r[2] // BATCH % 2 == 1)

    @staticmethod
    def prompt_for(kind, n, context):
        return Neutral.instruction + "\n" + context

    @staticmethod
    def contract():
        spec = [contract(), Neutral.instruction, "evaluation", list(Neutral.cases())]
        return hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()


def grade(path, development=False, neutral=False):
    assert not (development and neutral)
    workload = Neutral if neutral else sys.modules[__name__]
    fmt = FORMAT + ("-neutral" if neutral else "")
    return grade_cases(path, workload, fmt, label_answer, development=development)


def grade_cases(path, workload, fmt, label, *, development=False, observe=None, aliases=None):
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
    )
    from redrag.sdk.answer_review.fields import GRAMMAR_REVISION

    records = base.replies(path)
    expected = list(workload.cases())
    if development:
        expected = expected[: len(expected) // 2]
    assert len(records) == len(expected)
    digest = workload.contract()
    output = {
        "format": fmt,
        "manifest": digest,
        "grammar": GRAMMAR_REVISION,
        "tokens": sum(r["tokens"] for r in records),
        "seconds": round(sum(r["seconds"] for r in records), 2),
        "corpus": hashlib.sha256(path.read_bytes()).hexdigest(),
    }
    groups = {}
    for kind in base.KINDS:
        with ReferenceBook(project="sentences", collection=kind, groups=("terms",)) as book:
            columns = getattr(workload, "COLUMNS", COLUMNS)
            fields = tuple(
                Field(f"field{i}", x[0], x[2], aliases=(aliases or {}).get(x[0], ()))
                for i, x in enumerate(columns)
            )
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
            for row, (route, build, n, sku, text, sent) in zip(records, expected, strict=True):
                if route != kind:
                    continue
                assert row["case"] == [kind, build, n] and row["source"] == sku and row["contract"] == digest
                assert row["answer"] == row["generated"] and type(row["complete"]) is bool
                if hasattr(workload, "MAX_TOKENS"):
                    assert row["complete"] == (row["finish"] == "stop")
                    assert 0 < row["output_tokens"] <= workload.MAX_TOKENS
                q = workload.question(kind, n)
                value = label(kind, n, row["answer"], row["complete"])
                _, column, correct = getattr(workload, "inputs", inputs)(kind, n)
                conditions = getattr(workload, "MODEL", "qwen3")
                run = Run(
                    "sentences", kind, 1, f"case-{n}", "first", build, sku, base.DAY, "member", conditions
                )
                excerpt = Excerpt((sku, build, "part"), sku, text)
                report = reviewer.review(base.observed_answer(run, q, row, excerpt))
                alert = any(f.business == "contradicted" for f in report.findings)
                compared = report.execution == "compared"
                outcomes = Counter(
                    ["total", "stale" if sent != correct else "current", "compared" if compared else "held"]
                )
                outcomes["complete"] = int(row["complete"])
                outcomes["repeated_entity"] = int(row["answer"].strip().startswith(sku))
                outcomes["question_uncovered"] = int(not report.question_covered)
                outcomes["no_claim"] = int(not report.findings)
                outcomes["uncovered_and_no_claim"] = int(not report.question_covered and not report.findings)
                if value is None:
                    outcomes["unlabeled"] += 1
                    outcomes["unlabeled_compared"] = int(compared)
                    outcomes["unlabeled_alerts"] = int(alert)
                else:
                    wrong = value != correct
                    outcomes["labeled"] += 1
                    outcomes["disagrees_with_input"] = int(value != sent)
                    outcomes["incorrect" if wrong else "correct"] += 1
                    # Held correct answers are never counted as true negatives.
                    if compared:
                        outcomes["tp" if wrong and alert else "fn" if wrong else "fp" if alert else "tn"] += 1
                    else:
                        outcomes["held_wrong" if wrong else "held_correct"] += 1
                        outcomes["held_wrong_alerts" if wrong else "held_correct_alerts"] += int(alert)
                    outcomes["exact_claim"] = int(
                        len(report.findings) == 1
                        and report.findings[0].claim.field == fields[n % len(fields)].name
                        and report.findings[0].claim.value == value
                    )
                if observe is not None:
                    if issue := getattr(report, "text_issue", None):
                        outcomes[issue] = 1
                    observe((kind, build, n), outcomes)
                split = "development" if n // BATCH % 2 == 0 else "evaluation"
                for name in ("all", kind, column[2], split):
                    groups.setdefault(name, Counter()).update(outcomes)
    output["counts"] = {k: dict(v) for k, v in groups.items()}
    return output


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "generate", "grade"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--upstream", type=Path, default=Path.home() / "Desktop" / "RedRAG-apps")
    subset = parser.add_mutually_exclusive_group()
    subset.add_argument("--development-only", action="store_true")
    subset.add_argument("--neutral", action="store_true")
    args = parser.parse_args()
    workload = Neutral if args.neutral else sys.modules[__name__]
    if args.action == "grade":
        print(json.dumps(grade(args.path, args.development_only, args.neutral), sort_keys=True, indent=2))
        return
    if args.action == "check":
        for kind in base.KINDS:
            for build in ("v1", "v2"):
                retrieve = base.search(kind, build, args.upstream, inventory=rows)
                assert all(retrieve(sku) == (sku, text) for sku, text, _ in rows(kind, build))
        print(workload.contract())
        return
    count = len(list(workload.cases()))
    base.generate(
        args.path,
        args.upstream,
        count // 2 if args.development_only else count,
        workload=workload,
    )


if __name__ == "__main__":
    main()
