"""Offline examples of signed-report-compatible unit diagnostics.

All records below are synthetic. The SDK observes the application's actual
response. It never substitutes values from the approved business table.
"""

import json
from datetime import date

from redrag.sdk.answer_review import (
    Answer,
    Document,
    Excerpt,
    Field,
    Manifest,
    Page,
    Part,
    ReferenceBook,
    Reviewer,
    Run,
    Stages,
)
from redrag.sdk.answer_review.projection import project


def example():
    field = Field("fee", "배송비", "KRW")
    entity, day = "Item42", date(2026, 12, 27)
    # The application grants access before selecting a row. A version in
    # its search index may lag behind the independently approved fee.
    old = Excerpt(("terms", "v1", "row"), entity, "Item42 배송비: 2000원")
    current = Excerpt(("terms", "v2", "row"), entity, "Item42 배송비: 3000원")
    reference = Document("terms", "shop", (Part("v2", "row", entity, "fee", 3000, day, None),))
    with ReferenceBook(project="demo", collection="delivery", groups=("shop",)) as book:
        book.sync(Manifest(1, None, 1, 1, 1, 1, 1), [Page(1, (reference,))])
        reviewer = Reviewer(book, (field,))

        def observed(build, row, model, final):
            run = Run(
                "demo", "delivery", 1, "turn-" + build, "first", build, entity, day, "member", "profile1"
            )
            stages = Stages(run, sent=(row,), retrieved=(row.ref,), generated=model, cache_hit=False)
            result = reviewer.review(Answer(run, "Item42의 배송비는 몇 원인가요?", final, stages))
            # Only expose allowlisted categories. Do not log result.answer or credentials.
            summary = project(result)
            return {
                "state": summary["execution"],
                "business": [c["business"] for c in summary["claims"]],
                "unit_review": summary.get("unit_review"),
            }

        return {
            "old_input": observed("a", old, "2000", "2000"),
            "missing_unit": observed("b", current, "3000", "3000"),
            "display_loss": observed("c", current, "배송비는 3000원입니다.", "3000"),
            "wrong_unit": observed("d", current, "3000개", "3000개"),
            "explicit_wrong": observed("e", old, "2000원", "2000원"),
            "explicit_current": observed("f", current, "3000원", "3000원"),
            # An application may use this in a future model call for an
            # authorized single row. None means use no such instruction.
            "optional_instruction": field.unit_instruction_for(current.text, entity=entity),
        }


if __name__ == "__main__":
    print(json.dumps(example(), ensure_ascii=False, indent=2))
