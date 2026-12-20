"""Deterministic Korean field-review workload. Synthetic examples, no model or network.

From a checkout, run this script against that checkout's src. The exact-value
cases cross fixed display templates with two prices and independent mistakes
in either, neither or both of two fields. Refusals and unsafe interpretations
are a separate population. No score here estimates open-ended FAQ quality.
"""

import argparse
from collections import Counter
from datetime import date
import json
from math import ceil
from pathlib import Path
import sys
from time import perf_counter_ns

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd() / "src"))
from redrag.sdk.answer_review import (
    Answer, DisclosureReview, DisclosureRule, Document, Excerpt, Field, Manifest, Page,
    Part, ReferenceBook, Reviewer, Run, Stages,
)

FIELDS = (Field("fee", "배송비", "KRW", ("배송 요금",)), Field("days", "반품 기한", "calendar_days"))
QUESTION = "배송비와 반품 기한은?"
AS_OF = date(2026, 3, 1)
# Amounts, displayed forms and expected values are independent of the parser.
PRODUCTS = (
    ("a", ((3000, "3천 원", "3,000원"), (4000, "4천 원", "4,000원"))),
    ("b", ((12500, "1만 2천 500원", "1만 2,500원"), (13500, "1만 3천 500원", "1만 3,500원"))),
)
TEMPLATES = {
    "sentence": "배송비는 {won}입니다. 반품 기한은 {day}입니다.",
    "aliases": "배송 요금: {won}; 반품기한: {week}",
    "comma": "배송비: {won}, 반품 기한: {day}",
    "comma_reversed": "반품기한은 {week}, 배송비는 {won}입니다.",
    "conjunction": "배송비는 {won}이고 반품 기한은 {day}입니다.",
    "conjunction_comma": "배송비는 {won}이며, 반품 기한은 {week}입니다.",
    "amount": "배송비는 {digits}입니다. 반품 기한은 {day}입니다.",
    "amount_mixed": "반품 기한은 {week}이고 배송 요금은 {mixed}입니다.",
    "amount_conjunction": "배송 요금은 {digits}이며 반품기한은 {day}이에요.",
    "bold_labels": "**배송비**: {won}\n**반품 기한**: {week}",
    "bold_values": "배송비는 **{won}**입니다. 반품 기한은 **{day}**입니다.",
    "compact": "배송비={won},반품기한={day}",
    "unordered": "- 배송비: {won}\n- 반품 기한: {day}",
    "numbered": "1. 배송비: {won}\n2. 반품 기한: {week}",
    "parenthesis": "1) 배송 요금: {digits}\n2) 반품 기한: {day}",
    "bullets": "• 배송비：{mixed}\n• 반품 기한：{week}",
    "markdown": "* **배송비:** {won}\n* **반품 기한:** {day}",
    "markdown_mixed": "- **배송 요금**: **{digits}**\n- **반품 기한**: **{week}**",
}
# No standalone unconditional amount is established by these whole phrases.
HOLD = (
    "배송비는 3,00원입니다.", "배송비: 03,000원", "배송비는 3.5만원입니다.", "배송비: 4천~5천 원",
    "배송비: 4,000원 이상", "배송비는 -4천 원입니다.", "배송비는 4천 원이 아닙니다.",
    "배송비는 보통 4,000원입니다.", "다른 상품의 배송비: 4천 원", "배송비: 4천 원, 회원 기준",
    "반품 기한은 21영업일입니다.", "반품 기한은 3주 이내입니다.", "반품 기한은 3주가 아닙니다.",
    "배송비 4,000원, 반품 기한 21일인가요?", "회원이면 배송비는 4천 원이고 반품 기한은 21일입니다.",
    "배송비는 4천 원이고 반품 기한은 21일일 수도 있습니다.", "배송비: 1만 20,000원",
    "**배송비: 4,000원", "배송비: 4천 3천 원", "배송비: 1만 00원", "배송비는 4,000원 또는 무료입니다.",
    "배송비: 1천 2000원", "배송비: 2만원짜리", "알 수 없습니다.",
)


def exact_examples():
    for sku, prices in PRODUCTS:
        for template, text in TEMPLATES.items():
            for fee, digits, mixed in prices:
                for days in (14, 21):
                    final = text.format(won=f"{fee:,}원", digits=digits, mixed=mixed, day=f"{days}일", week=f"{days//7}주")
                    yield sku, template, final, {"fee": fee, "days": days}


def setup(book):
    truth = {sku: {"fee": prices[0][0], "days": 14} for sku, prices in PRODUCTS}
    docs = tuple(Document(sku, "sales", tuple(Part("v1", name, sku, name, value, AS_OF, None)
                                              for name, value in row.items())) for sku, row in truth.items())
    book.sync(Manifest(1, None, 1, 2, 2, 2, 4), [Page(1, docs)])
    return truth


def request(sku, values, final, number):
    run = Run("shop", "catalog", 1, f"r{number}", "first", "app", sku, AS_OF, "reader", "fixed")
    sent = (Excerpt((sku, "v1", "fee"), sku, f"배송비: {values['fee']}원"),
            Excerpt((sku, "v1", "days"), sku, "반품 기한: 14일"))
    stage = Stages(run, sent, tuple(s.ref for s in sent), f"배송비: {values['fee']}원. 반품 기한: 14일.", False)
    return Answer(run, QUESTION, final, stage)


def exercise(book, repeats, shared=False):
    truth = setup(book)
    reviewer = Reviewer(book, FIELDS)
    disclosure = DisclosureReview(book, FIELDS, subject="reader", conditions="fixed", rules=(
        DisclosureRule("sales", "fee", "restricted"), DisclosureRule("sales", "days", "shareable")))
    counts = Counter()
    by_style = Counter()
    workload = []
    joint = getattr(disclosure, "review_with", None)

    def compare(answer):
        pair = reviewer.review(answer), disclosure.review(answer)
        if joint is not None and joint(reviewer, answer) != pair:
            raise RuntimeError("reviews_disagree")
        return pair

    for i, (sku, style, final, actual) in enumerate(exact_examples()):
        if shared and style not in ("sentence", "aliases"):
            continue
        target = truth[sku]
        answer = request(sku, target, final, i)
        workload.append(answer)
        result, sharing = compare(answer)
        counts["answers"] += 1
        counts["fully_compared"] += result.execution == "compared"
        predicted = {f.claim.field: f for f in result.findings}
        exact = (len(result.findings) == len(actual) and set(predicted) == set(actual)
                 and all(f.claim.value == actual[k] and f.claim.affirmative for k, f in predicted.items()))
        by_style[style] += exact
        counts["exact_answers"] += exact
        counts["fee_matches_restricted"] += actual["fee"] == target["fee"]
        marked = any(item.restricted for item in sharing.items)
        counts["restricted_detected"] += marked and actual["fee"] == target["fee"]
        counts["restricted_false"] += marked and actual["fee"] != target["fee"]
        for name, value in actual.items():
            finding = predicted.get(name)
            wrong = value != target[name]
            flagged = bool(finding and finding.business == "contradicted")
            counts["wrong_fields" if wrong else "correct_fields"] += 1
            counts["detected" if wrong else "false_alarms"] += flagged
            counts["correctly_localized"] += bool(wrong and flagged and finding.inspect == ("postprocessing",))
            counts["unread_fields"] += finding is None
    for text in HOLD:
        answer = request("a", truth["a"], text, "ambiguous")
        result, sharing = compare(answer)
        counts["ambiguous"] += 1
        counts["unsafe_assertions"] += bool(result.findings or sharing.items)
        counts["unsafe_full"] += result.execution == "compared"
    times = []
    combined = []
    for _ in range(repeats):
        for answer in workload:
            start = perf_counter_ns()
            reviewer.review(answer)
            disclosure.review(answer)
            times.append((perf_counter_ns() - start) / 1000)
            if joint is not None:
                start = perf_counter_ns()
                joint(reviewer, answer)
                combined.append((perf_counter_ns() - start) / 1000)

    def timings(values):
        values.sort()
        return {"n": len(values), **{f"p{p}": round(values[ceil(p * len(values)/100) - 1], 2)
                                     for p in (50, 95)}}

    return {"observations": dict(counts), "exact_by_style": dict(by_style),
            "two_reviews_us": timings(times), "joint_us": timings(combined) if combined else None}


def run(repeats, shared=False):
    with ReferenceBook(project="shop", collection="catalog", groups=("sales",)) as book:
        return exercise(book, repeats, shared)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--shared", action="store_true", help="Time only forms fully supported in both versions")
    args = parser.parse_args()
    if not 1 <= args.repeats <= 1000:
        parser.error("Use 1–1000 repeats")
    print(json.dumps(run(args.repeats, args.shared), indent=2))
