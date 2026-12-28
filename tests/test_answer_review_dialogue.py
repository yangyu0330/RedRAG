"""A presentation change must not repair an incomplete or ambiguous answer."""

import json
import re
import unittest
from dataclasses import replace

from test_answer_review import DOC, FEE, FIELDS, QUESTION, RUN, STAGES

from redrag.core.answer_review import TEXT_ISSUES, counts
from redrag.core.field_result import valid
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
)
from redrag.sdk.answer_review.fields import Grammar
from redrag.sdk.answer_review.projection import project
from redrag.sdk.ledger import LocalError
from redrag.service.answer_review_views import _fields
from redrag.service.unit_review_views import text_history, unit_note

ASK = "배송비가 얼마인가요?"


class DialogueTests(unittest.TestCase):
    def setUp(self):
        self.book = ReferenceBook(project="shop", collection="rules", groups=("general",))
        self.addCleanup(self.book.close)
        self.book.sync(Manifest(1, None, 1, 1, 1, 1, 2), [Page(1, (DOC,))])
        self.reviewer = Reviewer(self.book, FIELDS)

    def inspect(self, text, question=ASK, *, state="returned", stage=STAGES):
        review = self.reviewer.review(Answer(RUN, question, text, replace(stage, generated=text), state))
        self.assertTrue(valid(project(review), len(FIELDS)))
        return review

    def test_scope_matches_original_id_boundaries_without_caching_each_code(self):
        for entity in ("ABC.52", "A.5-b_a", "K7", "x" * 63 + "2"):
            for token in (entity, "'" + entity + "'", "“" + entity + "”", entity.lower(), entity + "9"):
                for suffix in (
                    " ",
                    "의 ",
                    " 문의입니다. ",
                    " 문의입니다.",
                    "  \t",
                    "\n",
                    "의",
                    "의\n",
                    " 는 ",
                ):
                    text = " \t" + token + suffix + "배송비"
                    for q, a in ((True, False), (False, True), (False, False)):
                        literal = (
                            token
                            if (q or a) and token in ("'" + entity + "'", "“" + entity + "”")
                            else entity
                        )
                        tail = r"(?:의|[ \t]+문의입니다\.)?" if q else "의?" if a else ""
                        old = re.match(r"[ \t]*" + re.escape(literal) + tail + r"[ \t]+", text)
                        self.assertEqual(
                            Grammar.scoped(text, entity, question=q, answer=a),
                            text[old.end() :] if old else text,
                        )

    def test_named_heading_has_to_match_a_single_requested_field(self):
        for opening in (
            "아래는 관련 정보입니다.\n\n",
            "다음은 해당 상품의 배송 요금입니다.  \r\n",
            "아래는 배송비에 대한 안내입니다.\n",
            "안녕하세요, ",
            "물론입니다. 해당 상품의 ",
        ):
            body = "**배송비**: 1,250원입니다."
            text = f"  {opening}{body}\n문의해 주셔서 감사합니다.  "
            if "\n" not in opening:
                text = f"  {opening}{body} 감사합니다! "
            report = self.inspect(text)
            self.assertEqual(report.execution, "compared", text)
            (finding,) = report.findings
            self.assertEqual(finding.business, "contradicted")
            self.assertEqual(finding.model_to_final, "same")
            self.assertIn(body, text[finding.claim.start : finding.claim.end])
            self.assertNotIn("감사합니다", text[finding.claim.start : finding.claim.end])
            self.assertNotIn("1,250", json.dumps(project(report), ensure_ascii=False))
            self.assertIsNone(FIELDS[0].unit_instruction_for(text, entity=RUN.entity))
            self.assertEqual(self.inspect(text, state="partial").execution, "not_reviewed")

    def test_original_spans_on_quoted_items_and_bound_heading(self):
        sku = "Box.14"
        grammar = Grammar(FIELDS)
        body = "**Box.14 배송비: 3,000원**"
        text = f"\n  아래는 관련 정보입니다.  \r\n\r\n - {body}  \r\n감사합니다!"
        parsed = grammar.parse(text, ASK, entity=sku)
        (claim,) = parsed.claims
        self.assertEqual((claim.field, claim.value, parsed.gaps), ("fee", 3000, 0))
        self.assertEqual(text[claim.start : claim.end], body)
        parsed = grammar.parse("- **제품 코드**: Box.14\n- 배송비는 3천 원입니다.", ASK, entity=sku)
        self.assertEqual((parsed.gaps, parsed.claims[0].value), (0, 3000))
        for key in ("BOX.14", "Box.140", "박스14", "Box-14", "Box.14회원", "Box.14의", "Box.15", "Box.14."):
            item = f"- **제품 코드**: {key}\n- 배송비는 3,000원입니다."
            self.assertGreater(grammar.parse(item, ASK, entity=sku).gaps, 0, key)
        for quoted in ("'Box.14'", "“Box.14”", '"Box.14"'):
            text = f"안녕하세요, {quoted}의 배송비가 2000원입니다."
            self.assertEqual(grammar.parse(text, ASK, entity=sku).claims[0].value, 2000)
            self.assertFalse(grammar.parse(text, ASK, entity="Box.15").claims)

    def test_multiple_columns_are_matched_once_in_answer_order(self):
        a, b = "**반품 기한**: 14일", "배송 요금은 **2,700원**입니다."
        text = f"안녕하세요!\n  - {a}\n  - {b}\n감사합니다."
        report = self.inspect(text, QUESTION)
        self.assertEqual(report.execution, "compared")
        self.assertEqual([r.business for r in report.findings], ["supported", "contradicted"])
        self.assertEqual([text[r.claim.start : r.claim.end] for r in report.findings], [a, b])
        for other in (
            text.replace(a, b),
            text.replace(a, ""),
            text.replace("14일", "14영업일"),
            text.replace("감사합니다.", "감사합니다. 회원에 한합니다."),
            text.replace("안녕하세요!", "다음은 배송비에 대한 안내입니다."),
            text.replace("안녕하세요!", "일부 지역만 해당됩니다."),
            text.replace(b, b + " 단, 세금 별도입니다."),
        ):
            self.assertEqual(self.inspect(other, QUESTION).execution, "partial", other)
        self.assertEqual(self.inspect(text).execution, "partial")

    def test_extra_facts_conditions_and_unbalanced_markup_stay_unresolved(self):
        for reply in (
            "안녕하세요, 3000원입니다.",
            "아래는 관련 정보입니다.\n3000원입니다.",
            "아래는 반품 기한입니다.\n배송비: 3000원",
            "해당 상품의 회원 배송비는 3000원입니다.",
            "해당 상품의 배송비는 3000원일 수 있습니다.",
            "배송비는 3000원입니다.\n자세한 내용이 필요하시면 회원만 문의해 주세요.",
            "배송비는 3000원입니다.\n조건에 따라 다릅니다.",
            "배송비는 3000원입니다.\n감사합니다.\n추가 비용이 있습니다.",
            "안녕하세요!\n배송비: 3**00**0원",
            "안녕하세요!\n배송비: 3,000원**",
            "안녕하세요!\n배송비는 3000원 이상입니다.",
            "아래는 관련 정보입니다.\n다른 상품의 배송비는 3000원입니다.",
            "안녕하세요, 배송비는 3000원이 아닙니다.",
            "아래는 관련 정보입니다.\n배송비는 3000원입니다.\n모르겠습니다.",
            "아래는 관련 정보입니다.\n배송비는 3000원입니다.\n배송비는 2000원입니다.",
        ):
            self.assertEqual(self.inspect(reply).execution, "partial", reply)
        result = self.inspect("아래는 반품 기한입니다.\n배송비는 2000원입니다.\n미확인입니다.")
        self.assertEqual(result.execution, "partial")
        self.assertEqual(result.findings[0].business, "contradicted")
        rendered = _fields({"fields": project(result)}, {}, lambda *_: "")
        self.assertIn("다음 검사 전 확인할 사항", rendered)
        self.assertIn("불일치는 아래에 남습니다", rendered)
        self.assertNotIn("2000", rendered)
        partial = self.inspect("배송비: 2000원", state="partial")
        self.assertIn("수신", _fields({"fields": project(partial)}, {}, lambda *_: ""))
        compared = self.inspect("배송비: 3000원")
        self.assertNotIn("다음 검사 전", _fields({"fields": project(compared)}, {}, lambda *_: ""))

    def test_omissions_still_need_a_unit_and_courtesies_never_rewrite_input_evidence(self):
        text = "아래는 관련 정보입니다.\n- **배송비**: 2000\n문의해 주셔서 감사합니다."
        self.assertEqual(self.inspect(text).unit_review.reason, "input_unclear")
        report = self.inspect(text, stage=replace(STAGES, sent=(FEE,)))
        self.assertFalse(report.findings)
        self.assertEqual(report.unit_review.reason, "numbers_only")
        self.assertEqual(report.execution, "partial")
        explicit = text.replace("2000", "2,000원")
        stage = replace(STAGES, sent=(replace(FEE, text=explicit),))
        partial = self.inspect(explicit, stage=stage)
        self.assertEqual(partial.execution, "partial")
        self.assertEqual(partial.findings[0].business, "contradicted")
        self.assertEqual(partial.findings[0].actual_input, "incomplete_input")
        self.assertIsNone(FIELDS[0].unit_instruction_for(explicit, entity=RUN.entity))

    def test_short_acknowledgement_requires_a_whole_labeled_non_confirmation_reply(self):
        for lead in ("네, ", "예, "):
            text = lead + "배송비는 2,000원입니다."
            report = self.inspect(text, "배송비 확인 부탁해요.")
            self.assertEqual(report.execution, "compared")
            (finding,) = report.findings
            self.assertEqual(finding.business, "contradicted")
            self.assertEqual(text[finding.claim.start : finding.claim.end], text[len(lead) :])
            for reply, question in (
                (lead + "3000원", ASK),
                (lead + "맞습니다.", ASK),
                (text, "배송비는 3000원인가요?"),
                (text, "배송비와 반품 기한은?"),
                (text + " 회원만 해당합니다.", ASK),
                (lead + "다른 상품의 배송비는 3000원", ASK),
            ):
                self.assertEqual(self.inspect(reply, question).execution, "partial", reply)

    def test_contact_offers_never_mask_substantive_terms_or_other_subjects(self):
        grammar = Grammar(FIELDS)
        body = "배송비는 8,200원입니다."
        ending = "추가 문의사항이 있으시면 언제든지 알려주세요!"
        named = "안녕하세요, Code51 관련 문의 감사합니다."
        for response in [
            f"{body} {ending}",
            f"{named}\n{body}\n{ending}\n감사합니다.",
            f"{body}\n{ending} 😊",
        ]:
            parsed = grammar.parse(response, ASK, entity="Code51")
            self.assertEqual(parsed.gaps, 0)
            (claim,) = parsed.claims
            self.assertEqual((claim.value, response[claim.start : claim.end]), (8200, body))
            self.assertGreater(grammar.parse(response).gaps, 0)
        for reply in (
            f"{body} 회원에 한합니다. {ending}",
            f"{body} {ending} 정책이 바뀌었습니다.",
            f"{body}\n정산이 완료되면 안내해 드립니다.\n{ending}",
            f"{named.replace('51', '52')}\n{body}\n{ending}",
            f"{named}\n{body}\n다른 지역은 900원입니다.\n{ending}",
        ):
            self.assertGreater(grammar.parse(reply, ASK, entity="Code51").gaps, 0)

    def test_history_distinguishes_answers_from_runs_and_ignores_incomplete_records(self):
        info = {"fields_planned": 3, "extra_text": 2, "different_code": 1}
        row = {
            "answer_review": info,
            "status": "completed",
            "test_name": "<store>",
            "run_id": "a/b",
            "app": "v2",
            "created_at": 1,
        }
        ignored = [
            dict(row, status="running"),
            dict(row, answer_review=None),
            dict(row, answer_review=dict(info, fields_planned=0)),
            dict(row, answer_review={"fields_planned": 1, "missing_units": 1}),
        ]
        self.assertFalse(text_history("/p", ignored, str))
        page = text_history("/p", [*ignored, row], str)
        self.assertEqual(page.count("#answer-review"), 1)
        self.assertIn("/p/runs/a%2Fb#answer-review", page)
        self.assertIn("&lt;store&gt;", page)
        self.assertIn("검사 1건", page)
        self.assertIn("추가 설명 확인 2건 · 식별 코드 불일치 1건", page)
        self.assertNotIn("<store>", page)

    def test_text_diagnostics_are_closed_codes_and_never_remedy_abstentions(self):
        run = replace(RUN, entity="AB572")
        q = "AB572의 배송비는?"
        for text, code, shown in (
            ("AB572의 배송비는 800원입니다. 이용 조건이 달라질 수 있습니다.", "extra_text", "뒤의 설명"),
            ("AB571의 배송비는 800원입니다.", "different_code", "식별 코드"),
            ("네, AB572의 배송비는 최대 800원입니다.", "unapproved_limit", "최대·최소"),
        ):
            stage = replace(STAGES, run=run, generated=text)
            reply = Answer(run, q, text, stage)
            result = self.reviewer.review(reply)
            self.assertEqual(result.execution, "partial")
            self.assertIsNone(result.unit_review)
            self.assertFalse(result.findings)
            self.assertEqual(result.text_issue, code)
            payload = project(result)
            self.assertEqual(payload["text_issue"], code)
            plan = {"fields": 1, "disclosure": 0, "prose": "off"}
            observed = {"status": "reviewed", "received": True, "fields": payload}
            case = {"identity_id": "reader", "observations": {"answer_review": observed}}
            summary = counts({"frozen": {"answer_review": {"reader": plan}}, "cases": [case]})
            self.assertEqual(
                [summary[code], summary["held"], summary["compared"], summary["business"]], [1, 1, 0, 0]
            )
            self.assertEqual(sum(summary[k] for k in TEXT_ISSUES), 1)
            self.assertIn("1건", unit_note(summary))
            markup = _fields({"fields": payload}, {}, lambda *_: "")
            self.assertIn(shown, markup)
            for item in ("AB572", "AB571", "800원"):
                self.assertNotIn(item, markup + json.dumps(payload, ensure_ascii=False))
            for patch in (
                {"text_issue": text},
                {"execution": "compared"},
                {"question_covered": False},
                {"refusals": 1},
                {"clarifications": 1},
                {"unanswered": []},
                {"gaps": 0},
            ):
                self.assertFalse(valid({**payload, **patch}, len(FIELDS)))
            self.assertNotIn("text_issue", project(self.reviewer.review(replace(reply, state="partial"))))
            self.assertNotIn(
                "text_issue", project(self.reviewer.review(replace(reply, question="회원 " + q)))
            )
        for ordinary in (
            "배송비: 3000원",
            "배송비: 2000",
            "모르겠습니다.",
            "배송비: 3000원. 추가 문장입니다.",
        ):
            payload = project(self.inspect(ordinary))
            self.assertNotIn("text_issue", payload)
            self.assertFalse(valid({**payload, "text_issue": "extra_text"}, len(FIELDS)))

    def test_named_limits_are_explicit_per_column_and_always_exact(self):
        limits = (
            Field("fee", "포인트 한도", "items", bound="maximum"),
            Field("return_days", "신청 수량", "items", bound="minimum"),
        )
        grammar = Grammar(limits)
        for label, word, number in (("포인트 한도", "최대", 3000), ("신청 수량", "최소", 14)):
            for reply in (f"{label}: {word} {number}개", f"**{label}**: {word} **{number}개**입니다."):
                claim = grammar.parse(reply, label + "?", entity="shop11").claims[0]
                self.assertEqual(claim.relation(number), "supported")
                self.assertEqual(claim.relation(number - 1), "contradicted")
                self.assertEqual(claim.relation(number + 1), "contradicted")
        for reply in (
            "포인트 한도: 최소 3000개",
            "신청 수량은 최대 14개입니다.",
            "신청 수량: 최소 14일",
            "포인트 한도: 3000개 이하",
            "포인트 한도: 최대 약 3000개",
            "최대 3000개",
            "포인트 한도: 최대 20~30개",
            "포인트 한도: 최대 30개 이상",
            "포인트 한도: 최대 30개 (회원)",
            "포인트 한도: 최대 30개부터",
        ):
            self.assertFalse(grammar.parse(reply, "포인트 한도?", entity="shop11").claims, reply)
        self.assertFalse(Grammar(FIELDS).parse("배송비는 최대 3000원입니다.", ASK, entity="sku").claims)
        for value in (True, None, "max", "MAXIMUM", "최대", ["maximum"]):
            with self.assertRaises(LocalError):
                Grammar((Field("fee", "포인트 한도", "items", bound=value),))

    def test_disclosure_and_reference_use_same_approved_direction(self):
        fields = (Field("qty", "구매 한도", "items", bound="maximum"),)
        part = Part("v2", "part", "Box7", "qty", 4, RUN.effective, None)
        doc = Document("guide", "general", (part,))
        with ReferenceBook(project="shop", collection="rules", groups=("general",)) as book:
            book.sync(Manifest(1, None, 1, 1, 1, 1, 1), [Page(1, (doc,))])
            reviewer = Reviewer(book, fields)
            disclosure = DisclosureReview(
                book,
                fields,
                subject=RUN.subject,
                conditions=RUN.conditions,
                rules=(DisclosureRule("general", "qty", "restricted"),),
            )
            run = replace(RUN, entity="Box7")
            sent = Excerpt(("guide", "v2", "part"), "Box7", "Box7 구매 한도: 4개")
            for n in (3, 4, 5):
                reply = f"안녕하세요, Box7의 구매 한도는 최대 {n}개입니다."
                stage = replace(STAGES, run=run, sent=(sent,), retrieved=(sent.ref,), generated=reply)
                answer = Answer(run, "Box7 구매 한도는?", reply, stage)
                result, sharing = disclosure.review_with(reviewer, answer)
                self.assertEqual(sharing.items, disclosure.review(answer).items)
                self.assertEqual(result.execution, "compared")
                self.assertEqual(result.findings[0].business, "supported" if n == 4 else "contradicted")
                self.assertEqual(result.findings[0].actual_input, result.findings[0].business)
