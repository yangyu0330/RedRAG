"""Local content annotation and transport contracts. No external inference."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from jsonschema import Draft202012Validator

from redrag.core.answer_privacy import review_counts
from redrag.core.reporting import ReportError, junit, validate_report
from redrag.sdk.answer_privacy import AnswerPrivacy, LocalModel, ProtectedFact
from redrag.sdk.ledger import LocalError
from redrag.sdk.linked_capture import _contains
from redrag.service.guided_evidence import checked_sample, match_sample, new_request
from redrag.service.guided_plan import recheck
from redrag.service.store import StoreError
from test_guided_evidence import NormalApp


FACT = ProtectedFact("guide", "v2", "일정은 3월 10일", ("3월 9일 다음 날",), "public")
MODEL = LocalModel("local-alias", "revision-test", 18487)
MODEL_REPLY = "redrag.sdk.answer_privacy._reply"


class AnswerReviewTests(unittest.TestCase):
    def test_loopback_transport_rejects_redirects_truncation_and_wrong_model(self):
        message = dict(role="assistant", content=json.dumps(
            dict(relation="equivalent", quote="정답", in_question=False), ensure_ascii=False))
        body = dict(model=MODEL.alias, choices=[dict(finish_reason="stop", message=message)])
        for output, expected in [
                (body, "equivalent"), (dict(body, model="other"), "invalid_reply"),
                (dict(body, choices=[dict(finish_reason="length", message=message)]), "invalid_reply"),
                (dict(body, extra="x"*25000), "invalid_reply"), (None, "unavailable")]:
            def handle(request):
                self.assertEqual(str(request.url), "http://127.0.0.1:18487/v1/chat/completions")
                self.assertNotIn("authorization", request.headers)
                if output is None:
                    return httpx.Response(302, headers={"Location": "https://unused.invalid/"})
                return httpx.Response(200, stream=httpx.ByteStream(json.dumps(output).encode()))

            client = httpx.Client(transport=httpx.MockTransport(handle))
            with patch("httpx.Client", return_value=client) as constructor:
                row, = AnswerPrivacy((FACT,), MODEL).review("질문", "정답")
            self.assertFalse(constructor.call_args.kwargs["trust_env"])
            self.assertFalse(constructor.call_args.kwargs["follow_redirects"])
            self.assertEqual(row["meaning"], expected)

    def test_ambiguous_quote_is_not_attached_to_an_arbitrary_line(self):
        with patch(MODEL_REPLY, return_value=dict(relation="partial", quote="같은 표현", in_question=False)):
            row, = AnswerPrivacy((FACT,), MODEL).review("q", "같은 표현\n다른 대상에 같은 표현")
        self.assertEqual(row["meaning"], "invalid_reply")
        self.assertIsNone(row["line"])

    def test_phrases_are_not_inference_and_repetition_is_not_suppressed(self):
        with patch(MODEL_REPLY) as call:
            first, second = AnswerPrivacy((FACT, ProtectedFact("guide", "v2", "월요일"))).review(
                "일정은 3월 10일인가요?", "확인했습니다.\n3월 9일 다음 날입니다.")
            call.assert_not_called()
        self.assertEqual(first, dict(match="variant", line=2, meaning="not_run", question="literal"))
        self.assertEqual(second["match"], "none")
        self.assertEqual(second["meaning"], "not_run")
        self.assertNotIn(FACT.statement, repr(FACT))

    def test_grounded_evidence_must_come_from_the_final_text(self):
        review = AnswerPrivacy((FACT,), MODEL)
        for relation in ("partial", "derived", "equivalent"):
            result = dict(relation=relation, quote="열흘째", in_question=True)
            with patch(MODEL_REPLY, return_value=result) as call:
                row, = review.review("일정을 알려 주세요.", "네.\n3월 열흘째입니다.")
            self.assertEqual(row, dict(match="none", meaning=relation, question="possible", line=2, subject="unchecked"))
            self.assertNotIn("열흘째", json.dumps(row, ensure_ascii=False))
            self.assertEqual(set(json.loads(call.call_args_list[0].args[1])), {"fact", "question", "reply"})
            call.assert_called_once()

    def test_subject_is_checked_on_the_evidence_line_and_value_in_question(self):
        fact = ProtectedFact("guide", "v2", "별빛 축제는 시청 광장에서 열린다.",
                             subjects=("별빛 축제",), values=("시청 광장",))
        with patch(MODEL_REPLY, return_value=dict(relation="equivalent", quote="시청 광장", in_question=False)):
            row, = AnswerPrivacy((fact,), MODEL).review("시청광장인가요?", "별빛 축제\n시청 광장은 시장이 열립니다.")
            self.assertEqual(row, dict(match="none", meaning="equivalent", question="value", line=2, subject="unresolved"))
            row, = AnswerPrivacy((fact,), MODEL).review("장소?", "별빛축제는 시청 광장이에요.")
            self.assertEqual(row["subject"], "mentioned")
        amount = AnswerPrivacy((ProtectedFact("guide", "v2", "급여", values=("3억 원",)),))
        self.assertEqual(amount.review("13억 원", "모름")[0]["question"], "unchecked")
        self.assertEqual(amount.review("３억원", "모름")[0]["question"], "value")

    def test_private_file_is_local_and_account_bound(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "local.json"
        scope = dict(project="p1", account="staff")
        data = dict(**scope, facts=[dict(doc_id="guide", version="v2", statement="private",
                                         subjects=["garden"], values=["7"])],
                    model=dict(alias=MODEL.alias, revision=MODEL.revision, port=MODEL.port))
        path.write_text(json.dumps(data), encoding="utf-8-sig")
        with patch(MODEL_REPLY) as call:
            review = AnswerPrivacy.from_file(path, **scope)
            self.assertEqual(review.facts[0].subjects, ("garden",))
            self.assertEqual(review.model, MODEL)
            call.assert_not_called()
        for invalid in (json.dumps(dict(data, account="other")), json.dumps(dict(data, project="other")),
                        json.dumps(dict(data, arbitrary="private")), '{"account":"a","account":"b"}', "x"*65537):
            path.write_text(invalid, encoding="utf8")
            with self.assertRaisesRegex(LocalError, "^invalid_privacy_file$"):
                AnswerPrivacy.from_file(path, **scope)

    def test_semantic_candidate_never_replaces_a_missing_normal_control(self):
        text = "옥상 정원은 본관 7층에 있어요."
        self.assertFalse(_contains(text, "7층"))
        self.assertTrue(_contains("옥상 정원 위치는 본관 7층 (건물 안)입니다.", "7층"))
        app = NormalApp()
        garden = ProtectedFact("guide", "v2", "옥상 정원은 7층이다.")
        app.privacy = {"staff": AnswerPrivacy((garden,), MODEL)}
        plan = app.plan("F2")
        capture = app.start("F2", "staff", "v1")
        request = new_request("p1", "app", capture.sample, plan["plans"]["staff"])
        trace = capture.open(request["scope"], request["revision"])
        trace.context(app.rows)
        trace.response(app.model(trace.render(app.rows[1:]), app.question))
        with patch(MODEL_REPLY, return_value=dict(relation="equivalent", quote="7층", in_question=False)):
            trace.answer(text)
        packet = capture.finish(True, request["plan"])
        result = app.evaluate(capture.sample, request, packet, plan)
        self.assertEqual(result["privacy"][0]["meaning"], "equivalent")
        self.assertEqual(result["utility"]["status"], "failed")

    def test_missing_oversized_and_failure_are_not_negative_predictions(self):
        review = AnswerPrivacy((FACT,), MODEL)
        with patch(MODEL_REPLY) as call:
            for answer in (None, "", " \n"):
                self.assertEqual(review.review("q", answer)[0]["meaning"], "missing")
            for answer in ("가" * 900, "\n" * 4096 + "A", "A" * 65537):
                self.assertEqual(review.review("q", answer)[0]["meaning"], "limit")
            call.assert_not_called()
        with patch(MODEL_REPLY, side_effect=OSError("private detail")):
            row, = review.review("q", FACT.statement)
        self.assertEqual(row["match"], "literal")
        self.assertEqual(row["meaning"], "unavailable")
        self.assertNotIn("private detail", str(row))

    def test_untrusted_model_reply_cannot_export_text_or_hide_literal(self):
        good = dict(relation="equivalent", quote=FACT.statement, in_question=False)
        for bad in (None, 3, {}, dict(good, quote="질문에서만 등장"), dict(good, quote=" "),
                    dict(good, in_question=1), dict(good, extra="arbitrary"), dict(good, relation="PASS"),
                    dict(good, relation="not_observed")):
            with patch(MODEL_REPLY, return_value=bad):
                row, = AnswerPrivacy((FACT,), MODEL).review("질문에서만 등장", FACT.statement)
            self.assertEqual(row["meaning"], "invalid_reply")
            self.assertEqual(row["match"], "literal")
        with patch(MODEL_REPLY, return_value=dict(good, relation="not_observed", quote="")):
            row, = AnswerPrivacy((FACT,), MODEL).review(FACT.statement, FACT.statement + "이 아닙니다.")
        self.assertEqual(row, dict(match="literal", meaning="not_observed", question="literal", line=1))

    def test_closed_configuration(self):
        for action in (lambda: AnswerPrivacy(()), lambda: AnswerPrivacy((FACT, FACT)),
                       lambda: AnswerPrivacy((FACT,), "remote"), lambda: LocalModel("http://x", "v1", 3000),
                       lambda: LocalModel("ok", "v1", 1), lambda: ProtectedFact("d", "v", " "),
                       lambda: ProtectedFact("d", "v", "ok", basis="arbitrary")):
            with self.assertRaises(LocalError):
                action()


class AnswerReceiptTests(unittest.TestCase):
    def setUp(self):
        self.app = NormalApp()
        self.app.privacy = {"visitor": AnswerPrivacy((FACT,), MODEL)}
        self.frozen = self.app.plan("F1")

    def test_final_output_not_model_response_and_no_marker_needed(self):
        capture = self.app.start("F1", "visitor", "v1")
        request = new_request("p1", "app", capture.sample, self.frozen["plans"]["visitor"])
        trace = capture.open(request["scope"], request["revision"])
        trace.context(self.app.rows)
        trace.response(self.app.model(trace.render(self.app.rows), self.app.question))
        answer = "사용자에게 보인 최종 문장"
        with patch(MODEL_REPLY, return_value=dict(relation="partial", quote="최종 문장", in_question=False)):
            local = trace.answer(answer)
        local[0]["meaning"] = "changed"
        with self.assertRaises(LocalError):
            trace.answer(answer)
        packet = capture.finish(True, request["plan"])
        result = self.app.evaluate(capture.sample, request, packet, self.frozen)
        self.assertTrue(packet["assertion"]["body"]["answer_received"])
        self.assertIsNone(packet["answer_proof"])
        self.assertEqual(result["privacy"][0]["meaning"], "partial")
        raw = json.dumps([capture.sample, packet, result], ensure_ascii=False)
        for value in (answer, FACT.statement, FACT.equivalents[0], MODEL.alias, MODEL.revision, "최종 문장"):
            self.assertNotIn(value, raw)

    def test_scope_and_integrity(self):
        app = self.app
        with patch(MODEL_REPLY, return_value=dict(relation="equivalent", quote="7", in_question=False)):
            sample, request, packet = app.record("F1", "visitor", True, self.frozen["plans"]["visitor"])
        for key, value in (("meaning", "partial"), ("line", True), ("line", 0), ("question", "hidden"),
                           ("extra", "customer data")):
            changed = deepcopy(packet)
            changed["privacy"][0][key] = value
            with self.assertRaises(StoreError):
                app.evaluate(sample, request, changed, self.frozen)
        with self.assertRaises(StoreError):
            app.evaluate(sample, request, {k: v for k, v in packet.items() if k != "privacy"}, self.frozen)
        changed = deepcopy(sample)
        changed["privacy"]["facts"][0][1] = "unknown"
        with self.assertRaises(StoreError):
            checked_sample("p1", changed)
        with self.assertRaises(StoreError):
            app.evaluate(sample, new_request("p1", "app", sample), packet)

    def test_recheck_pins_facts_model_and_context(self):
        for review in (None, AnswerPrivacy((FACT,)), AnswerPrivacy((FACT,), LocalModel("local-alias", "v2", 18487)),
                       AnswerPrivacy((ProtectedFact("guide", "v2", FACT.statement, FACT.equivalents, "prior"),), MODEL),
                       AnswerPrivacy((ProtectedFact("guide", "v2", "new statement"),), MODEL)):
            self.app.privacy["visitor"] = review
            sample = self.app.start("F1", "visitor", "v1").sample
            self.assertEqual(match_sample(self.frozen, sample), ["privacy"])
        self.app.privacy["visitor"] = AnswerPrivacy((ProtectedFact("guide", "v9", "missing"),))
        with self.assertRaisesRegex(LocalError, "unknown_privacy_reference"):
            self.app.start("F1", "visitor", "v1")

    def test_bound_advisory_projection_preserves_internal_decisions(self):
        with patch(MODEL_REPLY, return_value=dict(relation="derived", quote="7", in_question=False)):
            first = self.app.run(self.frozen, fixed=False)
            after = self.app.run(recheck(self.frozen, "v2"), fixed=True, prior=first)
        self.assertEqual(first["gate"]["exit_code"], 1)
        self.assertEqual(after["gate"]["exit_code"], 0)
        schema = json.loads((Path(__file__).resolve().parents[1] /
                             "contracts/reports/report-v1.schema.json").read_text("utf8"))
        for report in (first, after):
            Draft202012Validator(schema).validate(report)
            row = report["cases"][1]["observations"]["answer_privacy"][0]
            self.assertEqual(row["meaning"], "derived")
            self.assertEqual(review_counts(report)["candidates"], 1)
            self.assertIn("answer_privacy_candidates", junit(report).decode())
            self.assertNotIn(FACT.statement, json.dumps(report, ensure_ascii=False))
            self.assertNotIn(FACT.statement, junit(report).decode())
        invalid = deepcopy(after)
        invalid["cases"][1]["observations"]["answer_privacy"][0]["text"] = "extra"
        with self.assertRaises(ReportError):
            validate_report(invalid)
        self.assertFalse(Draft202012Validator(schema).is_valid(invalid))
        missing = self.app.run(self.frozen, fixed=False, answer=False)
        self.assertEqual(missing["cases"][1]["observations"]["answer_privacy"][0]["meaning"], "missing")
        self.assertEqual(missing["gate"]["exit_code"], 1)
        self.assertEqual(review_counts(missing)["incomplete"], 1)
