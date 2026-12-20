"""Local before/after contract examples, using the SDK and synthetic billing strings."""

from dataclasses import replace
from io import StringIO
import json

from examples.python.review_business_answer import EXPORT, FIELDS, TABLE, completed_turn
from redrag.sdk.answer_review import Manifest, ReferenceBook, Reviewer

from .projection import decode, project


WRONG = "배송비는 2,000원입니다. 반품 기한은 2주입니다."
CORRECT = "반품 기한은 14일입니다. 배송비는 3,000원입니다."


def examples():
    first = completed_turn("r1", "one", WRONG)
    fixed = completed_turn("r2", "two", CORRECT)
    current, days = first.stages.sent
    past = replace(current, ref=("terms", "v1", "fee"), text="배송비: 2000원")
    stale = replace(first.stages, sent=(past, days), generated=WRONG)
    before = dict(
        outdated=replace(first, stages=replace(stale, retrieved=(past.ref, days.ref))),
        assembly=replace(first, stages=replace(stale, retrieved=(current.ref, past.ref, days.ref))),
        generation=replace(first, stages=replace(first.stages, generated=WRONG)),
        postprocessing=first,
        unobserved=replace(first, stages=None),
    )
    changed = replace(fixed.run, conditions="test2")
    after = dict(
        corrected=fixed,
        missing=replace(fixed, final="반품 기한은 14일입니다."),
        input_differs=replace(fixed, stages=replace(stale, run=fixed.run, retrieved=(past.ref, days.ref))),
        conditions_changed=replace(fixed, run=changed, stages=replace(fixed.stages, run=changed)),
    )
    return before, after


def run():
    before, after = examples()
    result = {}
    with ReferenceBook(project="demo", collection="delivery", groups=("shop",)) as book:
        book.sync(Manifest(1, None, 1, 1, 1, 2, 4), TABLE.csv_pages(StringIO(EXPORT)))
        reviewer = Reviewer(book, FIELDS)
        for case, answer in before.items():
            old = reviewer.review(answer)
            body = project(old)
            if decode(json.dumps(body).encode(), len(FIELDS)) != body:
                raise ValueError("metadata_mismatch")
            comparisons = {key: reviewer.compare(old, reviewer.review(new)) for key, new in after.items()}
            result[case] = dict(inspect=body["claims"][0]["inspect"], rechecks=comparisons)
    return result


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
