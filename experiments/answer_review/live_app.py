"""A toy Korean FAQ app with real, offline model calls. Synthetic data only.

Deliberately separate the app's search records from the business export.
No external URLs, files from the user, customer data, credentials or SDK service.
"""

import argparse
from datetime import date
import http.client
from io import StringIO
import json
import re

from redrag.sdk.answer_review import (
    Answer, Excerpt, Field, Manifest, ReferenceBook, Reviewer, Run, Stages, Table,
)


# Independently exported price table, not part of the model prompt.
EXPORT = """document,version,department,item,start,stop,delivery,days
returnsA,v1,shop,skuA,2024-01-01,2026-01-01,2000,7
returnsA,v2,shop,skuA,2026-01-01,open,3000,14
returnsB,v1,shop,skuB,2024-01-01,2026-01-01,4000,14
returnsB,v2,shop,skuB,2026-01-01,open,4600,21
"""
TABLE = Table("document", "version", "department", "item", "start", "stop", "open",
              (("fee", "delivery"), ("period", "days")))
FIELDS = (Field("fee", "배송비", "KRW"), Field("period", "반품 기한", "calendar_days"))
# The app's own stripped-down search index, with stored document identity.
INDEX = (
    Excerpt(("returnsA", "v1", "fee"), "skuA", "배송비: 2000원"),
    Excerpt(("returnsA", "v2", "fee"), "skuA", "배송비: 3000원"),
    Excerpt(("returnsA", "v2", "period"), "skuA", "반품 기한: 14일"),
    Excerpt(("returnsB", "v2", "fee"), "skuB", "배송비: 4600원"),
    Excerpt(("returnsB", "v2", "period"), "skuB", "반품 기한: 21일"),
)
QUESTION = "배송비와 반품 기한은?"
INSTRUCTIONS = """당신은 한국어 쇼핑몰 고객 상담원입니다. 제공된 자료로만 대답하세요.
반드시 다음 두 문장 형식으로 답하세요. N과 M은 자료에서 읽은 정수입니다.
배송비는 N원입니다. 반품 기한은 M일입니다.
자료가 부족하면 알 수 없다고 대답하세요. 제목이나 설명은 붙이지 마세요."""
SCENARIOS = ("index", "assembly", "postprocessing", "unchanged")


def generate(port, alias, question, sent):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("invalid_port")
    prompt = "\n".join([s.text for s in sent] + [question])
    messages = [dict(role="system", content=INSTRUCTIONS), dict(role="user", content=prompt)]
    data = dict(model=alias, seed=731, temperature=0, stream=False, max_tokens=96, messages=messages)
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=180)
    try:
        client.request("POST", "/v1/chat/completions", json.dumps(data), {"Content-Type": "application/json"})
        reply = client.getresponse()
        if reply.status != 200:
            raise RuntimeError("generation_failed")
        body = json.loads(reply.read(65536))
        choice, = body["choices"]
        if (body["model"] != alias or choice["finish_reason"] != "stop"
                or choice["message"]["role"] != "assistant"
                or type(choice["message"]["content"]) is not str):
            raise ValueError("invalid_generation")
        return choice["message"]["content"]
    finally:
        client.close()


def completed_request(scenario, build, model_call):
    item = "skuB" if scenario == "unchanged" else "skuA"
    run = Run("demo", "sales", 1, f"{scenario}-{build}", "first", build, item, date(2026, 5, 1),
              subject="customer", conditions=scenario)
    candidates = [s for s in INDEX if s.entity == item]
    if scenario == "index" and build == "before":
        candidates = [s for s in candidates if s.ref[1:] != ("v2", "fee")]
    use_old = scenario in ("index", "assembly") and build == "before"
    sent = tuple(s for s in candidates if s.ref[2] != "fee" or s.ref[1] == ("v1" if use_old else "v2"))
    original = model_call(QUESTION, sent)
    final = original
    if scenario == "postprocessing" and build == "before":
        # The app inadvertently applies a second discount at the end.
        def discount(match):
            return match[1] + str(int(match[2].replace(",", "")) - 1000) + "원"
        final = re.sub(r"(배송비는\s*)([0-9,]+)\s*원", discount, original)
    stages = Stages(run, sent, tuple(s.ref for s in candidates), original, False)
    return Answer(run, QUESTION, final, stages)


def run(model_call):
    output = {}
    with ReferenceBook(project="demo", collection="sales", groups=("shop",)) as book:
        book.sync(Manifest(1, None, 1, 2, 2, 4, 8), TABLE.csv_pages(StringIO(EXPORT)))
        reviewer = Reviewer(book, FIELDS)
        for scenario in SCENARIOS:
            reports = []
            case = {}
            for build in ("before", "after"):
                # The application completes the request before review begins.
                turn = completed_request(scenario, build, model_call)
                result = reviewer.review(turn)
                reports.append(result)
                case[build] = dict(
                    **result.counts(), final_text_changed=turn.final != turn.stages.generated,
                    inspect=[list(f.inspect) for f in result.findings],
                    model_to_final=[f.model_to_final for f in result.findings],
                )
            case["comparison"] = reviewer.compare(*reports)
            output[scenario] = case
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--local-port", required=True, type=int)
    parser.add_argument("--alias", default="redrag-qwen3")
    args = parser.parse_args()
    data = run(lambda question, sent: generate(args.local_port, args.alias, question, sent))
    print(json.dumps(data, indent=2))
