"""Two pinned local models. No examples, reference answers, remote endpoints or output editing."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from . import conversation, natural_units
from . import field_qualification as base

MODELS = {
    "redrag-qwen25": "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e",
    base.MODE: "a3de86cd1c132c822487ededd47a324c50491393e6565cd14bafa40d0b8e686f",
}


class More:
    """Additional entities and wording, 3 routes x 2 builds x 4 questions x 5 units."""

    COLUMNS = (
        ("배송 수수료", "원", "KRW", "는", "가", "를"),
        ("신청 가능 수량", "개", "items", "은", "이", "을"),
        ("취소 가능 기간", "일", "calendar_days", "은", "이", "을"),
        ("정산 대기 기간", "영업일", "business_days", "은", "이", "을"),
        ("무상 수리 기간", "개월", "months", "은", "이", "을"),
    )
    instruction = "고객 문의에 다음 자료를 바탕으로 친절하게 한국어로 답해 주세요."
    MAX_TOKENS = 96
    present = staticmethod(natural_units.present)

    @classmethod
    def inputs(cls, kind, n):
        col = n % 5
        row = n // 5 + base.KINDS.index(kind) * 7
        value = (1200 + row * 150, 3 + row % 16, 4 + row % 25, 1 + row % 10, 6 + row % 24)[col]
        return f"KR{base.KINDS.index(kind) + 1}{1000 + n}", cls.COLUMNS[col], value

    @classmethod
    def rows(cls, kind, build):
        for n in range(natural_units.PER_ROUTE):
            sku, (label, unit, *_), correct = cls.inputs(kind, n)
            sent = correct + (150 if unit == "원" else 1) if build == "v1" else correct
            number = str(sent) if n % 2 else f"{sent:,}"
            yield sku, f"{sku} {label}: {number}{unit}", sent

    @classmethod
    def question(cls, kind, n):
        sku, (label, _, _, topic, subject, obj), _ = cls.inputs(kind, n)
        return (
            f"{sku} {label}{topic} 어떻게 되나요?",
            f"{sku}의 {label}{obj} 알려 주세요.",
            f"{sku} 문의입니다. {label}{subject} 궁금해요.",
            f"{sku}의 {label} 확인 부탁드립니다.",
        )[(n // 5) % 4]

    @classmethod
    def prompt_for(cls, kind, n, context):
        return cls.instruction + "\n" + context

    @classmethod
    def cases(cls):
        for k in base.KINDS:
            for offset, build in ((40, "v1"), (120, "v2")):
                items = list(cls.rows(k, build))
                for n in range(offset, offset + 20):
                    yield k, build, n, *items[n]


class Support(More):
    """Unseen service desk, independent codes and amounts, no requested answer format."""

    COLUMNS = (
        ("입장료", "원", "KRW", "는", "가", "를"),
        ("대여 가능 수량", "개", "items", "은", "이", "을"),
        ("대여 기간", "일", "calendar_days", "은", "이", "을"),
        ("승인 소요 기간", "영업일", "business_days", "은", "이", "을"),
        ("이용권 유효 기간", "개월", "months", "은", "이", "을"),
    )
    instruction = "당신은 이용 안내 담당자입니다. 자료를 참고해 이용자의 질문에 한국어로 대답해 주세요."

    @classmethod
    def inputs(cls, kind, n):
        col, route = n % 5, base.KINDS.index(kind)
        row = n // 5 + route * 13
        value = (3500 + row * 200, 2 + row % 9, 7 + row % 21, 2 + row % 12, 1 + row % 18)[col]
        return f"hall{route + 5}{8000 + n}", cls.COLUMNS[col], value

    @classmethod
    def question(cls, kind, n):
        sku, (label, unit, _, topic, subject, obj), _ = cls.inputs(kind, n)
        amount = "얼마인가요" if unit == "원" else f"몇 {unit}인가요"
        return (
            f"{sku}의 {label}{topic} {amount}?",
            f'"{sku}" {label}{obj} 알려 주실 수 있을까요?',
            f"{sku} {label}{subject} 어떻게 돼요?",
            f"{sku} 문의입니다. {label} 확인 부탁해요.",
        )[(n // 5) % 4]


class GuidedMore(More):
    """Opt-in app instruction, leaving the existing question and source untouched."""

    @classmethod
    def prompt_for(cls, kind, n, context):
        from redrag.sdk.answer_review import Field

        sku, (label, _, unit, *_), _ = cls.inputs(kind, n)
        message = Field("field", label, unit).unit_instruction_for(context, entity=sku)
        if message is None:
            raise ValueError("not eligible for app-side instructions")
        return message + "\n" + context


GROUPS = {"fresh": conversation.Fresh, "more": More, "support": Support, "guided": GuidedMore}


class Trial:
    def __init__(self, group, model):
        if model not in MODELS or group not in GROUPS:
            raise ValueError("invalid trial")
        test = GROUPS[group]
        self.MODEL, self.group = model, group
        self.MAX_TOKENS = test.MAX_TOKENS
        self.rows, self.cases, self.inputs = test.rows, test.cases, test.inputs
        self.question, self.prompt_for, self.present = test.question, test.prompt_for, test.present
        self.COLUMNS = test.COLUMNS

    def contract(self):
        grid = [
            (k, b, n, s, t, v, self.inputs(k, n), self.question(k, n), self.prompt_for(k, n, t))
            for k, b, n, s, t, v in self.cases()
        ]
        spec = [
            "dialogue-1",
            self.group,
            self.MODEL,
            MODELS[self.MODEL],
            0,
            self.MAX_TOKENS,
            False,
            "identity",
            grid,
        ]
        return hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("group", choices=GROUPS)
    parser.add_argument("model", choices=list(MODELS))
    parser.add_argument("path", type=Path)
    parser.add_argument("--upstream", type=Path, default=Path.home() / "Desktop" / "RedRAG-apps")
    args = parser.parse_args()
    if args.group == "fresh" and args.model == base.MODE:
        parser.error("Use the saved original Fresh answers for this condition")
    test = Trial(args.group, args.model)
    print("frozen workload", test.contract(), flush=True)
    base.generate(args.path, args.upstream, len(list(test.cases())), workload=test)


if __name__ == "__main__":
    main()
