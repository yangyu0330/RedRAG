"""Generate a small offline Korean workload or grade exactly the same replies in two checkouts.

No customer input. Use a local model server and synthetic amounts only. The
grading command never contacts a model. Outputs report the retrieval condition,
not an inferred human ground truth about a free-form generated sentence.
"""

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import http.client
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd() / "src"))

from redrag.sdk.answer_review import Answer, Document, Excerpt, Field, Manifest, Page, Part, ReferenceBook, Reviewer, Run, Stages

MODEL = "redrag-qwen3"
DAY = date(2026, 5, 1)


@dataclass(frozen=True)
class Study:
    role: str
    question: str
    fields: tuple
    suffixes: tuple
    # Each entity has an old and a current pair of independent export values.
    versions: dict
    styles: dict


SHOP = Study("한국어 쇼핑몰 상담원입니다.", "배송비와 반품 기한은?",
             (Field("fee", "배송비", "KRW"), Field("days", "반품 기한", "calendar_days")),
             ("원", "일"), {"a": ((4000, 14), (3000, 14)), "b": ((15000, 21), (12500, 21))}, {
    "natural": "간결하고 자연스럽게 답하세요.",
    "sentence": "두 항목을 한 문장으로 연결해서 답하세요.",
    "bullets": "짧은 글머리표 목록으로 답하세요.",
    "markdown": "마크다운 굵은 글씨로 값을 강조해 답하세요.",
    "units": "원화는 천·만 단위, 기간은 주 단위로 간결하게 답하세요.",
    "compact": "한 줄에 항목명과 값을 쉼표로 구분해 답하세요.",
})
OFFICE = Study("한국어 자료 신청 안내 담당자입니다.", "신청 수량과 처리 기간을 알려 주세요.",
               (Field("items", "신청 수량", "items"), Field("business", "처리 기간", "business_days")),
               ("개", "영업일"), {"east": ((9, 3), (4, 3)), "west": ((12, 8), (12, 5))}, {
    "plain": "요청한 내용을 간단히 안내하세요.",
    "reply": "두 내용을 포함해 짧은 문자 메시지로 회신하세요.",
    "notice": "안내 게시판에 적합한 항목별 목록으로 답하세요.",
    "polite": "정중한 한국어로 한 문장만 작성하세요.",
})
STUDIES = {"shop": SHOP, "office": OFFICE}


def cases(study):
    for style in study.styles:
        for sku, (old, current) in study.versions.items():
            for build, values in (("v1", old), ("v2", current)):
                sent = tuple(Excerpt((sku, build if value != latest else "v2", field.name),
                                     sku, f"{field.label}: {value}{unit}")
                             for field, unit, value, latest in
                             zip(study.fields, study.suffixes, values, current, strict=True))
                yield f"{style}-{sku}-{build}", style, sku, build, sent


def generate(port, key, study, style, sent):
    instructions = study.role + " 아래 자료에 적힌 내용으로만 대답하세요. " + study.styles[style]
    prompt = instructions + "\n" + "\n".join(s.text for s in sent)
    messages = [dict(role="system", content=prompt), dict(role="user", content=study.question)]
    data = dict(model=MODEL, seed=731, temperature=0, stream=False, max_tokens=128, messages=messages)
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=180)
    try:
        client.request("POST", "/v1/chat/completions", json.dumps(data),
                       {"Content-Type": "application/json", "Authorization": "Bearer " + key})
        response = client.getresponse()
        if response.status != 200:
            raise RuntimeError("generation_failed")
        body = json.loads(response.read(65536))
        choice, = body["choices"]
        message = choice["message"]
        if (body["model"] != MODEL or choice["finish_reason"] != "stop" or message["role"] != "assistant"
                or type(message["content"]) is not str):
            raise ValueError("unexpected_response")
        return message["content"]
    finally:
        client.close()


def collect(path, port, key, study):
    if not 1024 <= port <= 65535 or not key:
        raise ValueError("dedicated_loopback_server_required")
    with path.open("x", encoding="utf8") as stream:
        for name, style, _, _, sent in cases(study):
            final = generate(port, key, study, style, sent)
            print(json.dumps({"case": name, "final": final}, ensure_ascii=False), file=stream, flush=True)
            print(name, file=sys.stderr, flush=True)


def grade(replies, study=SHOP):
    if len(replies) != len(list(cases(study))):
        raise ValueError("wrong_count")
    results = {"v1": Counter(), "v2": Counter()}
    comparisons = Counter()
    not_recovered = []
    with ReferenceBook(project="shop", collection="prices", groups=("sales",)) as book:
        docs = tuple(Document(sku, "sales", tuple(Part("v2", f.name, sku, f.name, value, DAY, None)
                                                   for f, value in zip(study.fields, current, strict=True)))
                     for sku, (_, current) in study.versions.items())
        book.sync(Manifest(1, None, 1, 2, 2, 2, 4), [Page(1, docs)])
        reviewer = Reviewer(book, study.fields)
        for row, (name, style, sku, build, sent) in zip(replies, cases(study), strict=True):
            if (set(row) != {"case", "final"} or row["case"] != name or type(row["final"]) is not str):
                raise ValueError("case_mismatch")
            run = Run("shop", "prices", 1, name, "first", build, sku, DAY, "buyer", style)
            final = row["final"]
            stages = Stages(run, sent, tuple(s.ref for s in sent), final, False)
            report = reviewer.review(Answer(run, study.question, final, stages))
            counts = results[build]
            counts["n"] += 1
            counts["compared"] += report.execution == "compared"
            claims = {f.claim.field: f for f in report.findings}
            values = study.versions[sku][0 if build == "v1" else 1]
            expected = {f.name: v for f, v in zip(study.fields, values, strict=True)}
            for field in expected:
                counts[field + "_alert"] += any(f.claim.field == field and f.business == "contradicted"
                                                for f in report.findings)
            exact = (len(report.findings) == 2 and all(f.claim.affirmative for f in report.findings)
                     and {k: f.claim.value for k, f in claims.items()} == expected)
            counts["exact_sent_values"] += exact
            if not exact:
                not_recovered.append(name)
            if build == "v1":
                before = report
            else:
                comparisons[reviewer.compare(before, report)] += 1
    signature = sha256(json.dumps(replies, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return {**results, "comparisons": comparisons, "values_need_review": not_recovered, "replies_sha256": signature}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--study", choices=STUDIES, default="shop")
    parser.add_argument("--generate", type=int, metavar="PORT")
    parser.add_argument("--local-key-file", type=Path)
    args = parser.parse_args()
    if args.generate is not None:
        if not args.local_key_file:
            parser.error("Supply the temporary key file for the dedicated server")
        collect(args.path, args.generate, args.local_key_file.read_text(encoding="utf8").strip(), STUDIES[args.study])
    rows = [json.loads(line) for line in args.path.read_text(encoding="utf8").splitlines()]
    print(json.dumps(grade(rows, STUDIES[args.study]), indent=2))
