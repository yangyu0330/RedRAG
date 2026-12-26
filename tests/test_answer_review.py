"""Single-answer business review, wholly local and independent of access decisions."""

from dataclasses import replace
from datetime import date
import json
import unittest

from redrag.sdk.answer_review import (
    Answer, Document, Excerpt, Field, Manifest, Page, Part, ReferenceBook, Reviewer, Run, Stages,
)
from redrag.sdk.ledger import LocalError


FIELDS = (Field("fee", "배송비", "KRW", ("배송 요금",)), Field("return_days", "반품 기한", "calendar_days"))
RUN = Run("shop", "rules", 1, "request", "first", "buildA", "sku", date(2026, 3, 1), "reader", "conditions")
QUESTION = "배송비와 반품 기한은?"
VALID = "배송비는 3,000원입니다. 반품 기한은 14일입니다."
BAD = "배송비는 2,000원입니다. 반품 기한은 2주입니다."
FEE = Excerpt(("terms", "v2", "fee"), "sku", "배송비: 3,000원")
DAYS = Excerpt(("terms", "v2", "days"), "sku", "반품기한: 14일")
OLD = Excerpt(("terms", "v1", "fee"), "sku", "배송비: 2000원")
STAGES = Stages(RUN, (FEE, DAYS), (FEE.ref, DAYS.ref), VALID, False)
DOC = Document("terms", "general", (
    Part("v2", "fee", "sku", "fee", 3000, date(2026, 1, 1), None),
    Part("v2", "days", "sku", "return_days", 14, date(2026, 1, 1), None),
))


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.book = ReferenceBook(project="shop", collection="rules", groups=("general",))
        self.addCleanup(self.book.close)
        self.book.sync(Manifest(1, None, 1, 1, 1, 1, 2), [Page(1, (DOC,))])
        self.reviewer = Reviewer(self.book, FIELDS)

    def check(self, final=BAD, question=QUESTION, stages=STAGES, run=RUN, state="returned"):
        return self.reviewer.review(Answer(run, question, final, stages, state))

    def test_mixed_values_and_exact_local_range(self):
        result = self.check()
        self.assertEqual(result.execution, "compared")
        fee, days = result.findings
        self.assertEqual((fee.business, days.business), ("contradicted", "supported"))
        self.assertEqual(fee.inspect, ("postprocessing",))
        self.assertEqual((fee.model_business, fee.model_to_final), ("supported", "changed"))
        self.assertEqual((days.model_business, days.model_to_final), ("supported", "same"))
        self.assertEqual(days.claim.value, 14)
        self.assertEqual(BAD[days.claim.start:days.claim.end], "반품 기한은 2주입니다.")
        self.assertEqual(fee.reference.refs, (FEE.ref,))
        self.assertEqual(result.counts()["input_conflicts"], 1)
        self.assertEqual(self.check(VALID).counts()["business_conflicts"], 0)

    def test_compound_and_markdown_preserve_original_spans_and_stage_attribution(self):
        first = "**배송 요금**은 **1만 2천 500원**"
        second = "반품 기한은 **2주**입니다."
        final = f"  - {first}이며,  {second}  "
        report = self.check(final)
        self.assertEqual(report.execution, "compared")
        fee, days = report.findings
        self.assertEqual([final[f.claim.start:f.claim.end] for f in report.findings], [first, second])
        self.assertEqual((fee.claim.value, days.claim.value), (12500, 14))
        self.assertEqual((fee.inspect, days.inspect), (("postprocessing",), ()))
        corrected = "1. **반품 기한:** 14일\r\n  2) 배송비: 3천원"
        self.assertEqual(self.check(corrected).execution, "compared")
        self.assertEqual(self.check(corrected).counts()["business_conflicts"], 0)
        emphasized = "**배송비는 3천 원입니다.**\n**반품 기한은 2주입니다!**"
        observed = self.check(emphasized)
        self.assertEqual(observed.execution, "compared")
        self.assertEqual([emphasized[i.claim.start:i.claim.end] for i in observed.findings], emphasized.splitlines())
        self.assertFalse(self.check("**배송비는 3천 원인가요?**").findings)
        together = replace(FEE, text="배송비: 3,000원,반품 기한: 2주")
        evidence = self.check(final, stages=replace(STAGES, sent=(together,), generated=final))
        self.assertEqual(evidence.findings[0].inspect, ("generation",))
        self.assertEqual(evidence.findings[1].input_refs, (FEE.ref,))

    def test_explicit_pairs_require_all_labels_values_and_units(self):
        for final in ("배송비,4000원 반품 기한,14일", "배송비, 4,000원, 반품 기한, 2주",
                      "반품기한=14일 배송 요금=4천 원", "배송비,4000원 반품 기한,14일입니다."):
            report = self.check(final, "배송비와 반품 기한을 알려 주세요.")
            self.assertEqual(report.execution, "compared")
            self.assertEqual({x.claim.field: x.claim.value for x in report.findings},
                             {"fee": 4000, "return_days": 14})
        for final in ("배송비,4,00원 반품 기한,14일", "배송비,4000원 반품 기한,14일 내외",
                      "배송비,4000원 반품 기한", "배송비,4000원,14일", "배송비,반품기한,4000원,14일",
                      "배송비,4000원,,반품 기한,14일", "배송비,4천 원, 단 회원 한정"):
            self.assertFalse(self.check(final).findings, final)
        self.assertFalse(self.check(VALID, "배송비와 환불 조건을 알려 주세요.").question_covered)

    def test_integer_amounts_are_strict_and_do_not_change_other_units(self):
        for text, value in (("0원", 0), ("2천500원", 2500), ("1만 원", 10000), ("3만 700원", 30700),
                            ("1만 9,999원", 19999), ("10,000만 원", 100000000),
                            ("999,999,999,999,999원", 10**15 - 1)):
            with self.subTest(amount=text):
                item, = self.check("배송비: " + text, "배송비는?").findings
                self.assertEqual(item.claim.value, value)
        for text in ("1만 1만 원", "1만 20,000원", "1만 2 00원", "1만 00원", "1천 1,000원",
                     "3,0**00**원", "**3,0**00원", "100,000,000,000만 원", "0만 100원", "1천 0원",
                     "1억 원", "3천 원대", "1,234,567,890,123,456원", "만 원", "-3천원", "4.5천 원"):
            self.assertFalse(self.check("배송비: " + text).findings, text)
        for text in ("반품기한: 1만 일", "반품기한: 1천 주", "반품기한: 14영업일"):
            self.assertFalse(self.check(text).findings)
        self.assertEqual(self.check("네.", "배송비가 3천 원인가요?").findings[0].business, "supported")

    def test_compound_condition_question_and_negation_withhold_the_whole_sentence(self):
        for text in ("배송비: 2천 원, 반품 기한: 1주인가요?", "배송비는 2천 원이고 반품기한은 3주가 아닙니다.",
                     "배송비는 4천 원이며, 회원만 가능합니다.", "배송비 4천원, 반품기한 3주 이내",
                     "배송비는 4,000원이고", "배송비: 4,000원, 수입품만", "배송비는 4,000원,",
                     "배송비: 4,000원, 반품기한: 3주 또는 1개월", "배송비: **4,000원, 반품기한:** 3주",
                     "배송비는 4,000원입니다이고 반품 기한은 14일입니다."):
            with self.subTest(text=text):
                result = self.check(text)
                self.assertFalse(result.findings)
                self.assertEqual(result.execution, "partial")
        partial = self.check("배송비는 2천 원입니다. 반품 기한은 1주 또는 2주입니다.")
        self.assertEqual((partial.execution, partial.counts()["business_conflicts"]), ("partial", 1))

    def test_all_clause_kinds_respect_one_budget_and_ambiguous_generation_stays_unknown(self):
        self.assertEqual(len(self.check(", ".join(["배송비: 3천 원"] * 64)).findings), 64)
        for text in (", ".join(["배송비: 3천 원"] * 65), "알 수 없습니다.\n" * 65,
                     "배송비: 3천원, 반품 기한: 14일\n" * 33):
            self.assertEqual(self.check(text).execution, "budget_exceeded")
        report = self.check(stages=replace(STAGES, generated="배송비: 3천 원, 배송비: 4천 원, 반품기한: 2주"))
        self.assertEqual([f.model_business for f in report.findings], ["unobserved", "supported"])

    def test_reference_and_sent_evidence_are_independent(self):
        for retrieved, expected in [((OLD.ref,), "retrieval_or_index"), ((FEE.ref,), "context_assembly")]:
            stages = replace(STAGES, sent=(OLD, DAYS), retrieved=retrieved, generated=BAD)
            item = self.check(stages=stages).findings[0]
            self.assertEqual(item.actual_input, "supported")
            self.assertEqual(item.business, "contradicted")
            self.assertEqual(item.inspect, ("source_version", expected))
            self.assertEqual(item.input_refs, (OLD.ref,))
        self.assertEqual(self.check(stages=replace(STAGES, generated=BAD)).findings[0].inspect, ("generation",))
        self.assertEqual(self.check(stages=replace(STAGES, generated=None)).findings[0].inspect,
                         ("generation_or_postprocessing",))

    def test_missing_input_conflicting_inputs_cache_and_wrong_attempt(self):
        for stage, status in [
            (None, "unobserved"),
            (replace(STAGES, run=replace(RUN, attempt="other")), "unobserved"),
            (replace(STAGES, cache_hit=True), "unobserved"),
            (replace(STAGES, sent=None), "unobserved"),
            (replace(STAGES, sent=()), "insufficient"),
            (replace(STAGES, sent=(OLD, FEE)), "source_conflict"),
            (replace(STAGES, sent=(replace(FEE, entity="other"),)), "insufficient"),
            (replace(STAGES, sent=(replace(FEE, text="배송비는 조건에 따라 다름"),)), "incomplete_input"),
        ]:
            with self.subTest(status=status):
                result = self.check(stages=stage)
                self.assertEqual(result.findings[0].actual_input, status)
                self.assertEqual(result.findings[0].business, "contradicted")
                self.assertEqual(result.execution, "partial")
        self.assertEqual(self.check(stages=replace(STAGES, cache_hit=True)).findings[0].inspect, ("cache",))
        wrong = self.check(stages=replace(STAGES, run=replace(RUN, subject="other")))
        self.assertEqual(wrong.stage_state, "mismatched")
        self.assertIsNone(wrong.answer.stages)

    def test_confirmation_distinguishes_denial_and_unclear_question(self):
        for final, expected in [("네, 맞습니다.", "contradicted"), ("아니요.", "supported")]:
            result = self.check(final, "배송비는 1만 원인가요?")
            self.assertEqual(result.findings[0].claim.basis, "confirmation")
            self.assertEqual(result.findings[0].business, expected)
            self.assertFalse(result.unanswered)
        self.assertEqual(self.check("네.", "배송비와 반품 기한이 맞나요?").gaps, 1)
        self.assertEqual(self.check("배송 요금: 3,000원", "배송 요금은?").execution, "compared")

    def test_single_quantity_requires_an_explicit_unit_and_one_unambiguous_property(self):
        final = "  2천 원입니다. "
        result = self.check(final, "배송 요금을 알려 주세요.")
        (finding,) = result.findings
        self.assertEqual((finding.claim.basis, finding.claim.value), ("quantity", 2000))
        self.assertEqual(final[finding.claim.start:finding.claim.end], final.strip())
        self.assertEqual((finding.business, result.execution), ("contradicted", "compared"))
        self.assertEqual(self.check("2주", "반품 기한?").findings[0].business, "supported")
        for question in ("배송비와 반품 기한은?", "배송비와 배송 요금은?", "배송비가 2천원 맞나요?",
                         "sku2 배송비는?", "회원 배송비는?", "배송비와 환불액은?", "배송비는? 그중 일부는?",
                         "배송비확인 부탁합니다.", "배송비 외에?", "총액은?", "배송비, 배송비는?"):
            self.assertFalse(self.check("2000원", question).findings, question)
        for text in ("2000", "2000일", "2천", "2000원 이상", "2000원?", "약 2000원", "2000원 3000원",
                     "2000원. 아닙니다.", "2,00원", "이전에는 2천원", "2000원\n3000원", "2000 원 / 건"):
            self.assertFalse(self.check(text, "배송비는?").findings, text)

    def test_entity_prefix_requires_independent_scope_and_matches_exactly(self):
        run = replace(RUN, entity="Sku-120")
        passage = replace(FEE, entity=run.entity, text="Sku-120 배송비: 3000원")
        stage = replace(STAGES, run=run, sent=(passage,), generated="3000원")
        for q in ("Sku-120의 배송비는?", "Sku-120 배송비를 알려 주세요.", "Sku-120 문의입니다. 배송비가 궁금해요."):
            result = self.check("3천 원", q, stage, run)
            item, = result.findings
            self.assertEqual(item.actual_input, "supported")
            self.assertEqual(item.model_to_final, "same")
            self.assertEqual(result.execution, "partial")  # no business source in this scope
        for q in ("Sku-1 배송비는?", "Sku-1200 배송비는?", "sku-120 배송비는?", "Sku-120 회원 배송비는?",
                  "Sku-120\n배송비는?", "Sku-120과 Sku-121 배송비는?"):
            self.assertFalse(self.check("3000원", q, stage, run).findings)
        changed = replace(passage, text="Sku-1200 배송비: 3000원")
        report = self.check("3천 원", "배송비는?", replace(stage, sent=(changed,)), run)
        self.assertEqual(report.findings[0].actual_input, "incomplete_input")

    def test_refusal_with_a_wrong_value_and_unanswered_question(self):
        result = self.check("안내할 수 없습니다. 배송비는 2000원입니다.")
        self.assertEqual(result.refusals, 1)
        self.assertEqual(result.unanswered, ("return_days",))
        self.assertEqual(result.findings[0].business, "contradicted")
        self.assertEqual(result.execution, "partial")
        self.assertEqual(self.check("어떤 상품인가요?").clarifications, 1)
        self.assertFalse(self.check(VALID, "배송비와 심야할증은?").question_covered)
        self.assertEqual(self.check(VALID, "배송비와 심야할증은?").execution, "partial")

    def test_conditions_units_and_inexact_grammar_hold(self):
        for answer in ("배송비는 3,00원입니다.", "반품 기한은 14영업일입니다.", "배송비는 3,000원 이상입니다.",
                       "성인 배송비는 3,000원입니다.", "배송비는 3,000원이 아닙니다.",
                       "반품 기한은 2주 이내입니다.", "배송비는 -3000원.", "배송비: 3.5만원"):
            with self.subTest(answer=answer):
                result = self.check(answer)
                self.assertEqual(result.execution, "partial")
                self.assertEqual(result.findings, ())
                self.assertGreater(result.gaps, 0)
        self.assertEqual(self.check(VALID + " 배송비는 1000원입니다.").execution, "partial")

    def test_missing_and_unconnected_runs_never_gain_coverage(self):
        for state, text in (("missing", None), ("partial", BAD), ("duplicate", VALID),
                            ("returned", ""), ("returned", "  ")):
            result = self.check(text, state=state)
            self.assertEqual(result.execution, "not_reviewed")
            self.assertEqual(result.findings, ())
        self.assertEqual(self.check("x." * 65).execution, "budget_exceeded")
        self.assertEqual(self.check(run=replace(RUN, effective=None)).findings[0].business, "scope_missing")
        self.assertEqual(self.check(run=replace(RUN, revision=8)).findings[0].business, "stale")
        with self.assertRaises(LocalError):
            self.check(run=replace(RUN, project="other"))
        with self.assertRaises(LocalError):
            Reviewer(self.book, FIELDS + (Field("extra", "배송 비", "KRW"),))

    def test_unchanged_source_keys_with_different_values_require_reconciliation(self):
        inconsistent = replace(FEE, text="배송비: 2,000원")
        for final in (BAD, VALID, "배송비: 1000원. 반품기한: 14일."):
            result = self.check(final, stages=replace(STAGES, sent=(inconsistent, DAYS)))
            self.assertEqual(result.findings[0].inspect, ("source_binding",))
            self.assertEqual(result.execution, "partial")

    def test_two_wrong_values_keep_both_stages(self):
        result = self.check(stages=replace(STAGES, generated="배송비: 1000원. 반품기한: 14일."))
        fee = result.findings[0]
        self.assertEqual((fee.model_business, fee.model_to_final), ("contradicted", "changed"))
        self.assertEqual(fee.inspect, ("generation", "postprocessing"))

    def test_correct_final_does_not_hide_wrong_model_or_reduced_observation(self):
        before = self.check()
        rerun = replace(RUN, build="next", request="rerun")
        stages = replace(STAGES, run=rerun, generated=BAD)
        after = self.check(VALID, stages=stages, run=rerun)
        self.assertEqual(after.counts()["business_conflicts"], 0)
        self.assertEqual(after.counts()["model_conflicts"], 1)
        self.assertEqual(after.findings[0].inspect, ("model_output",))
        self.assertEqual(self.reviewer.compare(before, after), "model_still_differs")
        for missing in (dict(generated=None), dict(generated="unknown"), dict(retrieved=None),
                        dict(cache_hit=None)):
            less = self.check(VALID, stages=replace(stages, **missing), run=rerun)
            self.assertEqual(self.reviewer.compare(before, less), "incomplete")

    def test_local_counts_exclude_text_aliases_and_values(self):
        result = self.check(BAD + "\n개인용 예시")
        public = json.dumps(result.counts(), ensure_ascii=False)
        for hidden in ("개인용", "배송비", "sku", "shop", "terms", "buildA", "2000", "2,000"):
            self.assertNotIn(hidden, public)
            self.assertNotIn(hidden, repr(result))
        self.assertNotIn("policy", public)

    def test_recheck_requires_equal_conditions_and_complete_before_after_evidence(self):
        before = self.check()
        compare = self.reviewer.compare
        rerun = replace(RUN, build="buildB", request="next")

        def check_again(final=VALID, run=rerun, sent=(FEE, DAYS), question=QUESTION):
            return self.check(final, question, replace(STAGES, run=run, sent=sent), run)

        self.assertEqual(compare(before, check_again()), "observed_discrepancy_cleared")
        self.assertEqual(compare(before, check_again("반품기한: 2주. 배송비: 3000원.")),
                         "observed_discrepancy_cleared")
        self.assertEqual(compare(before, check_again(BAD)), "discrepancy_remains")
        self.assertEqual(compare(before, check_again("배송비: 3000원. 반품기한: 7일.")), "new_discrepancy")
        self.assertEqual(compare(before, check_again("배송비: 3000원")), "incomplete")
        self.assertEqual(compare(before, check_again("알 수 없습니다.")), "incomplete")
        self.assertEqual(compare(before, check_again(sent=(OLD, DAYS))), "input_still_differs")
        self.assertEqual(compare(before, check_again(sent=None)), "incomplete")
        self.assertEqual(compare(before, check_again(question="반품기한은?")), "not_comparable")
        for diff in ({"build": RUN.build}, {"request": RUN.request}, {"revision": 2}, {"subject": None},
                     {"conditions": "looser"}, {"entity": "other"}, {"effective": date(2026, 4, 1)}):
            self.assertEqual(compare(before, check_again(run=replace(rerun, **diff))), "not_comparable")
        self.assertEqual(compare(self.check(VALID), check_again()), "no_previous_discrepancy")
        after = check_again()
        self.book.sync(Manifest(2, 1, 1, 1, 0, 0, 0), [Page(1, removed=("terms",))])
        self.assertEqual(compare(before, after), "not_comparable")
