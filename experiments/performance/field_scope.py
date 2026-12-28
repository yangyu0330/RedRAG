"""Benchmark repeated question, reply and evidence parsing for many unique SKUs."""

import json
from collections import Counter
from statistics import median
from time import perf_counter

from redrag.sdk.answer_review.fields import GRAMMAR_REVISION, Field, Grammar


def run(count=10000, rounds=3):
    grammar = Grammar((Field("fee", "배송비", "KRW"),))
    rows = []
    for n in range(count):
        entity = f"Stock.{n:05d}"
        rows.append(
            (
                entity,
                f"{entity}의 배송비가 얼마죠?",
                f"{entity}의 배송비는 3000원입니다.",
                f"{entity} 배송비: 3,000원",
            )
        )
    samples = []
    for _ in range(rounds):
        results = Counter()
        t = perf_counter()
        for entity, q, reply, source in rows:
            question = grammar.scoped(q, entity, question=True)
            answer = grammar.parse(reply, question, entity=entity)
            input_row = grammar.parse(grammar.scoped(source, entity))
            assert not answer.gaps and not input_row.gaps and question == "배송비가 얼마죠?"
            results[answer.claims[0].relation(input_row.claims[0].value)] += 1
        samples.append(round(1000 * (perf_counter() - t), 3))
        assert results == {"supported": count}
    return {"grammar": GRAMMAR_REVISION, "rows": count, "samples_ms": samples, "median_ms": median(samples)}


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assertions required")
    print(json.dumps(run()))
