from copy import deepcopy
from dataclasses import replace
from datetime import date
import json
import unittest

from experiments.answer_review.projection import MAX_BYTES, VALIDATOR, decode, project, valid
from redrag.sdk.answer_review import Answer, Manifest, Page, ReferenceBook, Reviewer
from test_answer_review import BAD, DOC, FEE, FIELDS, OLD, QUESTION, RUN, STAGES, VALID


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.book = ReferenceBook(project="shop", collection="rules", groups=("general",))
        self.addCleanup(self.book.close)
        self.book.sync(Manifest(1, None, 1, 1, 1, 1, 2), [Page(1, (DOC,))])
        self.reviewer = Reviewer(self.book, FIELDS)

    def body(self, text=BAD, question=QUESTION, stage=STAGES, state="returned", run=RUN):
        return project(self.reviewer.review(Answer(run, question, text, stage, state)))

    def test_schema_and_local_only_evidence(self):
        VALIDATOR.check_schema(VALIDATOR.schema)
        payload = self.body(BAD + "\n개인용 예시")
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.assertEqual(decode(raw, 2), payload)
        for hidden in ("개인용", "배송비", "sku", "shop", "terms", "buildA", "2000", "2,000", "reader"):
            self.assertNotIn(hidden.encode(), raw)
        self.assertEqual(payload["claims"][0]["inspect"], ["postprocessing"])
        self.assertEqual(payload["execution"], "partial")

    def test_all_actual_stage_conditions_keep_closed_shape(self):
        for stage in (
                STAGES, None, replace(STAGES, generated=None), replace(STAGES, cache_hit=True),
                replace(STAGES, sent=()), replace(STAGES, sent=None),
                replace(STAGES, sent=(OLD, FEE)), replace(STAGES, sent=(OLD,), generated=BAD),
                replace(STAGES, run=replace(RUN, request="other")),
                replace(STAGES, generated=BAD), replace(STAGES, generated="배송비: 1000원"),
                replace(STAGES, sent=(replace(FEE, text="배송비: 1000원"),))):
            for text in (VALID, BAD, "알 수 없습니다.", "단위가 어떻게 되나요?", "", "x." * 65):
                self.assertTrue(valid(self.body(text, stage=stage), 2))
        for result in (self.body(None, state="missing"), self.body(state="partial"),
                       self.body(state="duplicate"), self.body("아니요.", "배송비는 1만원인가요?"),
                       self.body(run=replace(RUN, effective=date(2020, 1, 1)))):
            self.assertTrue(valid(result, 2))

    def test_invalid_metadata_cannot_imply_an_observation(self):
        payload = self.body()
        for changes in (dict(answer="not allowed"), dict(stage="cached"), dict(unanswered=[1]),
                        dict(stage="mismatched"), dict(final="missing"), dict(requested=[1, 1]),
                        dict(clarifications=1), dict(gaps=True), dict(question_covered=False)):
            self.assertFalse(valid(dict(payload, **changes), 2))
        self.assertFalse(valid(payload, 1))
        self.assertFalse(valid(payload, True))
        self.assertFalse(valid(dict(self.body(None, state="missing"), execution="compared"), 2))
        self.assertFalse(valid(dict(self.body(VALID, stage=None), execution="compared"), 2))
        for changes in (dict(text="raw"), dict(input_count=0), dict(reference_count=0), dict(slot=3),
                        dict(number=2), dict(inspect=["generation"]), dict(number=True), dict(slot=1.0),
                        dict(input="unobserved"), dict(model_to_final="same"),
                        dict(business="source_conflict"), dict(basis="confirmation")):
            bad = deepcopy(payload)
            bad["claims"][0].update(changes)
            self.assertFalse(valid(bad, 2), changes)

    def test_bounded_decoder_hides_invalid_content_and_duplicate_keys(self):
        data = json.dumps(self.body()).encode()
        for raw in (data + b" " * MAX_BYTES, b'{"gaps":0,' + data[1:],
                    data.replace(b'"gaps": 0', b'"gaps": 0.0'), b"\xff", b"raw body"):
            with self.assertRaisesRegex(ValueError, "^invalid_field_summary$") as error:
                decode(raw, 2)
            self.assertIsNone(error.exception.__context__)

    def test_short_quantity_is_single_and_bound_to_the_question(self):
        payload=self.body("2천원", "배송비는?")
        self.assertTrue(valid(payload,2))
        self.assertEqual(payload["claims"][0]["basis"],"quantity")
        self.assertFalse(valid(dict(payload,question_covered=False,execution="partial"),2))
        self.assertFalse(valid(dict(payload,requested=[2],unanswered=[2],execution="partial"),2))
        multi=self.body()
        multi["claims"][0]["basis"]="quantity"
        self.assertFalse(valid(multi,2))
