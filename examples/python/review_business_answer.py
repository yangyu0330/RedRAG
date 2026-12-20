"""Two already completed, synthetic turns. No server, network, model or key."""

from datetime import date
from io import StringIO
import json

from redrag.sdk.answer_review import (
    Answer, Excerpt, Field, Manifest, ReferenceBook, Reviewer, Run, Stages, Table,
)


EXPORT = """문서,개정,자료그룹,적용대상,시작,종료,요금,일수
terms,v1,shop,item1,2024-01-01,2026-01-01,2000,7
terms,v2,shop,item1,2026-01-01,계속,3000,14
"""
TABLE = Table("문서", "개정", "자료그룹", "적용대상", "시작", "종료", "계속",
              (("fee", "요금"), ("days", "일수")))
FIELDS = (Field("fee", "배송비", "KRW"), Field("days", "반품 기한", "calendar_days"))


def completed_turn(number, build, final):
    # Map the application's actual, approved record. Missing stage data stays None.
    run = Run(project="demo", collection="delivery", revision=1, request=number,
              attempt="first", build=build, entity="item1", effective=date(2026, 3, 1),
              subject="reader", conditions="test1")
    sent = (
        Excerpt(("terms", "v2", "fee"), "item1", "배송비: 3,000원"),
        Excerpt(("terms", "v2", "days"), "item1", "반품 기한: 14일"),
    )
    stages = Stages(run, sent=sent, retrieved=(("terms", "v2", "fee"), ("terms", "v2", "days")),
                    generated="배송비는 3,000원입니다. 반품 기한은 2주입니다.", cache_hit=False)
    return Answer(run, "배송비와 반품 기한은?", final, stages)


def example():
    with ReferenceBook(project="demo", collection="delivery", groups=("shop",)) as book:
        book.sync(Manifest(revision=1, base=None, pages=1, changes=1, documents=1, versions=2, chunks=4),
                  TABLE.csv_pages(StringIO(EXPORT)))
        reviewer = Reviewer(book, FIELDS)
        earlier = completed_turn("one", "release1", "배송비는 2,000원입니다. 반품 기한은 2주입니다.")
        later = completed_turn("two", "release2", "반품 기한은 14일입니다. 배송비는 3000원입니다.")
        before, after = reviewer.review(earlier), reviewer.review(later)
        return dict(before=before.counts(), inspect=[f.inspect for f in before.findings],
                    after=after.counts(), recheck=reviewer.compare(before, after))


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
