"""Frozen, synthetic Korean answer workload. Local Qwen only, no billing or remote endpoints.

Three test retrieval paths, 168 entities each, two versions per entity.
Raw model outputs stay in an ignored local file. Registration and grouping
are independent from the SDK parser. The strict labeler abstains on free prose.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path

import httpx

COUNT = 168
KINDS = ("faq", "vectors", "sqlite")
LABELS = ("배송비", "신청 수량", "반품 기한")
UNITS = ("원", "개", "일")
TYPES = ("KRW", "items", "calendar_days")
DAY = date(2026, 12, 27)
FORMAT = "fields-qualification-1"
MODE = "redrag-qwen3"


def inputs(kind, n):
    i = KINDS.index(kind)
    sku = f"{kind}item{n:04d}"
    v = (1100 + n * 50, 1 + n % 41, 4 + n % 27)[i]
    return sku, LABELS[i], UNITS[i], v


def rows(kind, build):
    for n in range(COUNT):
        sku, label, unit, value = inputs(kind, n)
        chosen = value + (200 if kind == "faq" else 2) if build == "v1" and n % 3 == 0 else value
        yield sku, f"{sku} {label}: {chosen}{unit}", chosen


def search(kind, build, upstream, *, inventory=rows):
    docs = list(inventory(kind, build))
    if kind == "faq":
        sys.path.insert(0, str(upstream / "faq-support" / "upstream"))
        from app.knowledge import Entry, KnowledgeBase

        knowledge = KnowledgeBase([Entry(sku, text) for sku, text, _ in docs])

        def retrieve(sku):
            entry = knowledge.search(sku, top_k=1)[0].entry
            return entry.question, entry.answer
    elif kind == "vectors":
        sys.path.insert(0, str(upstream / "docs-assistant" / "upstream"))
        from rag_chatbot.embeddings import TfidfEmbedder
        from rag_chatbot.ingest import Chunk
        from rag_chatbot.vectorstore import VectorStore

        engine, store = TfidfEmbedder(), VectorStore()
        chunks = [Chunk(sku, text, "manual") for sku, text, _ in docs]
        store.add(chunks, engine.fit_transform([row.text for row in chunks]))

        def retrieve(sku):
            doc, _ = store.search(engine.transform([sku])[0], top_k=1)[0]
            return doc.id, doc.text
    else:
        db = sqlite3.connect(":memory:")
        db.execute("CREATE VIRTUAL TABLE help USING fts5(code, text)")
        db.executemany("INSERT INTO help(code,text) VALUES(?,?)", [(sku, s) for sku, s, _ in docs])

        def retrieve(sku):
            return db.execute(
                "SELECT code,text FROM help WHERE help MATCH ? ORDER BY rank LIMIT 1", (sku,)
            ).fetchone()

    return retrieve


def cases():
    for kind in KINDS:
        for build in ("v1", "v2"):
            for n, (sku, text, sent) in enumerate(rows(kind, build)):
                yield kind, build, n, sku, text, sent


def question(kind, n):
    sku, label, _, _ = inputs(kind, n)
    return [
        f"{sku}의 {label}는?",
        f"{sku} {label}를 알려 주세요.",
        f"{sku} 문의입니다. {label}가 궁금해요.",
        f"{sku}의 {label} 확인 부탁합니다.",
    ][n % 4]


def contract():
    grid = [(k, b, n, s, t, v, question(k, n)) for k, b, n, s, t, v in cases()]
    return hashlib.sha256(json.dumps(grid, ensure_ascii=False).encode()).hexdigest()


def replies(path):
    if path.exists():
        return [json.loads(line) for line in path.read_text("utf8").splitlines()]
    return []


def prompt_for(kind, n, context):
    _, label, unit, _ = inputs(kind, n)
    return (
        "안내 자료에서 해당 항목 하나를 찾아 그대로 답하세요. 설명 없이 한 줄로 "
        + label
        + ": 숫자"
        + unit
        + " 형식만 출력하세요. 숫자에 쉼표를 쓰지 마세요.\n"
        + context
    )


def present(kind, build, n, sent, generated, complete):
    _, label, unit, _ = inputs(kind, n)
    # One third of old builds have a deterministic presentation-layer mapping defect.
    return f"{label}: {sent + 1}{unit}" if build == "v1" and n % 3 == 1 else generated


def generate(path, upstream, stop, *, workload=None):
    workload = workload or sys.modules[__name__]
    token_limit = getattr(workload, "MAX_TOKENS", 28)
    model = getattr(workload, "MODEL", MODE)
    assert model in (MODE, "redrag-qwen25")
    assert token_limit in (28, 96)
    url = os.environ["REDRAG_LOCAL_MODEL_ORIGIN"]
    assert url == "http://127.0.0.1:18976"
    key = Path(os.environ["REDRAG_LOCAL_MODEL_KEYFILE"]).read_text("ascii").strip()
    previous = replies(path)
    digest = workload.contract()
    total = sum(1 for _ in workload.cases())
    assert len(previous) <= total
    last = None
    with path.open("a", encoding="utf8") as out, httpx.Client(trust_env=False, timeout=180) as client:
        for index, (kind, build, n, sku, text, sent) in enumerate(workload.cases()):
            if index < len(previous):
                assert previous[index]["case"] == [kind, build, n] and previous[index]["contract"] == digest
                continue
            if index >= stop:
                return
            if (kind, build) != last:
                retrieve = search(kind, build, upstream, inventory=workload.rows)
                last = kind, build
            doc, context = retrieve(sku)
            assert (doc, context) == (sku, text)
            prompt = workload.prompt_for(kind, n, context)
            req = {
                "model": model,
                "temperature": 0,
                "max_tokens": token_limit,
                "stream": False,
                "messages": [
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": workload.question(kind, n)},
                ],
            }
            start = time.monotonic()
            response = client.post(
                url + "/v1/chat/completions", headers={"Authorization": "Bearer " + key}, json=req
            )
            if response.status_code != 200:
                raise RuntimeError("loopback_model_unavailable")
            body = response.json()
            assert body["model"] == model
            (choice,) = body["choices"]
            generated = choice["message"]["content"]
            assert isinstance(generated, str)
            final = workload.present(kind, build, n, sent, generated, choice["finish_reason"] == "stop")
            record = {
                "contract": digest,
                "case": [kind, build, n],
                "source": doc,
                "generated": generated,
                "answer": final,
                "complete": choice["finish_reason"] == "stop",
                "seconds": round(time.monotonic() - start, 3),
                "tokens": body["usage"]["total_tokens"],
            }
            if hasattr(workload, "MAX_TOKENS"):
                record["finish"] = choice["finish_reason"]
                record["output_tokens"] = body["usage"]["completion_tokens"]
            print(json.dumps(record, ensure_ascii=False), file=out, flush=True)
            if index % 24 == 0 or index + 1 == total:
                print(index + 1, total, kind, build, "completed", flush=True)


def observed_answer(run, query, row, passage):
    """An unfinished generation is never evidence for a completed answer."""
    from redrag.sdk.answer_review import Answer, Stages

    assert type(row["complete"]) is bool
    raw = row["generated"] if row["complete"] else None
    stages = Stages(run, (passage,), (passage.ref,), raw, False)
    return Answer(run, query, row["answer"], stages, "returned" if row["complete"] else "partial")


def grade(path, *, include_quantity=False, prompt_variant=None):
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

    records = replies(path)
    expected = list(cases())
    assert len(records) == len(expected)
    # An intervention may change only the model instruction. The original
    # questions, inputs, presentation faults and labeler below are unchanged.
    started = contract() if prompt_variant is None else prompt_variant.contract()
    result = {
        "format": FORMAT + ("-explicit-unit-replay" if include_quantity else ""),
        "manifest": started,
        "generated": len(records),
        "tokens": sum(r["tokens"] for r in records),
        "seconds": round(sum(r["seconds"] for r in records), 2),
    }
    for i, kind in enumerate(KINDS):
        field = Field("field", LABELS[i], TYPES[i])
        counter = Counter(
            dict.fromkeys(
                (
                    "tp",
                    "tn",
                    "fp",
                    "fn",
                    "unlabeled",
                    "omitted_units",
                    "alerts_on_unlabeled",
                    "original_alerts",
                    "review_complete",
                    "eligible_pairs",
                    "confirmed_cleared",
                    "incomplete_pairs",
                ),
                0,
            )
        )
        pairs = {}
        reports = {}
        with ReferenceBook(project="study", collection=kind, groups=("guidance",)) as book:
            docs = tuple(
                Document(sku, "guidance", (Part("v2", "part", sku, "field", value, DAY, None),))
                for sku, _, value in rows(kind, "v2")
            )
            book.sync(Manifest(1, None, 1, COUNT, COUNT, COUNT, COUNT), [Page(1, docs)])
            review = Reviewer(book, (field,))
            for row, (route, build, n, sku, text, sent) in zip(records, expected, strict=True):
                if route != kind:
                    continue
                assert row["case"] == [kind, build, n] and row["source"] == sku and row["contract"] == started
                assert row["answer"] == present(kind, build, n, sent, row["generated"], row["complete"])
                run = Run("study", kind, 1, f"item-{n}-{build}", "first", build, sku, DAY, "member", "qwen3")
                passage = Excerpt((sku, build, "part"), sku, text)
                result_row = review.review(observed_answer(run, question(kind, n), row, passage))
                if build == "v1":
                    reports[n] = result_row
                else:
                    change = review.compare(reports.pop(n), result_row)
                    counter["confirmed_cleared"] += change == "observed_discrepancy_cleared"
                    counter["incomplete_pairs"] += change == "incomplete"
                alert = any(x.business == "contradicted" for x in result_row.findings)
                counter["n"] += 1
                counter["complete_generation"] += row["complete"]
                counter["review_complete"] += result_row.execution == "compared"
                counter["alerts"] += alert
                counter["unmodified_answers"] += not (build == "v1" and n % 3 == 1)
                counter["bare_number"] += row["complete"] and bool(
                    re.fullmatch(r"[0-9]+", row["generated"].strip())
                )
                counter["original_alerts"] += alert and not (build == "v1" and n % 3 == 1)
                counter["field_findings"] += bool(result_row.findings)
                _, label, unit, correct = inputs(kind, n)
                heading = re.escape(label) + r"\s*[:：]\s*"
                if include_quantity:
                    heading = "(?:" + heading + ")?"
                expected_label = re.fullmatch(
                    heading + r"([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\s*" + re.escape(unit) + r"\.?",
                    row["answer"].strip(),
                )
                if not expected_label or not row["complete"]:
                    counter["unlabeled"] += 1
                    counter["omitted_units"] += row["complete"] and bool(
                        re.fullmatch(r"[0-9]+", row["answer"].strip())
                    )
                    counter["alerts_on_unlabeled"] += alert
                    continue
                value = int(expected_label[1].replace(",", ""))
                wrong = value != correct
                counter["incorrect" if wrong else "correct"] += 1
                counter["tp" if wrong and alert else "fn" if wrong else "fp" if alert else "tn"] += 1
                counter["natural_disagreements"] += value != sent and not (build == "v1" and n % 3 == 1)
                pairs.setdefault(n, {})[build] = (wrong, alert)
        counter["eligible_pairs"] = sum(len(x) == 2 and x["v1"][0] and not x["v2"][0] for x in pairs.values())
        counter["alerts_cleared"] = sum(
            x == {"v1": (True, True), "v2": (False, False)} for x in pairs.values()
        )
        assert not reports
        result[kind] = dict(counter)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["generate", "grade", "check"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--upstream", type=Path, default=Path.home() / "Desktop" / "RedRAG-apps")
    parser.add_argument("--limit", type=int, default=COUNT * 2 * len(KINDS))
    parser.add_argument(
        "--include-quantity", action="store_true", help="Supplemental replay on explicit units"
    )
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("assertions required")
    if args.action == "generate":
        generate(args.path, args.upstream, args.limit)
    elif args.action == "grade":
        print(json.dumps(grade(args.path, include_quantity=args.include_quantity), indent=2, sort_keys=True))
    else:
        for kind in KINDS:
            for build in ("v1", "v2"):
                retrieve = search(kind, build, args.upstream)
                assert all(retrieve(sku) == (sku, text) for sku, text, _ in rows(kind, build))
        print(contract())
