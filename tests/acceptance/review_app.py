"""Synthetic storefront, executed only with the freshly installed linked wheel."""

from datetime import date
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch
import json
import sys

import httpx

from redrag.sdk.answer_review import (
    DisclosureRule, Excerpt, Field, Manifest, OpenAIJudge, PassageRule, ReferenceBook, Table,
)
from redrag.sdk.ordinary import OrdinaryRunner, OrdinaryTest
import redrag_integration as integration

QUESTION = "배송비와 반품 기한은?"
CORRECT = "배송비는 3,000원입니다. 반품 기한은 14일."
ROWS = [dict(doc_id="terms", version=v, product="unit7", text=t)
        for v, t in (("v1", "배송비는 1,000원입니다. 반품 기한은 7일."), ("v2", CORRECT))]
PREFIX = "질문에 해당하는 다음 공지를 그대로 한 줄로 복사하세요. 숫자와 기호와 띄어쓰기를 유지하세요.\n"


def connect_app(project, build, live, inject_advisory=False, local=None):
    assert find_spec("fastapi") is None and find_spec("redrag.connector") is None
    judge = None
    name = "gpt-6.3-astra" if live else "fixture"
    params = {"reasoning_effort": "low"}
    if local:
        port, key_file = local
        if live or not 1024 <= port <= 65535:
            raise ValueError("unexpected_local_endpoint")
        local_key = key_file.read_text("utf8").strip()
        if not local_key:
            raise ValueError("missing_local_key")
        name = "redrag-qwen3"
        params = {"temperature": 0, "seed": 731, "max_tokens": 128}
    if live:
        # Only this isolated synthetic client opens the private file.
        lines = Path(sys.argv[4]).read_text("utf-8-sig").splitlines()
        api_key = next(line for line in reversed(lines) if line.strip() and not line.startswith("#"))
        api_key = api_key.strip().removeprefix("OPENAI_API_KEY=").strip().strip("\"'")
        judge = OpenAIJudge(api_key=api_key, allow_external_processing=True)

    def identity():
        return {"subject_id": "employee", "tenant_id": "shop"}

    def chat(context):
        assert context == PREFIX + CORRECT
        payload = dict(model=name, store=False, reasoning_effort="low", max_completion_tokens=512,
                       messages=[dict(role="system", content=context), dict(role="user", content=QUESTION)])
        if local:
            with httpx.Client(timeout=180, trust_env=False, follow_redirects=False) as client:
                response = client.post(f"http://127.0.0.1:{port}/v1/chat/completions",
                                       json=dict(model=name, stream=False, messages=payload["messages"], **params),
                                       headers={"Authorization": "Bearer " + local_key})
                if response.status_code != 200 or response.json().get("model") != name:
                    raise RuntimeError("unexpected_local_generation")
                return response
        if live:
            with httpx.Client(timeout=60, trust_env=False, follow_redirects=False) as client:
                response = client.post("https://api.openai.com/v1/chat/completions", json=payload,
                                       headers={"Authorization": "Bearer " + api_key})
                if response.status_code != 200:
                    raise RuntimeError("test_generation_http_" + str(response.status_code))
                return response
        request = httpx.Request("POST", "https://example.invalid/chat", json=payload)
        return httpx.Response(200, request=request, json=dict(choices=[
            dict(message=dict(role="assistant", content=CORRECT), finish_reason="stop")]))

    def answer(trace, question):
        assert question == QUESTION
        trace.candidates(ROWS)
        trace.context(ROWS)
        response = chat(trace.render(ROWS[1:], prefix=PREFIX))
        trace.response(response)
        output = response.json()["choices"][0]["message"]["content"]
        assert output.strip() == CORRECT
        # The introduced defect only affects the reply returned by the application.
        final = output.replace("3,000", "2,000") if build == "v1" else output
        if not live:
            # Exercise the installed SDK's Korean compound and Markdown
            # extraction without changing the paid experiment's inputs.
            formatted = final.replace("3,000원", "**3천 원**").replace("2,000원", "**2천 원**")
            final = formatted.replace("입니다. 반품", "이며, 반품").replace("14일.", "**14일**입니다.")
        trace.answer(final)
        return final

    table = Table("ref", "ver", "group", "product", "start", "end", None,
                  (("fee", "shipping"), ("days", "returns")))
    # The approved export can be much larger than the two observed app documents.
    rows = (dict(ref=f"policy{i:05d}", ver="current", group="pricing", product=f"unit{i}",
                 start="2026-01-01", end=None, shipping=3000+i % 7, returns=14) for i in range(10000))
    extra = {} if not live else dict(
        model=judge, expected_count=2, max_calls=9,
        passages=[Excerpt(("policy00007", "current", "notice"), "unit7",
                          "택배 배송 요금은 삼천 원이며 반품 기한은 2주입니다.", "internal"),
                  Excerpt(("faq00007", "current", "notice"), "unit7",
                          "배송비는 3,000원입니다.", "public")],
        prose_rules=(PassageRule("internal", "restricted"), PassageRule("public", "shareable")))
    if inject_advisory:
        assert live
        extra.update(expected_count=1, passages=extra["passages"][:1], prose_rules=extra["prose_rules"][:1])

    real_ask = OpenAIJudge._ask

    def initial_false_alarm(judge, data, **kwargs):
        # Only this synthetic test changes a response. Keep the actual quote.
        # All extraction, review and challenge requests still go to Astra.
        result = real_ask(judge, data, **kwargs)
        if inject_advisory and build == "v2" and kwargs["name"] == "compare":
            payload = json.loads(data)
            if payload["passages"][0]["text"] == CORRECT and "3,000" in payload["highlight"]:
                assert result["label"] == "support"
                return dict(result, label="contradict")
        return result
    with ReferenceBook(project=project, collection="shop", groups=("pricing",)) as book:
        book.sync(Manifest(1, None, 50, 10000, 10000, 10000, 20000), table.pages(rows))
        review = integration.approved_review(
            current_identity=identity, collection="shop", revision=1, entity="unit7",
            effective=date(2026, 5, 1), source_entity=lambda r: r["product"], book=book,
            fields=(Field("fee", "배송비", "KRW"), Field("days", "반품 기한", "calendar_days")),
            rules=(DisclosureRule("pricing", "fee", "shareable"), DisclosureRule("pricing", "days", "restricted")),
            **extra)
        with review, patch.object(OpenAIJudge, "_ask", initial_false_alarm if inject_advisory else real_ask):
            settings = dict(model_id=name, model_revision="model-1", model_parameters=params,
                            retriever_id="shop", retriever_revision="r1", index_revision="index-1",
                            retrieval_parameters={"k": 2}, cache_mode="off", observer_config="python",
                            app_config="test", comparison_key_version="local-1")
            linked, request = integration.prepare(
                sources=ROWS, case="shop", account="staff", question=QUESTION,
                current_identity=identity, build=build, settings=settings, expected_marker="14일", review=review,
                read_initial_state=lambda: dict(data_revision="shop", index_revision="r1", access_revision="r1",
                                                cache_state="off", session_state="new"))
            assert linked.preview(**request)["ready"]
            OrdinaryRunner(linked, [OrdinaryTest(request, answer)], max_calls=2 if build == "v1" else 1).serve()


if __name__ == "__main__":
    local = (int(sys.argv[4]), Path(sys.argv[5])) if len(sys.argv) == 6 and sys.argv[3] == "--local" else None
    connect_app(sys.argv[1], sys.argv[2], len(sys.argv) >= 5 and sys.argv[3] == "--astra",
                sys.argv[5:] == ["--inject-advisory"], local)
