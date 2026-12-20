"""Optional prose model. No new credential or running server required."""

from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from redrag.sdk.answer_privacy import LocalModel
from redrag.sdk.answer_review import Answer, Candidates, Excerpt, FAQIndex, Stages, review_text
from redrag.sdk.ledger import LocalError
from test_answer_review import RUN


MOCK = "redrag.sdk.answer_review.narrative._local_json"
MODEL = LocalModel("offline", "revision1", 18081)
PAST = Excerpt(("rates", "v1", "fee"), "sku", "일반 배송은 3만 원 이상이면 무료입니다.")
CURRENT = Excerpt(("rates", "v2", "fee"), "sku", "일반 배송의 무료 기준은 5만 원입니다.")
STAGE = Stages(RUN, sent=(PAST,), cache_hit=False)
TURN = Answer(RUN, "일반 배송의 무료 기준은?", "3만 원 이상 주문하면 무료입니다.", STAGE)
SOURCES = Candidates(RUN, (CURRENT,), False)
PARTS = dict(kind="answer", needs=[dict(quote="무료 기준", status="answered")], claims=[TURN.final])
YES = dict(label="support", evidence=[dict(source=1, quote="3만 원 이상")])
NO = dict(label="contradict", evidence=[dict(source=1, quote="5만 원")])
HOLD = dict(label="insufficient", evidence=[])


def review(outputs, answer=TURN, candidates=SOURCES, budget=9):
    with patch(MOCK, side_effect=outputs) as model:
        report = review_text(answer, model=MODEL, candidates=candidates, max_calls=budget)
    return report, model.call_args_list


class NarrativeTests(unittest.TestCase):
    def test_one_shared_measurement_cannot_clear_a_second_changed_value(self):
        current = "기준은 5만 원, 유효 기간은 14일입니다."
        final = "기준은 3만 원, 유효 기간은 2주입니다."
        answer = replace(TURN, final=final, stages=replace(STAGE, sent=(replace(PAST, text=final),)))
        sources = replace(SOURCES, passages=(replace(CURRENT, text=current),))
        first = dict(label="support", evidence=[dict(source=1, quote=final)])
        second = dict(label="support", evidence=[dict(source=1, quote=current)])
        report, calls = review([dict(PARTS, claims=[final]), first, second], answer, sources)
        claim, = report.claims
        self.assertEqual((report.state, len(calls)), ("partial", 3))
        self.assertEqual(claim.actual_input.label, "support")
        self.assertEqual(claim.business_candidates.label, "scope_review")
        self.assertEqual(claim.business_candidates.evidence[0].ref, CURRENT.ref)

    def test_number_only_highlight_does_not_cover_the_unit_and_wrapped_units_still_count(self):
        current = "기준은 5\n원입니다."
        final = "기준은 3\n원입니다."
        answer = replace(TURN, final=final, stages=None)
        sources = replace(SOURCES, passages=(replace(CURRENT, text=current),))
        support = dict(label="support", evidence=[dict(source=1, quote=current)])
        report, _ = review([dict(PARTS, claims=[final]), support], answer, sources)
        self.assertEqual(report.claims[0].business_candidates.label, "scope_review")
        result, _ = review([dict(PARTS, claims=["3"]), support], answer, sources)
        self.assertEqual(result.uncovered_markers, 1)

    def test_no_keyword_hit_for_an_exception_still_leaves_partial_coverage(self):
        records = replace(SOURCES, snapshot_count=2)
        result, _ = review([PARTS, YES, NO], candidates=records)
        self.assertEqual(result.reference_selection, "search_subset")
        self.assertFalse(result.more_candidates)
        self.assertEqual(result.state, "partial")
        self.assertEqual(result.claims[0].business_candidates.label, "contradict")

    def test_closed_index_blocks_previously_selected_rows_even_during_review(self):
        with FAQIndex(run=RUN, passages=(CURRENT,), expected_count=1) as index:
            full = index.entire_snapshot(TURN)
            subset = index.search(TURN)
        for rows in (full, subset):
            result, calls = review([], candidates=rows)
            self.assertEqual((result.state, result.claims, calls), ("source_closed", (), []))

        def outputs(index, last):
            for i, value in enumerate((PARTS, YES, NO)):
                if i == last:
                    index.close()
                yield value

        for last in range(3):
            with FAQIndex(run=RUN, passages=(CURRENT,), expected_count=1) as index:
                rows = index.entire_snapshot(TURN)
                result, calls = review(outputs(index, last), candidates=rows)
                self.assertEqual((result.state, result.claims), ("source_closed", ()))
                self.assertEqual(result.calls, last+1)
                self.assertEqual(len(calls), last+1)

    def test_no_registered_fact_and_two_independent_bodies(self):
        report, calls = review([PARTS, YES, NO])
        self.assertEqual(report.state, "candidates")
        self.assertEqual(report.calls, 3)
        self.assertEqual(len(calls), 3)
        self.assertNotIn("passages", json.loads(calls[0].args[1]))
        self.assertNotIn("5만 원", calls[1].args[1])
        self.assertNotIn(PAST.text, calls[2].args[1])
        self.assertNotIn("rates", str(calls))
        statement, = report.claims
        self.assertEqual(statement.actual_input.label, "support")
        self.assertEqual(statement.business_candidates.label, "contradict")
        self.assertEqual(statement.actual_input.evidence[0].ref, PAST.ref)
        evidence = statement.business_candidates.evidence[0]
        self.assertEqual(CURRENT.text[evidence.span.start:evidence.span.end], "5만 원")
        self.assertNotIn("3만 원", repr(report))

    def test_bad_quotes_and_duplicate_reply_positions_do_not_turn_into_evidence(self):
        for evidence in (dict(source=1, quote="가짜"), dict(source=1.0, quote="5만 원"),
                         dict(source=2, quote="5만 원")):
            report, _ = review([PARTS, YES, dict(label="support", evidence=[evidence])])
            self.assertEqual(report.claims[0].business_candidates.label, "unanchored_evidence")
            self.assertEqual(report.state, "partial")
        for invalid in (dict(PARTS, claims=["작성되지 않은 문장"]), dict(PARTS, claims=["원", "원"])):
            self.assertEqual(review([invalid])[0].claims, ())
        other = replace(TURN, final=TURN.final + TURN.final)
        self.assertEqual(review([PARTS], other)[0].state, "unanchored_extraction")

    def test_invalid_quote_cannot_erase_independent_anchored_discrepancy(self):
        data = dict(PARTS, needs=[dict(quote="다른 질문", status="answered")],
                    claims=["없는 문장", TURN.final])
        result, calls = review([data, YES, NO])
        self.assertEqual(result.state, "partial")
        self.assertEqual((result.unresolved_needs, result.unresolved_claims), (1, 1))
        self.assertEqual(result.claims[0].business_candidates.label, "contradict")
        self.assertEqual(len(calls), 3)
        self.assertNotIn("없는 문장", calls[1].args[1])

    def test_overlapping_quotes_are_withheld_and_partial_refusal_preserved(self):
        result, _ = review([dict(PARTS, claims=[TURN.final, "3만 원"])])
        self.assertEqual(result.state, "unanchored_extraction")
        self.assertEqual(result.unresolved_claims, 2)
        self.assertEqual(result.needs[0][1], "unclear")
        result, _ = review([dict(PARTS, kind="refusal"), YES, NO])
        self.assertEqual(result.kind, "mixed")
        self.assertEqual(result.state, "partial")
        self.assertEqual(result.claims[0].business_candidates.label, "contradict")

    def test_scope_guard_keeps_generalization_for_review(self):
        answer = replace(TURN, question="모든 상품의 무료 기준은?", final="모든 상품은 3만 원 이상 무료입니다.")
        result, _ = review([dict(PARTS, claims=[answer.final]), YES, HOLD], answer)
        self.assertEqual(result.claims[0].actual_input.label, "scope_review")
        self.assertEqual(result.state, "partial")

    def test_partial_answers_keep_unanswered_requests_and_unextracted_numbers(self):
        answer = replace(TURN, question="무료 기준과 교환 기한은?", final=TURN.final + " 특별 할인은 7%입니다.")
        needs = [*PARTS["needs"], dict(quote="교환 기한", status="missing")]
        result, _ = review([dict(PARTS, needs=needs), YES, NO], answer)
        self.assertEqual(result.state, "partial")
        self.assertEqual(result.uncovered_markers, 1)
        self.assertEqual(result.needs[1][1], "missing")
        self.assertEqual(result.claims[0].business_candidates.label, "contradict")

    def test_one_missing_or_unavailable_axis_cannot_hide_an_observation(self):
        for change in (dict(run=replace(RUN, attempt="second")), dict(cache_hit=True), dict(sent=None)):
            report, calls = review([PARTS, NO], replace(TURN, stages=replace(STAGE, **change)))
            self.assertEqual(len(calls), 2)
            self.assertEqual(report.claims[0].actual_input.label, "unobserved")
            self.assertEqual(report.claims[0].business_candidates.label, "contradict")
            self.assertEqual(report.state, "partial")
        report, _ = review([PARTS, OSError("hidden"), NO])
        self.assertEqual(report.claims[0].actual_input.label, "unavailable")
        self.assertEqual(report.claims[0].business_candidates.label, "contradict")
        self.assertEqual(report.state, "partial")

    def test_mismatched_reference_not_shown_to_model(self):
        for bad in (replace(SOURCES, run=replace(RUN, project="other")),
                    replace(SOURCES, passages=(replace(CURRENT, entity="other"),)), None):
            report, calls = review([PARTS, YES], candidates=bad)
            self.assertEqual(len(calls), 2)
            self.assertNotIn("5만 원", str(calls))
            self.assertEqual(report.state, "partial")
        report, calls = review([PARTS, NO], answer=replace(
            TURN, stages=replace(STAGE, sent=(replace(PAST, entity="other"),))))
        self.assertEqual(report.claims[0].actual_input.label, "scope_mismatch")
        self.assertNotIn(PAST.text, str(calls))

    def test_budget_truncation_malformed_output_and_refusal_are_accounted(self):
        report, _ = review([PARTS, YES], budget=2)
        self.assertEqual(report.claims[0].business_candidates.label, "budget_exceeded")
        self.assertEqual(report.calls, 2)
        self.assertEqual(report.state, "partial")
        self.assertEqual(review([dict(PARTS, extra="free")])[0].state, "invalid_output")
        self.assertEqual(review([], replace(TURN, final="가"*1300))[0].state, "too_long")
        self.assertEqual(review([], replace(TURN, final=None, state="missing"))[0].calls, 0)
        result, _ = review([dict(kind="refusal", needs=[], claims=[])], replace(TURN, final="알 수 없습니다."))
        self.assertEqual(result.state, "partial")
        self.assertEqual(result.kind, "refusal")
        self.assertEqual(result.calls, 1)
        with self.assertRaises(LocalError):
            review([], budget=True)

    def test_disagreement_requires_two_distinct_sources_and_more_hits_are_disclosed(self):
        records = Candidates(RUN, (PAST, CURRENT), True)
        opposing = dict(label="conflict", evidence=[YES["evidence"][0], dict(source=2, quote="5만 원")])
        result, _ = review([PARTS, YES, opposing], candidates=records)
        self.assertEqual(result.claims[0].business_candidates.label, "conflict")
        self.assertTrue(result.more_candidates)
        same_source = dict(label="conflict", evidence=YES["evidence"]*2)
        repeated, _ = review([PARTS, YES, same_source], candidates=records)
        self.assertEqual(repeated.claims[0].business_candidates.label, "invalid_output")
        self.assertEqual(review([PARTS, YES, NO], candidates=replace(SOURCES, more=True))[0].state, "partial")
