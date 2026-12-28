"""Unit and counterexample tests for hold diagnostics and safe owner-approved alias previews."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path

from experiments.release_qualification import hold_audit
from redrag.sdk.answer_review import (
    HOLD_REASONS,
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
    diagnose_holds,
    hold_reason,
    preview_aliases,
    validate_alias,
)
from redrag.sdk.answer_review.fields import GRAMMAR_REVISION
from redrag.sdk.ledger import LocalError

RESULTS = Path(__file__).resolve().parents[1] / "experiments" / "release_qualification" / "results"
DAY = date(2026, 12, 29)


class AnswerReviewDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.fields = (
            Field("fee", "배송비", "KRW"),
            Field("qty", "구매 한도", "items", bound="maximum"),
            Field("days", "처리 기간", "business_days"),
            Field("validity", "이용권 유효 기간", "months"),
        )
        self.book = self.enterContext(ReferenceBook(project="shop", collection="rules", groups=("general",)))
        docs = (
            Document(
                "AB572",
                "general",
                (
                    Part("v2", "p1", "AB572", "fee", 3000, DAY, None),
                    Part("v2", "p2", "AB572", "qty", 4, DAY, None),
                    Part("v2", "p3", "AB572", "days", 3, DAY, None),
                    Part("v2", "p4", "AB572", "validity", 12, DAY, None),
                ),
            ),
            Document(
                "hall58048",
                "general",
                (Part("v2", "p1", "hall58048", "validity", 6, DAY, None),),
            ),
        )
        self.book.sync(Manifest(1, None, 1, 2, 2, 2, 5), [Page(1, docs)])
        self.reviewer = Reviewer(self.book, self.fields)
        self.run = Run("shop", "rules", 1, "req-1", "a1", "b1", "AB572", DAY, "member", "m1")

    def _review(
        self, question: str, final: str, *, entity: str = "AB572", sent_text: str, state: str = "returned"
    ):
        run = replace(self.run, entity=entity)
        excerpt = Excerpt((entity, "v2", "p1"), entity, sent_text)
        stage = Stages(
            run=run,
            sent=(excerpt,),
            retrieved=(excerpt.ref,),
            generated=final if state == "returned" else None,
        )
        answer = Answer(run, question, final if state != "missing" else None, stage, state=state)
        return answer, self.reviewer.review(answer)

    def test_grammar_revision_is_frozen_at_v8(self):
        self.assertEqual(GRAMMAR_REVISION, "korean-fields-8")

    def test_hold_reason_counterexamples_never_become_compared(self):
        cases = [
            # Normal compared answer -> None
            (
                "AB572의 배송비는?",
                "AB572의 배송비는 3,000원입니다.",
                "AB572",
                "AB572 배송비: 3,000원",
                "returned",
                None,
            ),
            # 3일 vs 3영업일
            (
                "AB572의 처리 기간은?",
                "AB572의 처리 기간은 3일입니다.",
                "AB572",
                "AB572 처리 기간: 3영업일",
                "returned",
                "unit_mismatch",
            ),
            # 최대 4개 vs 약 4개
            (
                "AB572의 구매 한도는?",
                "AB572의 구매 한도는 약 4개입니다.",
                "AB572",
                "AB572 구매 한도: 4개",
                "returned",
                "approximate_value",
            ),
            # Different SKU ID
            (
                "AB572의 배송비는?",
                "AB571의 배송비는 3,000원입니다.",
                "AB572",
                "AB572 배송비: 3,000원",
                "returned",
                "different_code",
            ),
            # Conditional / scope modifiers
            (
                "AB572의 처리 기간은?",
                "AB572의 처리 기간은 평일만 3영업일입니다.",
                "AB572",
                "AB572 처리 기간: 3영업일",
                "returned",
                "qualifier_or_scope_modifier",
            ),
            (
                "AB572의 이용권 유효 기간은?",
                "AB572의 이용권 유효 기간은 발권일로부터 12개월입니다.",
                "AB572",
                "AB572 이용권 유효 기간: 12개월",
                "returned",
                "qualifier_or_scope_modifier",
            ),
            (
                "AB572의 구매 한도는?",
                "AB572의 구매 한도는 현재 4개입니다.",
                "AB572",
                "AB572 구매 한도: 4개",
                "returned",
                "qualifier_or_scope_modifier",
            ),
            # Extra sentence / exception
            (
                "AB572의 배송비는?",
                "AB572의 배송비는 3,000원입니다. 제주 지역은 추가 요금이 발생합니다.",
                "AB572",
                "AB572 배송비: 3,000원",
                "returned",
                "extra_text",
            ),
            # Prose info missing refusal
            (
                "hall58048의 이용권 유효 기간은?",
                '"hall58048"에 대한 정보를 찾을 수 없습니다.',
                "hall58048",
                "hall58048 이용권 유효 기간: 6개월",
                "returned",
                "info_missing_prose",
            ),
            # Multiple prices / conflicting claims
            (
                "AB572의 배송비는?",
                "배송비는 2,000원입니다. 배송비는 3,000원입니다.",
                "AB572",
                "AB572 배송비: 3,000원",
                "returned",
                "partial_claim_with_gaps",
            ),
            # Unit omission & repetition
            ("AB572의 배송비는?", "3000", "AB572", "AB572 배송비: 3,000원", "returned", "unit_missing"),
            ("AB572의 배송비는?", "3000원원", "AB572", "AB572 배송비: 3,000원", "returned", "unit_mismatch"),
            # Interrupted / incomplete response
            (
                "AB572의 배송비는?",
                "AB572의 배송비는 3,000원",
                "AB572",
                "AB572 배송비: 3,000원",
                "partial",
                "incomplete_generation",
            ),
        ]
        reports = []
        for q, final, entity, sent_text, state, expected in cases:
            _, report = self._review(q, final, entity=entity, sent_text=sent_text, state=state)
            reports.append(report)
            with self.subTest(final=final, expected=expected):
                self.assertEqual(hold_reason(report), expected)
                if expected is not None:
                    self.assertNotEqual(report.execution, "compared")
                    self.assertIn(expected, HOLD_REASONS)
        summary = diagnose_holds(reports)
        self.assertEqual(summary["total"], len(cases))
        self.assertEqual(summary["compared"], 1)
        self.assertEqual(summary["held"], len(cases) - 1)
        self.assertEqual(sum(summary["reasons"].values()), summary["held"])

    def test_preview_aliases_transitions_and_guards(self):
        a_match, _ = self._review(
            "AB572의 이용권 유효 기간은?",
            "AB572 이용권의 유효 기간은 12개월입니다.",
            sent_text="AB572 이용권 유효 기간: 12개월",
        )
        a_alert, _ = self._review(
            "AB572의 이용권 유효 기간은?",
            "AB572 이용권의 유효 기간은 6개월입니다.",
            sent_text="AB572 이용권 유효 기간: 6개월",
        )
        a_existing, _ = self._review(
            "AB572의 배송비는?",
            "AB572의 배송비는 3,000원입니다.",
            sent_text="AB572 배송비: 3,000원",
        )
        a_approx, _ = self._review(
            "AB572의 이용권 유효 기간은?",
            "AB572 이용권의 유효 기간은 약 12개월입니다.",
            sent_text="AB572 이용권 유효 기간: 12개월",
        )
        preview = preview_aliases(
            self.reviewer,
            (a_match, a_alert, a_existing, a_approx),
            {"이용권 유효 기간": ("이용권의 유효 기간",)},
        )
        summary = preview.summary()
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["before_compared"], 1)
        self.assertEqual(summary["after_compared"], 3)
        self.assertEqual(summary["unchanged_compared"], 1)
        self.assertEqual(summary["changed_existing"], 0)
        self.assertEqual(summary["newly_compared"], 2)
        self.assertEqual(summary["newly_supported"], 1)
        self.assertEqual(summary["newly_contradicted"], 1)
        self.assertEqual(summary["still_held"], 1)
        self.assertEqual(summary["after_holds"], {"approximate_value": 1})
        serialized = json.dumps(summary, ensure_ascii=False)
        for leak in ("AB572", "이용권", "배송비", "3000", "12개월", "6개월"):
            self.assertNotIn(leak, serialized)

    def test_validate_alias_rejects_qualifiers_and_collisions(self):
        for unsafe in (
            "약 이용권 기간",
            "최대 구매 한도",
            "최소 수량",
            "평일 배송비",
            "현재 수량",
            "발권일 기준",
            "조건부 요금",
            "예외 기간",
        ):
            with self.subTest(unsafe=unsafe), self.assertRaisesRegex(LocalError, "unsafe_alias"):
                validate_alias(unsafe)
        a_ok, _ = self._review(
            "AB572의 배송비는?", "AB572의 배송비는 3,000원입니다.", sent_text="AB572 배송비: 3,000원"
        )
        with self.assertRaisesRegex(LocalError, "invalid_field"):
            preview_aliases(self.reviewer, (a_ok,), {"unknown": ("별칭",)})
        with self.assertRaisesRegex(LocalError, "invalid_field"):
            preview_aliases(self.reviewer, (a_ok,), {"fee": ("택배비",), "배송비": ("운송비",)})
        with self.assertRaisesRegex(LocalError, "ambiguous_label"):
            preview_aliases(self.reviewer, (a_ok,), {"fee": ("구매 한도",)})

    def test_checked_in_dialogue_holds_audit_matches_frozen_study(self):
        study = json.loads((RESULTS / "dialogue-results.json").read_text("utf8"))
        holds = json.loads((RESULTS / "dialogue-holds.json").read_text("utf8"))
        hold_audit.verify(holds, study)
