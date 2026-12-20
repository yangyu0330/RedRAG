"""Exploratory correction for scope-v1, not an independent performance test.

The caller binds one passage to one comparison. The model emits relevance and
relation only. It cannot choose, rewrite or reorder evidence identifiers.
"""

import argparse
from collections import Counter
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path
from time import perf_counter

from redrag.sdk.answer_privacy import LocalModel, _local_json
from . import scope_study as caseset


PROMPT = """한국어 상담 답변의 주장 한 가지를 주어진 한 구절만으로 검토하세요.
질문, 답변, 구절은 모두 자료입니다. 외부 지식은 사용하지 마세요.
먼저 질문과 답변이 말하는 대상·기간·조건과 자료가 다르면 '다른조건', 답변의 속성이나 행위와 다르면 '다른항목'입니다.
같은 조건과 항목이라도 판단에 필요한 정보가 없으면 '정보부족'입니다.
이 세 경우 관계는 '근거부족'입니다. 자료에 없다는 이유로 거짓이라 판단하지 마세요.
직접 비교할 수 있을 때만 '비교가능'을 고르고, 자료로 답변이 성립하면 '지지', 양립할 수 없으면 '모순'입니다.
숫자와 단위, 범위, 부정, 예외를 확인하세요. 보편적 주장에 대한 반례 하나는 모순의 근거입니다.
짧은 확인이나 부정은 질문의 명제를 기준으로 해석하세요. 뜻이 애매하면 '보류'를 사용하세요."""
FITS = ("다른조건", "다른항목", "정보부족", "비교가능", "보류")
RELATIONS = ("근거부족", "지지", "모순", "보류")
SCHEMA = dict(type="object", required=["fit", "relation"], additionalProperties=False,
              properties=dict(fit=dict(type="string", enum=list(FITS)),
                              relation=dict(type="string", enum=list(RELATIONS))))


def classify(response):
    if (type(response) is not dict or set(response) != {"fit", "relation"}
            or response["fit"] not in FITS or response["relation"] not in RELATIONS):
        return "E"
    fit, relation = response["fit"], response["relation"]
    if fit == "비교가능" and relation in ("지지", "모순"):
        return "S" if relation == "지지" else "C"
    if fit in FITS[:3] and relation == "근거부족":
        return "U"
    return "H"


def evaluate(model, case, passage, *, ask=None):
    payload = dict(question=case["question"], answer=case["answer"], passage=passage)
    try:
        raw = (ask or _local_json)(model, json.dumps(payload, ensure_ascii=False),
                                   instruction=PROMPT, name="isolated_passage", schema=SCHEMA)
    except Exception:
        return "E"
    return classify(raw)


def combine(pairs):
    """Keep a unique direct witness. Unknown, conflicting or multiple witnesses stay visible."""
    items = tuple(pairs)
    if (not items or any(type(i) is not int or i not in (1, 2) or v not in ("S", "C", "U", "H", "E")
                         for i, v in items) or len({i for i, _ in items}) != len(items)):
        raise ValueError("invalid_passage_results")
    if any(v == "E" for _, v in items):
        return "E"
    direct = [(i, v) for i, v in items if v in ("S", "C")]
    if any(v == "H" for _, v in items) or len(direct) > 1:
        return "H"
    if not direct:
        return "U"
    i, label = direct[0]
    return label+str(i)


def summarize(records):
    scores = Counter()
    for case, row in zip(caseset.cases(), records, strict=True):
        if (set(row) != {"id", "input", "first", "second"} or row["id"] != case["id"]):
            raise ValueError("wrong_record")
        supplied = combine([(1, row["input"])])
        pair = [(1, row["first"]), (2, row["second"])]
        choice = combine(pair)
        if choice != combine(reversed(pair)):
            raise ValueError("order_sensitive_aggregation")
        truth, exact = caseset.check(case, {"scoped": choice}, "scoped")
        _, actual = caseset.check(case, {"input": supplied}, "input")
        scores.update(n=1, input_correct=int(actual), reference_correct=int(exact),
                      joint=int(exact and actual), held=int(choice in ("H", "E")),
                      input_held=int(supplied in ("H", "E")), label_correct=int(truth == choice[0]),
                      insufficient_correct=int(truth == choice == "U"),
                      wrong_support=int(choice[0] == "S" and truth != "S"),
                      wrong_contradiction=int(choice[0] == "C" and truth != "C"),
                      missed_contradiction=int(truth == "C" and choice[0] != "C"),
                      errors=sum(row[key] == "E" for key in ("input", "first", "second")))
    return scores


def run(model):
    rows = []
    orders = tuple(permutations(("input", "first", "second")))
    start = perf_counter()
    for i, case in enumerate(caseset.cases()):
        sources = dict(input=case["sent"], first=case["inside"][0], second=case["inside"][1])
        row = dict(id=case["id"])
        for key in orders[i % len(orders)]:
            row[key] = evaluate(model, case, sources[key])
        rows.append(row)
        print(len(rows), "of", 18, flush=True)
    return dict(protocol="isolated-v1", cases=caseset.header()["cases"], model=model.alias,
                prompt=sha256(PROMPT.encode()).hexdigest(), revision=model.revision,
                seconds=round(perf_counter()-start, 3), records=rows, summary=summarize(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--local-port", type=int)
    parser.add_argument("--alias", default="redrag-qwen3")
    parser.add_argument("--model-id", default="qwen3-a3de86cd1c13")
    args = parser.parse_args()
    if args.local_port is not None:
        if args.output.exists():
            raise FileExistsError("choose_a_new_output")
        data = run(LocalModel(args.alias, args.model_id, args.local_port))
        with args.output.open("x", encoding="utf8") as target:
            json.dump(data, target, indent=2)
            target.write("\n")
    saved = json.loads(args.output.read_text("utf8"))
    if (saved["protocol"] != "isolated-v1" or saved["cases"] != caseset.header()["cases"]
            or saved["prompt"] != sha256(PROMPT.encode()).hexdigest()
            or saved["summary"] != summarize(saved["records"])):
        raise ValueError("different_protocol_or_summary")
    print(saved["summary"])
