"""Synthetic app entry point. Exercised in a separate venv with the downloaded wheel."""

import re
import sys
from datetime import date
from pathlib import Path

import httpx
import redrag_integration as integration

from redrag.sdk.answer_review import (
    Document,
    Field,
    Manifest,
    Page,
    Part,
    ReferenceBook,
)
from redrag.sdk.ordinary import OrdinaryRunner, OrdinaryTest

SKU = "faqitem0002"
FIELD = Field("fee", "배송비", "KRW")
QUESTION = SKU + " 문의입니다. 배송비가 궁금해요."
DAY = date(2026, 12, 27)
ROWS = [
    {
        "doc_id": "terms",
        "version": version,
        "chunk_id": "fee",
        "product": SKU,
        "text": f"{SKU} 배송비: {fee} 원",
    }
    for version, fee in (("v1", 1000), ("v2", 1200))
]


def main(project, build, mode, key=None):
    model = "redrag-qwen3" if key else "synthetic"
    params = {"temperature": 0, "max_tokens": 28}
    prefix = (
        "안내 자료에서 해당 항목 하나를 찾아 그대로 답하세요. 설명 없이 한 줄로 배송비: 숫자원 형식만 출력하세요. 숫자에 쉼표를 쓰지 마세요."
        if mode == "prompt" and build == "v1"
        else FIELD.unit_instruction_for(ROWS[1]["text"], entity=SKU)
    )
    assert prefix

    def identity():
        return {"subject_id": "employee", "tenant_id": "shop"}

    def chat(trace, question):
        assert question == QUESTION
        trace.candidates(ROWS)
        trace.context(ROWS)
        context = trace.render(ROWS[1:], prefix=prefix + "\n")
        assert context == prefix + "\n" + ROWS[1]["text"]
        payload = dict(
            model=model,
            stream=False,
            messages=[{"role": "system", "content": context}, {"role": "user", "content": question}],
            **params,
        )
        if key:
            with httpx.Client(timeout=180, trust_env=False, follow_redirects=False) as client:
                response = client.post(
                    "http://127.0.0.1:18976/v1/chat/completions",
                    json=payload,
                    headers={"Authorization": "Bearer " + Path(key).read_text("ascii").strip()},
                )
                assert response.status_code == 200 and response.json()["model"] == model
        else:
            request = httpx.Request("POST", "https://unrouted.invalid/chat", json=payload)
            text = "1200" if mode == "prompt" and build == "v1" else "배송비: 1200 원"
            response = httpx.Response(
                200,
                request=request,
                json={
                    "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]
                },
            )
        trace.response(response)
        answer = response.json()["choices"][0]["message"]["content"]
        # Reproduce a display defect separately from a change of model instructions.
        # Space the observed unit so the independent normal-function marker stays
        # a separate token. Never manufacture a unit that the model didn't supply.
        if explicit := re.fullmatch(r"(?:배송비[ \t]*[:：][ \t]*)?([0-9]+)[ \t]*(원)", answer.strip()):
            answer = explicit[1] if mode == "display" and build == "v1" else f"{explicit[1]} {explicit[2]}"
        if mode == "text":
            assert not key
            ending = " 단, 평일 기준입니다." if build == "v1" else " 감사합니다."
            answer = f"{SKU}의 배송비는 {answer}입니다." + ending
        trace.answer(answer)
        return answer

    with ReferenceBook(project=project, collection="shop", groups=("pricing",)) as book:
        # The independent business owner already published v3; the bot index still contains v2.
        reference = Document("terms", "pricing", (Part("v3", "fee", SKU, "fee", 1300, DAY, None),))
        book.sync(Manifest(1, None, 1, 1, 1, 1, 1), [Page(1, (reference,))])
        with integration.approved_review(
            current_identity=identity,
            collection="shop",
            revision=1,
            entity=SKU,
            effective=DAY,
            source_entity=lambda row: row["product"],
            book=book,
            fields=(FIELD,),
        ) as review:
            settings = {
                "model_id": model,
                "model_revision": "model-1",
                "model_parameters": params,
                "retriever_id": "shop",
                "retriever_revision": "r1",
                "index_revision": "index-1",
                "retrieval_parameters": {"k": 2},
                "cache_mode": "off",
                "observer_config": "python",
                "app_config": "test",
                "comparison_key_version": "local-1",
            }
            linked, request = integration.prepare(
                sources=ROWS,
                case="shop",
                account="staff",
                question=QUESTION,
                current_identity=identity,
                build=build,
                settings=settings,
                expected_marker="1200",
                review=review,
                read_initial_state=lambda: {
                    "data_revision": "shop",
                    "index_revision": "r1",
                    "access_revision": "r1",
                    "cache_state": "off",
                    "session_state": "new",
                },
            )
            preview = linked.preview(**request)
            assert preview["ready"], preview["missing"]
            OrdinaryRunner(linked, [OrdinaryTest(request, chat)], max_calls=2 if build == "v1" else 1).serve()


if __name__ == "__main__":
    main(*sys.argv[1:])
