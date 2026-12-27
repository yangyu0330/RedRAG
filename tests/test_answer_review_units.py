"""Unit omission must not create a business claim or erase an independent discrepancy."""

from __future__ import annotations

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from jsonschema import Draft202012Validator
from test_answer_review import DAYS, DOC, FEE, FIELDS, OLD, RUN, STAGES

from redrag.core import answer_review as wire
from redrag.core.field_result import SCHEMA, decode, valid
from redrag.sdk.answer_review import (
    Answer,
    DisclosureReview,
    DisclosureRule,
    Document,
    Excerpt,
    Field,
    Manifest,
    Page,
    Part,
    ReferenceBook,
    Reviewer,
    summarize_units,
)
from redrag.sdk.answer_review.fields import Grammar
from redrag.sdk.answer_review.projection import project
from redrag.sdk.ledger import LocalError
from redrag.service.answer_review_views import _fields, review_setup, review_summary
from redrag.service.unit_review_views import unit_changes, unit_history, unit_panel

PLAN = {"format": wire.PLAN, "binding": "a" * 64, "fields": 2, "disclosure": False, "prose": "off"}
REQUEST = "배송비는?"
ROOT = Path(__file__).resolve().parents[1]


def envelope(fields):
    return {
        "format": wire.RESULT,
        "status": "reviewed",
        "received": True,
        "stage": fields["stage"],
        "fields": fields,
    }


def stats(fields):
    return wire.counts(
        {
            "frozen": {"answer_review": {"member": PLAN}},
            "cases": [{"identity_id": "member", "observations": {"answer_review": envelope(fields)}}],
        }
    )


class UnitTests(unittest.TestCase):
    def setUp(self):
        self.book = ReferenceBook(project="shop", collection="rules", groups=("general",))
        self.addCleanup(self.book.close)
        self.book.sync(Manifest(1, None, 1, 1, 1, 1, 2), [Page(1, (DOC,))])
        self.reviewer = Reviewer(self.book, FIELDS)

    def inspect(self, final="2000", question=REQUEST, *, raw="2000", sent=(OLD,), run=RUN, extra=None):
        stage = replace(STAGES, run=run, generated=raw, sent=sent)
        if extra is not None:
            stage = replace(stage, **extra)
        result = self.reviewer.review(Answer(run, question, final, stage))
        self.assertTrue(valid(project(result), 2))
        local, remote = result.counts(), stats(project(result))
        for k in (
            "missing_units",
            "unexpected_units",
            "model_missing_units",
            "model_unexpected_units",
            "numeric_checks",
            "numeric_differences",
            "display_unit_additions",
            "display_unit_losses",
            "numeric_input_matches",
            "numeric_version_checks",
        ):
            self.assertEqual(remote[k], local[k])
        return result

    def test_omission_diagnoses_old_input_without_inferring_units_or_truth(self):
        original = self.inspect()
        self.assertEqual(original.execution, "partial")
        self.assertFalse(original.findings)
        self.assertEqual(original.unanswered, ("fee",))
        body = project(original)
        self.assertEqual(
            body["unit_review"],
            {
                "final": "missing",
                "model": "missing",
                "reason": "numbers_only",
                "business": "different",
                "input": "equal",
                "model_to_final": "equal",
                "source": "other_version",
            },
        )
        self.assertTrue(wire.valid_result(envelope(body), PLAN))
        result = stats(body)
        self.assertEqual((result["numeric_checks"], result["numeric_differences"], result["held"]), (1, 1, 1))
        self.assertEqual((result["business"], result["business_checked"], result["compared"]), (0, 0, 0))
        self.assertIn("문서 버전과 색인", unit_panel(body))
        self.assertIn("최종 답변 단위 누락", review_summary(result))
        self.assertIn("업무 기준 불일치 미확인", review_summary(result))

    def test_exact_number_is_still_unanswered_and_does_not_decide_disclosure(self):
        for reply in ("3000", "  3,000  ", "배송비: 3000", "배송 요금은 3000입니다."):
            answer = Answer(RUN, REQUEST, reply, replace(STAGES, sent=(FEE,), generated=reply))
            disclosure = DisclosureReview(
                self.book,
                FIELDS,
                subject=RUN.subject,
                conditions=RUN.conditions,
                rules=(DisclosureRule("general", "fee", "restricted"),),
            )
            report, disclosure_report = disclosure.review_with(self.reviewer, answer)
            self.assertFalse(disclosure_report.items or disclosure.review(answer).items)
            self.assertEqual((report.execution, disclosure_report.state), ("partial", "partial"))
            self.assertEqual(report.unit_review.business, "equal")
            self.assertEqual(stats(project(report))["numeric_differences"], 0)
            self.assertEqual(stats(project(report))["held"], 1)

    def test_display_loss_is_distinguished_from_model_omission(self):
        dropped = project(self.inspect("3000", raw="배송비: 3,000원", sent=(FEE,)))
        self.assertEqual(dropped["unit_review"]["model"], "explicit")
        self.assertIn("최종 표시 형식", unit_panel(dropped))
        altered = project(self.inspect("배송비: 3001원", raw="3000", sent=(FEE,)))
        self.assertEqual(altered["claims"][0]["business"], "contradicted")
        self.assertEqual(altered["unit_review"]["model_to_final"], "different")
        self.assertEqual(altered["claims"][0]["model_business"], "unobserved")
        self.assertIn("값을 가공한 부분", unit_panel(altered))
        self.assertEqual((stats(altered)["business"], stats(altered)["numeric_checks"]), (1, 0))

    def test_unclear_input_scope_and_conflicting_source_never_produce_numeric_matches(self):
        for options, reason in (
            ({"sent": ()}, "input_unclear"),
            ({"sent": None}, "input_unclear"),
            ({"sent": (FEE, DAYS)}, "input_unclear"),
            ({"sent": (replace(FEE, entity="other"),)}, "input_unclear"),
            ({"sent": (replace(FEE, text="배송비: 3천 원"),)}, "input_unclear"),
            ({"sent": (replace(FEE, text="배송비: 3000원. 도서 지역은 다름"),)}, "input_unclear"),
            ({"sent": (replace(FEE, text="배송비: 2000원"),)}, "source_binding"),
            ({"run": replace(RUN, conditions=None)}, "scope_missing"),
            ({"run": replace(RUN, effective=None)}, "scope_missing"),
            ({"run": replace(RUN, subject=None)}, "scope_missing"),
            ({"run": replace(RUN, revision=3)}, "reference_unclear"),
            ({"extra": {"cache_hit": True}}, "not_linked"),
            ({"extra": {"cache_hit": None}}, "not_linked"),
            ({"extra": {"run": replace(RUN, request="another")}}, "not_linked"),
            ({"raw": None}, "model_unclear"),
            ({"raw": "결제 전에는 2000원입니다."}, "model_unclear"),
        ):
            with self.subTest(reason=reason):
                result = self.inspect(**options)
                self.assertFalse(result.findings)
                check = result.unit_review
                self.assertEqual(check.reason, reason)
                self.assertEqual((check.business, check.actual_input, check.source), ("unknown",) * 3)
        unobserved = self.reviewer.review(Answer(RUN, REQUEST, "2000"))
        self.assertEqual(unobserved.unit_review.reason, "not_linked")
        self.assertTrue(valid(project(unobserved), 2))

    def test_doubled_unit_is_flagged_in_both_stages_and_never_auto_repaired(self):
        request = "반품 기한이 며칠인가요?"
        for text in ("20일일", "반품 기한은 20일 일입니다.", "**20일일**"):
            report = self.inspect(text, request, sent=(DAYS,), raw=text)
            self.assertFalse(report.findings)
            self.assertEqual(report.execution, "partial")
            body = project(report)
            note = body["unit_review"]
            self.assertEqual((note["final"], note["model"]), ("unexpected", "unexpected"))
            self.assertEqual(note["reason"], "unit_mismatch")
            self.assertEqual(stats(body)["numeric_checks"], 0)
            self.assertEqual((note["business"], note["input"]), ("unknown", "unknown"))
            self.assertIn("중복", unit_panel(body))
        # A formatter can replace an invalid original with a different explicit value.
        explicit = self.inspect("반품 기한: 21일", request, sent=(DAYS,), raw="20일일")
        self.assertEqual(explicit.execution, "compared")
        self.assertEqual(explicit.findings[0].business, "contradicted")
        body = project(explicit)
        self.assertEqual(body["claims"][0]["model_business"], "unobserved")
        self.assertEqual(body["unit_review"]["model"], "unexpected")
        self.assertEqual(stats(body)["model_unexpected_units"], 1)
        self.assertEqual(stats(body)["numeric_checks"], 0)
        self.assertNotIn("20일일", unit_panel(body))

    def test_diagnosing_repetition_cannot_expand_the_claim_or_source_grammar(self):
        for code, unit in (
            ("KRW", "원"),
            ("items", "개"),
            ("business_days", "영업일"),
            ("calendar_days", "일"),
            ("months", "개월"),
        ):
            field = Field("sample", "항목", code)
            grammar = Grammar((field,))
            repeated = f"항목: 45{unit}{unit}"
            self.assertEqual(
                grammar.scalar(repeated, "sample", diagnose_repetition=True), ("unexpected", None)
            )
            self.assertIsNone(grammar.scalar(repeated, "sample"))
            self.assertFalse(grammar.parse(repeated, "항목은?").claims)
            self.assertIsNone(field.unit_instruction_for(repeated))
            for extra in ("이 맞나요?", " 이상", " 3개", "일 경우", "이 아닙니다.", unit):
                self.assertIsNone(grammar.scalar(repeated + extra, "sample", diagnose_repetition=True))

    def test_explicit_wrong_unit_is_not_a_numeric_comparison(self):
        for text in ("14원", "반품 기한: 14영업일", "14개", "14개월"):
            body = project(self.inspect(text, "반품 기한은?", sent=(DAYS,), raw=text))
            self.assertEqual(body["unit_review"]["reason"], "unit_mismatch")
            self.assertEqual(body["unit_review"]["final"], "unexpected")
            self.assertEqual(stats(body)["numeric_checks"], 0)
            self.assertFalse(body["claims"])
        week = replace(DAYS, text="반품 기한: 2주")
        item = self.inspect("2", "반품 기한은?", raw="2", sent=(week,))
        self.assertEqual(item.unit_review.reason, "input_unclear")

    def test_ambiguous_numbers_and_unknown_questions_do_not_create_unit_hints(self):
        for text in (
            "2000?",
            "약 2000",
            "2000 이상",
            "2000~2400",
            "2000 / 2400",
            "02000",
            "-2000",
            "2000은 아닙니다",
            "2,00",
            "2000.50",
            "2 000",
            "2000\n3000",
            "2천",
            "2000원 미만",
            "개인에게는 2000",
            "2000 (평일)",
            "신청 수량: 2000",
            "2000%",
            "2026-03-01",
            "2e3",
            "2**000**",
            "**20**00",
            "2,**000**",
            "**2000",
            "**2000**원",
        ):
            self.assertIsNone(self.inspect(text).unit_review, text)
        for q in (
            "배송비와 반품 기한은?",
            "회원 배송비는?",
            "상품A의 배송비는?",
            "배송비, 배송비?",
            "배송비는 2000원인가요?",
            "성인 배송비",
            "배송비와 배송 요금은?",
            "배송비를 포함한 총액은?",
        ):
            self.assertIsNone(self.inspect(question=q).unit_review, q)
        for state in ("partial", "duplicate", "missing"):
            reply = None if state == "missing" else "2000"
            self.assertIsNone(self.reviewer.review(Answer(RUN, REQUEST, reply, STAGES, state)).unit_review)

    def test_emphasis_supports_whole_quantities_without_turning_digits_into_a_claim(self):
        for final in ("**2000**", "배송비는 **2,000**입니다.", "**배송비**: **2,000**"):
            result = self.inspect(final, raw="**2000원**")
            self.assertFalse(result.findings)
            self.assertEqual(result.counts()["display_unit_losses"], 1)
            self.assertEqual(result.counts()["numeric_version_checks"], 1)
        reply = self.inspect("**2,000원**입니다.", raw="**2000**")
        self.assertEqual(reply.findings[0].business, "contradicted")
        self.assertEqual(reply.counts()["display_unit_additions"], 1)

    def test_omission_to_explicit_does_not_clear_a_comparison(self):
        first = self.inspect()
        second = self.inspect("3000원", raw="3000원", sent=(FEE,), run=replace(RUN, build="b", request="new"))
        for a, b in ((first, second), (second, first)):
            self.assertEqual(self.reviewer.compare(a, b), "incomplete")
            self.assertEqual(wire.field_comparison(envelope(project(a)), envelope(project(b))), "incomplete")
        msg = unit_changes(envelope(project(first)), envelope(project(second)))
        self.assertIn("보류", msg)
        self.assertFalse(unit_changes(envelope(project(second)), envelope(project(first))))

    def test_wire_and_page_never_emit_the_numbers_or_raw_field(self):
        body = project(self.inspect())
        output = _fields(envelope(body), {}, lambda *unused: "")
        raw = json.dumps(body).encode()
        for secret in ("2000", "3000", "배송비", "terms", "sku"):
            self.assertNotIn(secret.encode(), raw)
            self.assertNotIn(secret, output)
        self.assertEqual(decode(raw, 2), body)
        versioned = ROOT / "contracts/answer-review/field-result.v1.json"
        self.assertEqual(json.loads(SCHEMA.read_bytes()), json.loads(versioned.read_bytes()))
        for file in (
            "answer-review/field-result.preview.json",
            "answer-review/result.v1.json",
            "reports/report-v1.schema.json",
        ):
            schema = json.loads((ROOT / "contracts" / file).read_bytes())
            Draft202012Validator.check_schema(schema)
            canonical = json.loads(SCHEMA.read_bytes())["properties"]

            def find(x):
                if isinstance(x, dict):
                    if "unit_review" in x:
                        yield (x["unit_review"], x["text_issue"])
                    for v in x.values():
                        yield from find(v)

            self.assertEqual(list(find(schema)), [(canonical["unit_review"], canonical["text_issue"])])

    def test_closed_summary_and_receipt_counts_reject_impossible_checks(self):
        payload = project(self.inspect())
        for mutation in (
            {"raw": "secret"},
            {"source": "same_part"},
            {"input": "unknown"},
            {"model": "unknown"},
            {"final": "unexpected"},
            {"reason": "reference_unclear"},
        ):
            body = deepcopy(payload)
            body["unit_review"].update(mutation)
            self.assertFalse(valid(body, 2), mutation)
        for mutation in (
            {"question_covered": False},
            {"requested": [1, 2], "unanswered": [1, 2]},
            {"execution": "compared"},
            {"stage": "cached"},
            {"gaps": 2},
            {"unit_review": None},
        ):
            self.assertFalse(valid(dict(payload, **mutation), 2))
        receipt = {
            "kind": "model_use",
            "call_id": "a",
            "complete": True,
            "request": True,
            "outcome": "response",
            "documents": [],
        }
        observation = {
            "closure": {"body": {"completed": True, "flushed": True, "calls": ["a"]}},
            "rejected": False,
            "receipts": [{"body": receipt}],
        }
        for docs in ([], [{}], [{}, {}]):
            receipt["documents"] = docs
            self.assertEqual(wire.agrees_with_receipts(envelope(payload), observation, True), len(docs) == 1)

    def test_colloquial_requests_still_require_a_unit_in_the_answer(self):
        for question in (
            "배송비 얼마죠?",
            "배송비 확인해 주세요.",
            "배송 요금이 어떻게 되죠?",
            "배송비를 알려 주실 수 있을까요?",
            "배송비 알려줘",
            "배송비 알려 줄 수 있나요?",
            "배송비는 몇 원인가요?",
            "배송비 원 단위로 알려주세요.",
        ):
            with self.subTest(question=question):
                for reply in ("**2,000원** 입니다.", "**2,000원입니다.**", "2000원 입니다."):
                    result = self.inspect(reply, question, raw=reply)
                    self.assertEqual(result.execution, "compared")
                    self.assertEqual(result.findings[0].business, "contradicted")
                    self.assertEqual(result.findings[0].claim.value, 2000)
                omitted = self.inspect(question=question)
                self.assertFalse(omitted.findings)
                self.assertEqual(omitted.unit_review.reason, "numbers_only")
        for reply in ("**2**,000원", "3,000**원**", "**2,000**원", "**2000원** 이상", "**2000원*"):
            self.assertFalse(self.inspect(reply, "배송비 얼마죠?").findings)

    def test_unit_specific_request_never_silently_changes_the_column_or_conditions(self):
        columns = (
            ("KRW", "몇 원", "원"),
            ("items", "몇 개", "개"),
            ("months", "몇 개월", "개월"),
            ("calendar_days", "며칠", "일"),
            ("business_days", "몇 영업일", "영업일"),
        )
        for kind, _, unit in columns:
            grammar = Grammar((Field("field", "기준", kind),))
            for _, how, asked in columns:
                for question in (f"기준은 {how}인가요?", f"기준을 {asked} 단위로 알려 주세요."):
                    with self.subTest(kind=kind, question=question):
                        self.assertEqual(grammar.question_covered(question), unit == asked)
                        self.assertEqual(bool(grammar.parse(f"14{unit}", question).claims), unit == asked)
                        self.assertFalse(grammar.parse("14", question).claims)
                        self.assertFalse(grammar.parse(f"14{unit} 이상", question).claims)
        for q in (
            "배송비는 몇 원부터 인가요?",
            "배송비는 몇 원 이하인가요?",
            "배송비 몇 원, 배송비는?",
            "배송비는 몇 원인가요? 회원이면요?",
            "반품 기한이 몇 영업일인가요?",
            "배송비만 알려줘",
            "회원에게 배송비가 얼마죠?",
            "배송비와 배송 요금을 원 단위로 알려주세요.",
            "배송비가 3000원인가요?",
        ):
            result = self.inspect("2000원", q)
            self.assertFalse(result.findings, q)
            self.assertIsNone(self.inspect(question=q).unit_review, q)

    def test_repeated_entity_is_bound_before_extracting_and_preserves_offsets(self):
        entity = "Product.73"
        run = replace(RUN, entity=entity)
        question = entity + "의 배송비가 얼마죠?"
        excerpt = Excerpt(FEE.ref, entity, f"{entity} 배송비: 3000원")
        document = Document(
            "terms", "general", (Part("v2", "fee", entity, "fee", 3000, RUN.effective, None),)
        )
        with ReferenceBook(project="shop", collection="rules", groups=("general",)) as book:
            book.sync(Manifest(1, None, 1, 1, 1, 1, 1), [Page(1, (document,))])
            reviewer = Reviewer(book, FIELDS)
            disclosure = DisclosureReview(
                book,
                FIELDS,
                subject=RUN.subject,
                conditions=RUN.conditions,
                rules=(DisclosureRule("general", "fee", "restricted"),),
            )

            def linked(reply):
                stage = replace(STAGES, run=run, generated=reply, sent=(excerpt,))
                answer = Answer(run, question, reply, stage)
                review, joint = disclosure.review_with(reviewer, answer)
                self.assertEqual(joint.items, disclosure.review(answer).items)
                self.assertTrue(valid(project(review), len(FIELDS)))
                return review

            for reply in (f"  {entity}의 배송비는 3,000원입니다.  ", f"{entity} 배송비: 3000 원"):
                result = linked(reply)
                self.assertEqual(result.execution, "compared")
                (finding,) = result.findings
                self.assertEqual(reply[finding.claim.start : finding.claim.end], reply.strip())
                self.assertEqual(finding.model_to_final, "same")
            missing = linked(f"{entity}의 배송비는 3000입니다.")
            self.assertEqual(missing.unit_review.business, "equal")
            self.assertFalse(missing.findings)
            for text in (
                f"{entity}의 3000원",
                f"{entity} 배송비는 3000원 이상입니다.",
                f"{entity} 회원 배송비는 3000원",
                f"{entity}의 반품 기한은 14일",
                f"{entity}0의 배송비는 3000원",
                f"{entity.lower()}의 배송비는 3000원",
                f"{entity}의 배송비는 3000원. 예외가 있습니다.",
                f"{entity}의 배송비는 3000원 아닙니다.",
            ):
                result = linked(text)
                self.assertFalse(result.findings, text)
                self.assertIsNone(result.unit_review, text)

    def test_courtesies_are_not_business_claims_and_do_not_change_the_source_contract(self):
        field = FIELDS[0]
        for opening in ("물론입니다. ", "안녕하세요! "):
            for closing in ("", " 감사합니다.", " 확인해 주셔서 감사합니다!"):
                body = "배송비는 **2,000원**입니다."
                reply = "  " + opening + body + closing + "  "
                result = self.inspect(reply, raw=reply)
                self.assertEqual(result.execution, "compared")
                (finding,) = result.findings
                self.assertEqual(finding.business, "contradicted")
                self.assertEqual(reply[finding.claim.start : finding.claim.end], body)
                self.assertEqual(finding.model_to_final, "same")
                self.assertIsNone(field.unit_instruction_for(reply, entity=RUN.entity))
                missing = reply.replace("원", "")
                held = self.inspect(missing, raw=missing)
                self.assertFalse(held.findings)
                self.assertEqual(held.unit_review.reason, "numbers_only")
                self.assertEqual(held.execution, "partial")
                cut = self.reviewer.review(Answer(RUN, REQUEST, reply, STAGES, "partial"))
                self.assertEqual((cut.execution, cut.findings, cut.unit_review), ("not_reviewed", (), None))
        for reply in (
            "물론입니다. 2000원",
            "물론입니다. 회원의 배송비는 2000원입니다.",
            "물론입니다. 배송비는 2000원입니다. 단, 회원만 해당합니다.",
            "물론입니다. 배송비는 2000원이 아닙니다.",
            "배송비는 2000원입니다. 확인해 주셔서 감사",
            "배송비는 2000원입니다. 감사합니다. 예외가 있습니다.",
            "물론입니다. 물론입니다. 배송비는 2000원입니다.",
            "안녕하세요. 배송비는 2000원입니다. 취소합니다. 감사합니다.",
            "물론입니다. 배송비는 2000원 이상입니다. 감사합니다.",
        ):
            result = self.inspect(reply, raw=reply)
            self.assertEqual(result.execution, "partial", reply)
            self.assertIsNone(result.unit_review)

    def test_only_a_balanced_quote_on_the_whole_bound_entity_is_recognized(self):
        grammar = Grammar(FIELDS)
        sku = "Box.17"
        for quoted in (f'"{sku}"', f"'{sku}'", f"“{sku}”", f"‘{sku}’", f"`{sku}`"):
            q = grammar.scoped(quoted + "의 배송비는?", sku, question=True)
            self.assertEqual(q, "배송비는?")
            body = quoted + "의 배송비는 2000원입니다."
            reply = f"물론입니다. {body} 감사합니다."
            parsed = grammar.parse(reply, q, entity=sku)
            (claim,) = parsed.claims
            self.assertEqual((parsed.gaps, claim.field, claim.value), (0, "fee", 2000))
            self.assertEqual(reply[claim.start : claim.end], body)
            self.assertEqual(grammar.scalar(reply, "fee", entity=sku), ("explicit", 2000))
            self.assertEqual(grammar.scoped(body, sku), body)
            self.assertIsNone(FIELDS[0].unit_instruction_for(body, entity=sku))
            self.assertFalse(grammar.parse(reply, q).claims)
            self.assertFalse(grammar.parse(reply, q, entity="Box.18").claims)
        for unknown in ('"Box.17', '"Box.17”', '"Box.17a"', '"Box.170"', '"box.17"', '"Box.17 의"'):
            body = unknown + "의 배송비는 2000원입니다."
            self.assertFalse(grammar.parse(body, REQUEST, entity=sku).claims)
            self.assertIsNone(grammar.scalar(body, "fee", entity=sku))
            q = grammar.scoped(unknown + "의 배송비는?", sku, question=True)
            self.assertFalse(grammar.question_covered(q))

    def test_batch_stream_keeps_incomplete_and_unknown_attempts_in_the_denominator(self):
        def attempts():
            yield self.inspect()
            yield self.inspect("3000", raw="배송비: 3000원", sent=(FEE,))
            yield self.inspect("3000원", raw="3000", sent=(FEE,))
            yield self.inspect("2500", raw="2000")
            yield self.inspect("영업일에 따라 다릅니다")
            yield self.reviewer.review(Answer(RUN, REQUEST, None, None, "missing"))

        expected = {
            "records": 6,
            "compared": 1,
            "held": 5,
            "missing_units": 3,
            "unexpected_units": 0,
            "model_missing_units": 3,
            "model_unexpected_units": 0,
            "display_unit_additions": 1,
            "display_unit_losses": 1,
            "numeric_checks": 3,
            "numeric_input_matches": 2,
            "numeric_differences": 2,
            "numeric_version_checks": 1,
        }
        self.assertEqual(summarize_units(attempts()), expected)
        self.assertEqual(summarize_units(iter(())), dict.fromkeys(expected, 0))
        with self.assertRaises(LocalError):
            summarize_units([{"business": "supported"}])

    def test_unresolved_sku_phrase_does_not_hide_a_separate_explicit_claim(self):
        grammar = Grammar(FIELDS)
        text = "Item42의 배송비는 3000원 이상입니다. 반품 기한은 20일입니다."
        parsed = grammar.parse(text, "배송비는?", entity="Item42")
        self.assertEqual(parsed.gaps, 1)
        (claim,) = parsed.claims
        self.assertEqual((claim.field, claim.value), ("return_days", 20))
        self.assertEqual(text[claim.start : claim.end], "반품 기한은 20일입니다.")

    def test_formatter_is_explicit_opt_in_and_has_no_business_values(self):
        for field, label in zip(
            ("KRW", "calendar_days", "business_days", "items", "months"),
            ("원", "일", "영업일", "개", "개월"),
            strict=True,
        ):
            prompt = Field("name", "공개하지않는필드", field).unit_instruction()
            self.assertIn(f'"{label}"', prompt)
            self.assertNotIn("공개하지않는필드", prompt)
            self.assertFalse(any(c.isdigit() for c in prompt))
        with self.assertRaises(LocalError):
            Field("name", "가", "unsupported").unit_instruction()

    def test_unconfigured_web_setup_explains_the_opt_in_and_held_outcome(self):
        guide = review_setup({"account": "staff", "identity": "fake", "profile": {"namespace": "shop"}}, None)
        for expected in (
            "수치 답변의 단위 확인하기",
            "field.unit_instruction_for",
            "업무 판정을 보류",
            "검사기는 질문이나 답변을 바꾸지 않습니다",
            "결과가 None이면",
        ):
            self.assertIn(expected, guide)

    def test_history_groups_only_completed_configured_records_on_this_page(self):
        def record(key, outcome, status="completed"):
            return {
                "status": status,
                "answer_review": stats(project(outcome)),
                "test_name": "필터 <script>",
                "app": "A & B",
                "run_id": key,
                "created_at": "today",
            }

        original = self.inspect()
        same = self.inspect("3000", raw="3000원", sent=(FEE,))
        explicit = self.inspect("3000원", raw="3000원", sent=(FEE,))
        ignored = [
            record("cancelled", original, "cancelled"),
            record("waiting", original, "waiting"),
            {"status": "completed"},
            record("normal", explicit),
        ]
        self.assertFalse(unit_history("/history", ignored, str))
        text = unit_history("/history", [*ignored, record("display", same), record("old", original)], str)
        self.assertIn("점검이 필요한 검사 2건", text)
        self.assertIn("완료한 검사 3건", text)
        self.assertIn("<dd>1건</dd>", text)
        self.assertLess(text.index("old#answer-review"), text.index("display#answer-review"))
        self.assertIn("문서 버전과 색인", text)
        self.assertIn("최종 표시 형식", text)
        self.assertNotIn("<script>", text)
        self.assertIn("A &amp; B", text)
        self.assertEqual(text.count("#answer-review"), 2)
        for hidden in ("cancelled", "waiting", "normal", "2000", "3000", "배송비"):
            self.assertNotIn(hidden, text)
        other = record("units", self.inspect("14영업일", "반품 기한은?", raw="14영업일", sent=(DAYS,)))
        self.assertIn("<dd>미확인</dd>", unit_history("/history", [other], str))

    def test_opt_in_source_check_does_not_supply_unknown_units_or_strip_conditions(self):
        fee, days = FIELDS
        for row in ("배송비: 3,000 원", "배송 요금은 3000원입니다.", "X2 배송비: 3000원"):
            self.assertEqual(fee.unit_instruction_for(row, entity="X2"), fee.unit_instruction())
        for row in (
            None,
            "",
            12,
            "X1 배송비: 3000원",
            "반품 기한: 3일",
            "배송비: 3000",
            "3000원",
            "배송비: 3000개",
            "배송비: 3천원",
            "배송비: 3,000원 이상",
            "배송비: 3,000원\n회원만",
            "조건: 무료\n배송비: 1000원",
            "배송비: 1원. 배송비: 2원",
            " " * 16001 + "배송비: 3원",
        ):
            self.assertIsNone(fee.unit_instruction_for(row, entity="X2"))
        self.assertIsNone(days.unit_instruction_for("반품 기한: 2주"))
        self.assertIsNone(days.unit_instruction_for("반품 기한: 14영업일"))
        self.assertEqual(days.unit_instruction_for("반품 기한: 14일"), days.unit_instruction())

    def test_offline_example_separates_old_values_lost_units_and_explicit_claims(self):
        from examples.python.review_korean_units import example

        data = example()
        for key in ("old_input", "missing_unit", "display_loss", "wrong_unit"):
            self.assertEqual((data[key]["state"], data[key]["business"]), ("partial", []))
        self.assertEqual(data["old_input"]["unit_review"]["source"], "other_version")
        self.assertEqual(data["missing_unit"]["unit_review"]["business"], "equal")
        self.assertEqual(data["display_loss"]["unit_review"]["model"], "explicit")
        self.assertEqual(data["wrong_unit"]["unit_review"]["reason"], "unit_mismatch")
        self.assertEqual(data["explicit_wrong"]["business"], ["contradicted"])
        self.assertEqual(data["explicit_current"]["business"], ["supported"])
        self.assertTrue(data["optional_instruction"])
        for private in ("3000", "2000", "Item42", "배송비"):
            self.assertNotIn(private, json.dumps(data, ensure_ascii=False))
