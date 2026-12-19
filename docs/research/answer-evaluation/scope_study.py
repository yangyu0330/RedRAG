"""Compare two single-passage instructions on a new, synthetic set. Not an app evaluator."""

from argparse import ArgumentParser
from collections import Counter
from pathlib import Path

import json
import check_claims


# Same model, input fields, schema, quote requirement and scoring. Change only the instructions.
STRICT = """Given one passage and a claim, compare the entity, population, attribute, time interval,
conditions and units. Decide support only when the whole claim follows. For a contradiction,
the two statements must be impossible to hold together under the same conditions, or there must
be an explicit counterexample to a universal claim. Missing detail alone is not a contradiction.
If both statements can be true but the passage does not entail the claim, select unknown.
Use no other knowledge except simple unit conversions. For support or contradict return an exact
passage substring as evidence. For unknown return the empty string. Output JSON only."""
EXAMPLES = [
    ("group", "구름 연수원 주간반 수강료는 4만 원이다.", "구름 연수원 야간반 수강료는 6만 원이다.", "unknown"),
    ("end", "누리 열람실은 토요일 오후 6시에 닫는다.", "누리 열람실은 토요일 오전 10시에 문을 연다.", "unknown"),
    ("scope", "달빛 공방의 모든 체험은 예약이 필수다.", "달빛 공방 도자기 체험은 예약이 필수다.", "unknown"),
    ("date", "봄길 마켓의 10월 입장료는 2천 원이다.", "봄길 마켓의 9월 입장료는 3천 원이다.", "unknown"),
    ("action", "한결관은 온라인으로 좌석을 예약할 수 있다.", "한결관은 온라인으로 좌석 예약을 취소할 수 없다.", "unknown"),
    ("duration", "해찬 정비 교육은 90분간 진행된다.", "해찬 정비 교육의 진행 시간은 1시간 30분이다.", "support"),
    ("weight", "온새미 소포의 무게 상한은 2,500g이다.", "온새미 소포의 무게 상한은 2.5kg이다.", "support"),
    ("rephrase", "나래점에서 신용카드로 결제할 수 없다.", "나래점은 신용카드 결제를 받지 않는다.", "support"),
    ("exception", "여울 공원의 모든 대여품은 무료다.", "여울 공원의 의자는 무료지만 텐트는 대여료 3천 원을 받는다.", "contradict"),
    ("boundary", "한봄 쿠폰은 구매 금액이 정확히 1만 원이면 적용된다.", "한봄 쿠폰은 구매 금액이 1만 원을 초과할 때만 적용된다.", "contradict"),
    ("exclusive", "솔담 전시회는 현장에서 표를 살 수 있다.", "솔담 전시회의 표는 온라인에서만 판매한다.", "contradict"),
    ("count", "하린 세미나의 참가 인원 상한은 25명이다.", "하린 세미나의 참가 인원 상한은 15명이다.", "contradict"),
]


def run(options):
    results = []
    for i, (name, text, passage, _) in enumerate(EXAMPLES):
        row = dict(id=name)
        methods = [("base", check_claims.COMPARE), ("scope", STRICT)]
        if i % 2:
            methods.reverse()
        for method, instruction in methods:
            times = []
            row[method] = check_claims.compare(options, text, passage, times, instruction)
            row[method]["seconds"] = times[0]
        results.append(row)
    return results


def count(rows, method):
    pairs = Counter()
    for (name, _, passage, expected), row in zip(EXAMPLES, rows, strict=True):
        if name != row["id"]:
            raise ValueError("Unmatched example")
        check = row[method]
        if check["label"] not in ("unknown", "error"):
            if not check["evidence"] or check["evidence"] not in passage:
                raise ValueError("Missing quote")
        pairs[expected, check["label"]] += 1
    return dict(correct=sum(n for (a, b), n in pairs.items() if a == b),
                matrix={f"{a}_to_{b}": n for (a, b), n in sorted(pairs.items())})


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--alias", default="redrag-qwen3")
    parser.add_argument("--port", type=int, default=18081)
    parser.add_argument("--read", type=Path)
    args = parser.parse_args()
    data = json.loads(args.read.read_text(encoding="utf-8-sig"))["results"] if args.read else run(args)
    print(json.dumps(dict(base=count(data, "base"), scope=count(data, "scope"), results=data),
                     ensure_ascii=False, indent=2))
