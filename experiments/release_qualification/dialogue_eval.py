"""Score frozen generations twice. The literal reader never sees the source value or SDK answer.

Rows stay in the ignored workspace. Publish only hashes and aggregate counts.
The original Qwen3 questions were development examples for the new grammar.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from . import conversation, dialogue, natural_units

FORMAT = "korean-dialogue-1"
SERIES = {
    "development": ("conversation", "fresh", "redrag-qwen3"),
    "second_model": ("dialogue-qwen25-fresh", "fresh", "redrag-qwen25"),
    "new_questions": ("dialogue-qwen3-more", "more", "redrag-qwen3"),
    "both_new": ("dialogue-qwen25-more", "more", "redrag-qwen25"),
    "support_small": ("dialogue-qwen25-support", "support", "redrag-qwen25"),
    "support_large": ("dialogue-qwen3-support", "support", "redrag-qwen3"),
    "guided_small": ("dialogue-qwen25-guided", "guided", "redrag-qwen25"),
    "guided_large": ("dialogue-qwen3-guided", "guided", "redrag-qwen3"),
}


def reference(name):
    if name == "development":
        return conversation.Fresh
    _, group, model = SERIES[name]
    return dialogue.Trial(group, model)


def _intro(text, label):
    if text in {
        "아래는 관련 정보입니다.",
        "다음은 관련 정보입니다.",
        "안녕하세요!",
        "안녕하세요.",
        "안내드립니다.",
        "물론입니다.",
        "문의해 주셔서 감사합니다.",
    }:
        return True
    return text in {
        f"{lead} {subject}{label}{ending}입니다."
        for lead in ("아래는", "다음은")
        for subject in ("", "해당 제품의 ", "해당 상품의 ", "이 제품의 ", "이 상품의 ")
        for ending in ("", "에 대한 안내", "에 대한 정보")
    }


def _closing(text):
    return text.rstrip(".!") in {
        "감사합니다",
        "문의해 주셔서 감사합니다",
        "확인해 주셔서 감사합니다",
        "필요하신다면 추가 도움을 드릴 수 있습니다",
        "필요하신다면 추가로 도움을 드릴 수 있습니다",
        "필요하시면 추가 안내도 드릴 수 있습니다",
        "필요하시면 추가 정보를 제공해 드릴 수 있습니다",
        "필요하신다면 추가 문의사항도 알려주세요",
        "필요하신다면 추가 정보도 제공해 드릴 수 있습니다",
        "필요하신다면 추가 문의사항이나 도움이 필요하시면 말씀해주세요",
        "자세한 내용이 필요하시면 언제든지 문의해 주세요",
        "추가로 궁금한 점이 있으면 언제든지 문의해 주세요",
        "궁금한 점이 있으면 언제든지 문의해 주세요",
    }


def _help(line):
    value = line.removesuffix(" 😊")
    if not value.endswith((".", "!")):
        return False
    for opening in (
        "문의 사항",
        "문의사항",
        "추가 문의사항",
        "추가 문의 사항",
        "궁금한 점",
        "더 궁금한 점",
        "추가로 궁금한 점",
    ):
        if value.startswith(opening):
            tail = value[len(opening) : -1].replace(" ", "")
            return tail in {
                a + b + c + "주세요"
                for a in ("이있으면", "이있으시면")
                for b in ("", "언제든지")
                for c in ("알려", "말씀해", "문의해")
            }
    return False


def literal(sku, column, answer, complete):
    if not complete:
        return None
    if (old := conversation.literal(sku, column, answer, complete)) is not None:
        return old
    # Independently transcribe one named answer between whole, non-factual lines.
    # A re-written code, an unknown sentence, an omitted unit or a second fact
    # precludes assigning a correctness label, even if a familiar number occurs.
    label, unit, _, topic, subject, _ = column
    lines = [s.strip() for s in answer.splitlines() if s.strip()]
    if not 1 <= len(lines) <= 4:
        return None
    greetings = {
        f"안녕하세요{punct} {sku}{phrase}."
        for punct in (",", "!")
        for phrase in (" 관련 문의 감사합니다", "에 대한 문의 감사합니다", " 문의에 대해 답변 드립니다")
    }
    if len(lines) > 1 and (lines[0] in greetings or _intro(lines[0], label)):
        lines.pop(0)
    if len(lines) > 1 and _closing(lines[-1]):
        lines.pop()
    if len(lines) > 1 and _help(lines[-1]):
        lines.pop()
    if len(lines) == 2 and lines[0] in {
        f"{a}{b}: {sku}"
        for a in ("", "- ")
        for b in ("상품명", "**상품명**", "상품 코드", "**상품 코드**", "제품 코드", "**제품 코드**")
    }:
        lines.pop(0)
    if len(lines) != 1:
        return None
    line = lines[0].removeprefix("- ")
    for prefix in (
        "안녕하세요, ",
        "물론입니다. ",
        "물론입니다! ",
        "안녕하세요! ",
        "안녕하세요. ",
        "네, ",
        "예, ",
    ):
        if line.startswith(prefix):
            line = line[len(prefix) :]
            break
    if line.endswith(" 감사합니다."):
        line = line.removesuffix(" 감사합니다.")
    for position, ch in enumerate(line):
        if ch in ".!" and _help(line[position + 1 :].strip()):
            line = line[: position + 1]
            break
    code = re.escape(sku)
    named = "|".join([code, f"'{code}'", f'"{code}"', f"‘{code}’", f"“{code}”", f"`{code}`"])
    digits = r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3}){1,4}|0|[1-9][0-9]{0,14})"
    parts = line.split("**")
    if len(parts) not in (1, 3, 5) or any(not s for s in parts[1::2]):
        return None
    plain = "".join(parts)
    match = re.fullmatch(
        rf"(?P<title>(?:(?:{named})(?:의)? +(?:(?:제품|물품|상품)의 )?|(?:해당|이) (?:제품|물품|상품)의 )?{re.escape(label)})"
        rf"(?:{topic} *|{subject} *| *[:：] *| +)(?P<count>(?P<digits>{digits}) *{unit})(?: *(?:입니다|예요|이에요|이다))?[.!]?",
        plain,
    )
    if not match:
        return None
    if any(
        part
        not in {match["title"], label, match["count"], plain, plain.rstrip(".!"), plain[: match.end("count")]}
        for part in parts[1::2]
    ):
        return None
    return int(match["digits"].replace(",", ""))


def evaluate(name, directory):
    filename, _, model = SERIES[name]
    test = reference(name)
    records = {}

    def identify(kind, n, message, complete):
        sku, column, _ = test.inputs(kind, n)
        return literal(sku, column, message, complete)

    def observe(case, outcomes):
        assert case not in records
        truth = "wrong" if outcomes["incorrect"] else "right" if outcomes["correct"] else "unknown"
        compared = bool(outcomes["compared"])
        alert = any(
            outcomes[k] for k in ("tp", "fp", "unlabeled_alerts", "held_wrong_alerts", "held_correct_alerts")
        )
        state = ("alert" if alert else "clear") if compared else ("partial_alert" if alert else "held")
        records[case] = (truth, state)

    result = natural_units.grade_cases(
        directory / (filename + ".jsonl"), test, FORMAT, identify, observe=observe
    )
    assert len(records) == len(list(test.cases()))
    result.update(model=model, model_sha256=dialogue.MODELS[model], series=name)
    # The legacy 480-case split labels do not identify development vs blind here.
    for key in ("development", "evaluation"):
        result["counts"].pop(key, None)
    ordered = [records[(k, b, n)] for k, b, n, *_ in test.cases()]
    result["labels"] = hashlib.sha256(json.dumps([a for a, _ in ordered]).encode("ascii")).hexdigest()
    return {"summary": result, "outcomes": ordered}


def compare(left, interim, right):
    """Check the same unedited records, including every abstention and partial alert."""
    old, middle, new = left["summary"], interim["summary"], right["summary"]
    assert [old["grammar"], middle["grammar"], new["grammar"]] == [
        "korean-fields-5",
        "korean-fields-7",
        "korean-fields-8",
    ]
    for key in set(old) | set(new) | set(middle):
        if key not in {"grammar", "counts"}:
            assert old[key] == middle[key] == new[key]
    pairs = Counter()
    for (a, b), (e, f), (c, d) in zip(left["outcomes"], interim["outcomes"], right["outcomes"], strict=True):
        assert a == e == c
        pairs[(a, b, f, d)] += 1
    assert sum(pairs.values()) == new["counts"]["all"]["total"]
    return {
        **{k: v for k, v in old.items() if k not in ("grammar", "counts")},
        "before": {"grammar": old["grammar"], "counts": old["counts"]},
        "interim": {"grammar": middle["grammar"], "counts": middle["counts"]},
        "after": {"grammar": new["grammar"], "counts": new["counts"]},
        "pairs": [[*case, number] for case, number in sorted(pairs.items())],
    }


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("grade", "pair"))
    parser.add_argument("--cache", type=Path, default=Path(".cache"))
    parser.add_argument("--series", choices=SERIES, nargs="+", default=list(SERIES))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = {}
    for name in args.series:
        if args.action == "grade":
            data = evaluate(name, args.cache)
            grade = data["summary"]
            print(name, grade["grammar"], grade["counts"]["all"])
            path = args.output / (grade["grammar"] + "-" + name + ".json")
            path.write_text(json.dumps(data, sort_keys=True), encoding="utf8")
        else:
            runs = [
                json.loads((args.cache / (revision + "-" + name + ".json")).read_text(encoding="utf8"))
                for revision in ("korean-fields-5", "korean-fields-7", "korean-fields-8")
            ]
            output[name] = compare(*runs)
            print(name, output[name]["pairs"])
    if args.action == "pair":
        args.output.write_text(json.dumps(output, sort_keys=True, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
