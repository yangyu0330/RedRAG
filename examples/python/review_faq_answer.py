"""Korean FAQ example. No network unless a trusted local model is explicitly selected."""

from argparse import ArgumentParser
from datetime import date
import json

from redrag.sdk.answer_privacy import LocalModel
from redrag.sdk.answer_review import Answer, Excerpt, FAQIndex, Run, Stages, review_text


def example(model=None):
    run = Run("demo", "terms", 2, "test1", "first", "app1", "order-scope", date(2026, 6, 1))
    # In an integration, these are the records the owner has already authorized
    # and selected for the effective date, product, region and buyer group.
    records = (
        Excerpt(("returns", "v2", "c1"), run.entity, "일반 상품의 반품 기한은 수령 후 14일입니다."),
        Excerpt(("returns", "v2", "c2"), run.entity, "맞춤 제작품은 돌려보낼 수 없습니다."),
        Excerpt(("common", "v1", "c1"), run.entity, "날짜는 수령일을 첫날로 계산합니다."),
    )
    # Model input captured separately from the approved business source.
    sent = Excerpt(("faq", "v3", "c7"), run.entity, "일반 상품은 14일 안에 반품 가능합니다.")
    answer = Answer(run, "반품 기한은?", "모든 상품은 14일 안에 반품할 수 있습니다.",
                    Stages(run, sent=(sent,), cache_hit=False))
    with FAQIndex(run=run, passages=records, expected_count=3) as index:
        matches = index.search(answer)
        all_rows = index.entire_snapshot(answer)
        summary = dict(keyword_hits=len(matches.passages), applicable=len(all_rows.passages),
                       reference_selection=all_rows.selection, review="not_run")
        if model is not None:
            result = review_text(answer, model=model, candidates=all_rows)
            summary.update(review=result.state, calls=result.calls, claims=[
                dict(input_candidate=c.actual_input.label, business_candidate=c.business_candidates.label)
                for c in result.claims])
        return summary


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--local-port", type=int)
    parser.add_argument("--alias", default="redrag-qwen3")
    parser.add_argument("--model-revision", default="qwen3-a3de86cd1c13")
    args = parser.parse_args()
    local = None
    if args.local_port is not None:
        local = LocalModel(args.alias, args.model_revision, args.local_port)
    print(json.dumps(example(local), indent=2))
