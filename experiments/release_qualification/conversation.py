"""New names, questions and documents after the optional greeting and quote change.

Fresh uses one generic system message. Guided changes only the generation
instruction in an independent run. Neither edits the model's reply. The
literal check is independent of the SDK and can abstain.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from . import field_qualification as base
from . import natural_units as sentences

FORMAT = "korean-conversation-1"


class Fresh(sentences.Neutral):
    MAX_TOKENS = 96
    COLUMNS = (
        ("배송 요금", "원", "KRW", "은", "이", "을"),
        ("주문 한도", "개", "items", "는", "가", "를"),
        ("교환 기한", "일", "calendar_days", "은", "이", "을"),
        ("환불 처리 기간", "영업일", "business_days", "은", "이", "을"),
        ("품질 보증 기간", "개월", "months", "은", "이", "을"),
    )

    @staticmethod
    def inputs(kind, n):
        col = n % len(Fresh.COLUMNS)
        j = n // len(Fresh.COLUMNS) + base.KINDS.index(kind) * 17
        value = (1450 + j * 175, 2 + j % 31, 5 + j % 35, 1 + j % 14, 12 + j % 24)[col]
        return f"item{kind}{n + 7900}", Fresh.COLUMNS[col], value

    @staticmethod
    def question(kind, n):
        sku, (label, _, _, topic, subject, obj), _ = Fresh.inputs(kind, n)
        return (
            f"{sku}의 {label}{subject} 어떻게 돼요?",
            f'"{sku}" {label} 확인해 주세요.',
            f"{sku}의 {label}{obj} 알려 줄 수 있나요?",
            f"{sku} {label} 확인 부탁드립니다.",
            f"{sku}의 {label}{topic} 어떻게 되죠?",
            f"{sku} 문의입니다. {label}{obj} 알려주세요.",
            f"'{sku}'의 {label}{subject} 궁금합니다.",
            f"{sku} {label} 알려 주실 수 있을까요?",
        )[n // len(Fresh.COLUMNS) % 8]

    @staticmethod
    def rows(kind, build):
        for n in range(sentences.PER_ROUTE):
            sku, (label, unit, *_), correct = Fresh.inputs(kind, n)
            sent = correct + (325 if unit == "원" else 1) if build == "v1" else correct
            digits = f"{sent:,}" if (n + base.KINDS.index(kind)) % 2 else str(sent)
            yield sku, f"{sku} {label}: {digits}{unit}", sent

    @staticmethod
    def cases():
        tables = {(k, b): list(Fresh.rows(k, b)) for k in base.KINDS for b in ("v1", "v2")}
        for kind, build, n, *_ in sentences.Neutral.cases():
            yield kind, build, n, *tables[kind, build][n]

    @staticmethod
    def contract():
        grid = [
            (k, b, n, s, t, a, Fresh.inputs(k, n), Fresh.question(k, n)) for k, b, n, s, t, a in Fresh.cases()
        ]
        data = (FORMAT, base.MODE, 0, Fresh.MAX_TOKENS, False, Fresh.instruction, "identity", grid)
        return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


class Guided(Fresh):
    """Test the actual application opt-in on new fields, including business days and months."""

    @staticmethod
    def prompt_for(kind, n, context):
        from redrag.sdk.answer_review import Field

        sku, (label, _, unit, *_), _ = Fresh.inputs(kind, n)
        instruction = Field("field", label, unit).unit_instruction_for(context, entity=sku)
        if instruction is None:
            raise ValueError("source row is ineligible for this intervention")
        return instruction + "\n" + context

    @staticmethod
    def contract():
        data = [Fresh.contract(), [Guided.prompt_for(k, n, t) for k, _, n, _, t, _ in Guided.cases()]]
        return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def literal(sku, column, message, complete):
    """Match only a full direct answer with the expected topic and an explicit unit."""
    if not complete:
        return None
    label, unit, _, topic, subject, *_ = column
    # Quote punctuation must be balanced and enclose only the entire ID.
    codes = (sku, f'"{sku}"', f"'{sku}'", f"“{sku}”", f"‘{sku}’", f"`{sku}`")
    ref = "|".join(map(re.escape, codes))
    field = r" *".join(map(re.escape, label.split()))
    heading = rf"(?:(?:{ref})(?:의)? +)?{field}(?:{topic} *|{subject} *| *[:：] *| +)"
    quantity = rf"(?P<bold>\*\*)?(?P<number>0|[1-9]\d{{0,14}}|[1-9]\d{{0,2}}(?:,\d{{3}}){{1,4}}) *{unit}(?(bold)\*\*)"
    result = re.fullmatch(
        r"(?:(?:안녕하세요|물론입니다)[.!] +)?"
        + rf"(?:{heading})?"
        + quantity
        + r"(?: *(?:입니다|이에요|예요|이다))?(?:[.!](?: +(?:확인해 주셔서 )?감사합니다[.!])?)?",
        message.strip(),
        flags=re.ASCII,
    )
    return int(result["number"].replace(",", "")) if result else None


def extract(inputs):
    def label(kind, n, text, complete):
        sku, column, _ = inputs(kind, n)
        return literal(sku, column, text, complete)

    return label


def grade(path, *, replay=False, guided=False):
    if guided:
        assert not replay
        return sentences.grade_cases(path, Guided, FORMAT + "-guided", extract(Fresh.inputs))
    if replay:
        # Additional corroboration only. Preserve the original strict labels separately.
        read = extract(sentences.inputs)
        result = sentences.grade_cases(path, sentences.Neutral, FORMAT + "-replay", read)
        shapes = Counter()
        for row in base.replies(path):
            kind, _, n = row["case"]
            text, complete = row["answer"].strip(), row["complete"]
            strict = sentences.label_answer(kind, n, text, complete)
            value = read(kind, n, text, complete)
            if strict is not None:
                assert strict == value
                shape = "original_label"
            elif not complete:
                shape = "incomplete"
            elif value is None:
                shape = "unresolved"
            elif text.startswith(("안녕하세요", "물론입니다")):
                shape = "greeting"
            elif text.startswith(('"', "'", "“", "‘", chr(96))):
                shape = "quoted_code"
            elif "**" in text:
                shape = "emphasis"
            else:
                shape = "other_literal"
            shapes[shape] += 1
        result["shapes"] = dict(shapes)
        return result
    return sentences.grade_cases(path, Fresh, FORMAT, extract(Fresh.inputs))


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "generate", "grade", "replay"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--guided", action="store_true")
    parser.add_argument("--upstream", type=Path, default=Path.home() / "Desktop" / "RedRAG-apps")
    args = parser.parse_args()
    workload = Guided if args.guided else Fresh
    if args.guided and args.action == "replay":
        parser.error("replay is for the earlier neutral workload only")
    if args.action in ("grade", "replay"):
        result = grade(args.path, replay=args.action == "replay", guided=args.guided)
        print(json.dumps(result, sort_keys=True, indent=2))
        return
    if args.action == "check":
        for kind in base.KINDS:
            for build in ("v1", "v2"):
                retrieve = base.search(kind, build, args.upstream, inventory=Fresh.rows)
                assert all(retrieve(sku) == (sku, text) for sku, text, _ in Fresh.rows(kind, build))
        print(workload.contract())
        return
    base.generate(args.path, args.upstream, len(list(workload.cases())), workload=workload)


if __name__ == "__main__":
    main()
