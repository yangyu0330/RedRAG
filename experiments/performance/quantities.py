"""Controlled provider outputs for Korean quantity counterexamples. No LLM calls."""

from collections import Counter
from datetime import date
import json
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd() / "src"))

from redrag.sdk.answer_review import Answer, Candidates, Excerpt, Run, Stages
from redrag.sdk.answer_review.narrative import _review_text

CHANGES = (
    ("3만 원", "3억 원"), ("3천 원", "3만 원"), ("3,000원", "3,000만 원"),
    ("5일", "5영업일"), ("5영업일", "5일"), ("10%", "10%p"),
    ("1주", "1개월"), ("2만 3천 원", "2억 3천 원"), ("1,500원", "1,600원"),
    ("3개", "3개월"), ("5만 원", "5만 달러"), ("2회", "2명"),
)
EQUIVALENT = (
    ("3,000원", "3천 원"), ("2만 원", "20,000원"), ("2주", "14일"),
    ("3개월", "3개월"), ("14영업일", "14 영업일"), ("1만 5천 원", "15,000원"),
    ("3.5%", "3.5%"), ("1,250달러", "1250달러"), ("3억 원", "3억원"),
    ("1년", "1년"), ("2건", "2건"), ("2개", "2개"),
)


def check(source, value, initial):
    run = Run("store", "help", 1, "r", "attempt", "build", "sku", date(2026, 1, 1), "user", "approved")
    excerpt = Excerpt(("terms", "v1", "fee"), "sku", f"적용 기준은 {source}입니다.")
    answer = Answer(run, "적용 기준은?", f"기준은 {value}입니다.", Stages(run, (excerpt,), cache_hit=False))
    rows = Candidates(run, (excerpt,), False, 1)
    responses = {
        "extract": dict(kind="answer", needs=[dict(quote="기준", status="answered")], claims=[answer.final]),
        "compare": dict(label=initial, evidence=[dict(source=1, quote=excerpt.text)]),
        "grounding_review": dict(code="paraphrase", excerpt=excerpt.text),
        "grounding_challenge": dict(code="clear"),
    }

    def provider(payload, *, name, **options):
        return responses[name]

    return _review_text(answer, rows, 9, provider, countercheck=True, pools=(rows, None))


def run():
    totals = Counter()
    for source, value in CHANGES:
        support = check(source, value, "support")
        warning = check(source, value, "contradict")
        totals["changes"] += 1
        totals["support_held"] += (support.state == "partial"
                                  and support.claims[0].actual_input.label == "scope_review"
                                  and support.claims[0].business_candidates.label == "scope_review")
        totals["disclosure_kept"] += support.disclosure[0].restricted.label == "support"
        totals["warning_retained"] += bool(warning.countercheck and warning.countercheck.decision == "retain")
        totals["calls_on_changes"] += warning.calls
    for source, value in EQUIVALENT:
        report = check(source, value, "support")
        totals["equivalent"] += 1
        totals["equivalent_supported"] += report.state == "candidates"
    return dict(totals)


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
