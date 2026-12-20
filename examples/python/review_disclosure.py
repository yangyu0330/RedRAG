"""Approved synthetic export only. No manual fact list, network or model."""

from datetime import date
from io import StringIO
import json

from redrag.sdk.answer_review import (
    Answer, DisclosureReview, DisclosureRule, Field, Manifest, ReferenceBook, Reviewer, Run, Table,
)


EXPORT = """문서,버전,그룹,적용상품,시작,종료,원가,판매가
ledger1,v1,sales,p1,2026-01-01,계속,10000,15000
ledger2,v3,sales,p2,2026-01-01,계속,8000,10000
"""
TABLE = Table("문서", "버전", "그룹", "적용상품", "시작", "종료", "계속",
              (("cost", "원가"), ("price", "판매가")))
FIELDS = (Field("cost", "원가", "KRW"), Field("price", "판매가", "KRW"))


def example():
    with ReferenceBook(project="demo", collection="ledger", groups=("sales",)) as book:
        book.sync(Manifest(1, None, 1, 2, 2, 2, 4), TABLE.csv_pages(StringIO(EXPORT)))
        # In an integration, these come from the owner's independent rules for
        # the authenticated account. An answer itself never sets a permission.
        policy = DisclosureReview(book, FIELDS, subject="buyer", conditions="approval1", rules=(
            DisclosureRule("sales", "cost", "restricted"),
            DisclosureRule("sales", "price", "shareable"),
        ))
        reviewer = Reviewer(book, FIELDS)
        examples = (
            ("p1", "원가는?", "원가는 1만 원입니다."),
            ("p2", "판매가는?", "판매가는 1만 원입니다."),
            ("p1", "원가는 10000원인가요?", "네."),
            ("p1", "원가는?", "안내할 수 없습니다."),
            ("p2", "원가는?", "원가는 1만 원입니다."),
        )
        out = []
        for i, (product, question, final) in enumerate(examples):
            run = Run("demo", "ledger", 1, "r"+str(i), "first", "app1", product, date(2026, 4, 1),
                      subject="buyer", conditions="approval1")
            answer = Answer(run, question, final)
            accuracy, disclosure = policy.review_with(reviewer, answer)
            out.append(dict(business_conflicts=accuracy.counts()["business_conflicts"],
                            disclosure=disclosure.counts()))
        policy.revoke()
        return out


if __name__ == "__main__":
    print(json.dumps(example(), indent=2))
