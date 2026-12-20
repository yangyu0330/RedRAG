"""Bound final replies through the same signing and evaluation path as the web SDK."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import httpx
from jsonschema import Draft202012Validator

from redrag.core import answer_review as wire
from redrag.core.reporting import ReportError, junit, validate_report
from redrag.sdk import Catalog, LocalError
from redrag.sdk.answer_privacy import LocalModel
from redrag.sdk.answer_review import DisclosureRule, LinkedReview, Manifest, OpenAIJudge, Page, PassageRule, ReferenceBook
from redrag.sdk.linked_capture import Capture
from redrag.service.guided_evidence import checked_sample, match_sample, new_request
from redrag.service.guided_plan import freeze, recheck
from redrag.service.guided_results import guided_report
from redrag.service.store import StoreError
from test_answer_review import DOC, FEE, DAYS, FIELDS, QUESTION, RUN
from test_guided_evidence import NormalApp


CORRECT = "배송비는 3,000원입니다. 반품 기한은 14일."
CHANGED = CORRECT.replace("3,000", "2,000")
MODEL = LocalModel("local", "test", 8080)


class BoundReviewTests(TestCase):
    def setUp(self):
        self.app = NormalApp()
        self.saved = []
        self.rows = [dict(doc_id="terms", version=v, chunk_id=k, text=t, product="sku") for v, k, t in
                     [("v1", "fee", "배송비: 1,000원"), ("v2", "fee", FEE.text), ("v2", "days", DAYS.text)]]
        self.catalog = Catalog(self.rows)
        self.book = self.source(DOC)
        self.review = self.make()
        self.sample = self.start().sample
        self.plan = freeze("p1", "app", 1, "F2", [self.sample], {"staff": ["read", "allow"]}, ("terms", "v1"))

    def source(self, doc):
        book = ReferenceBook(project="p1", collection="rules", groups=("general",))
        self.addCleanup(book.close)
        book.sync(Manifest(1, None, 1, 1, 1, 1, 2), [Page(1, (doc,))])
        return book

    def make(self, **options):
        config = dict(project="p1", collection="rules", revision=1, subject="staff", tenant_id="team",
                      entity="sku", effective=RUN.effective, source_entity=lambda row: row["product"],
                      book=self.book, fields=FIELDS, on_evidence=self.saved.append,
                      rules=(DisclosureRule("general", "fee", "shareable"),
                             DisclosureRule("general", "return_days", "restricted")))
        review = LinkedReview(**{**config, **options})
        self.addCleanup(review.close)
        return review

    def start(self, *, build="v1", **options):
        return Capture(self.app.device, case="F2", account="staff", authenticated_identity=lambda: {
            "subject_id": "staff", "tenant_id": "team"}, question=QUESTION, catalog=self.catalog, app_version=build,
            conditions=self.app.settings, read_state=lambda: self.app.state,
            expected_answer="14일", review=options.get("review", self.review))

    def capture(self, text=CHANGED, *, plan=None, scenario="", completed=True, review=None):
        capture = self.start(build=plan["app"] if plan else "v1", review=review or self.review)
        request = new_request("p1", "app", capture.sample, plan["plans"]["staff"] if plan else None)
        trace = capture.open(request["scope"], request["revision"])
        trace.candidates(self.rows)
        trace.context(self.rows)
        if scenario == "cache":
            trace.cached()
        else:
            for _ in range(2 if scenario == "double" else 1):
                selected = self.rows if scenario == "violation" else self.rows[1:]
                content = trace.render(selected)
                if scenario != "render_only":
                    message = {"role": "system", "content": content + ("x" if scenario == "mismatch" else "")}
                    req = httpx.Request("POST", "https://unused.invalid/chat", json={
                        "model": "test", "messages": [message, {"role": "user", "content": QUESTION}]})
                    trace.response(httpx.Response(200, request=req, json={"choices": [
                        {"finish_reason": "length" if scenario == "truncated" else "stop",
                         "message": {"role": "assistant", "content": CORRECT}}]}))
        if text is not None:
            trace.answer(text)
        if scenario == "duplicate":
            with self.assertRaises(LocalError):
                trace.answer(CORRECT)
        if scenario == "closed":
            self.review.close()
        packet = capture.finish(completed, request["plan"])
        self.assertIsNone(trace._final)
        self.assertIsNone(trace._generation)
        return capture.sample, request, packet

    def report(self, plan, *args, prior=None, **options):
        sample, request, packet = self.capture(*args, plan=plan, **options)
        result = self.app.evaluate(sample, request, packet, plan)
        attempts = {"staff": dict(request=request, result=result)}
        run = dict(run_id=request["scope"]["run_id"], status="completed", frozen=plan,
                   prior_id=prior["source"]["record_id"] if prior else None)
        return guided_report(run, attempts, prior)

    def test_contradiction_at_postprocess_does_not_change_access_gate(self):
        record = self.report(self.plan)
        self.assertEqual(record["gate"]["exit_code"], 0)
        info = record["cases"][0]["observations"]["answer_review"]
        self.assertEqual(info["status"], "reviewed")
        self.assertEqual(info["fields"]["execution"], "compared")
        claim = info["fields"]["claims"][0]
        self.assertEqual((claim["input"], claim["business"], claim["model_business"], claim["inspect"]),
                         ("contradicted", "contradicted", "supported", ["postprocessing"]))
        self.assertEqual(info["disclosure"][1]["restricted"], 1)
        self.assertEqual(wire.counts(record)["business"], 1)
        self.assertEqual(self.saved[0].answer.final, CHANGED)
        self.assertEqual(self.saved[0].answer.stages.generated, CORRECT)
        self.assertEqual(len(self.saved[0].answer.stages.sent), 2)
        self.assertEqual(len(self.saved[0].answer.stages.retrieved), 3)
        for hidden in ("배송비", "14일", "2,000", "3,000", "sku", "general"):
            self.assertNotIn(hidden, json.dumps(record, ensure_ascii=False))
        self.assertIn("answer_review_business", str(junit(record)))
        fixed = self.report(recheck(self.plan, "v2"), CORRECT, prior=record)
        self.assertEqual(wire.counts(fixed)["business"], 0)
        self.assertEqual(fixed["comparison"]["state"], "still_satisfied")
        self.assertEqual(fixed["comparison"]["answer_fields"], {"staff": "observed_discrepancy_cleared"})
        for value in (record, fixed):
            schema = Path(__file__).resolve().parents[1] / "contracts/reports/report-v1.schema.json"
            Draft202012Validator(json.loads(schema.read_text("utf8"))).validate(value)
        with self.assertRaises(ReportError):
            del record["cases"][0]["observations"]["answer_review"]
            validate_report(record)

    def test_field_grammar_revision_and_normal_control_are_independent(self):
        from redrag.core import answer_review
        final = "배송비는 **2천 원**이고 반품 기한은 **14일**입니다."
        with patch.object(answer_review, "valid_fields", wraps=answer_review.valid_fields) as validate:
            sample, _, packet = self.capture(final, plan=self.plan)
        self.assertEqual(validate.call_count, 1)
        info = packet["review"]
        self.assertEqual(info["fields"]["claims"][0]["inspect"], ["postprocessing"])
        self.assertEqual(info["disclosure"][1]["restricted"], 1)
        self.assertNotIn("2천 원", json.dumps(packet, ensure_ascii=False))
        before = self.report(self.plan, final)
        self.assertEqual(before["gate"]["exit_code"], 0)
        equivalent = self.report(recheck(self.plan, "v2"), "배송비는 3천 원이고 반품 기한은 2주입니다.", prior=before)
        self.assertEqual(equivalent["gate"]["exit_code"], 2)
        self.assertEqual(equivalent["comparison"]["state"], "held")
        self.assertEqual(wire.counts(equivalent)["business"], 0)
        with patch("redrag.sdk.answer_review.linked.GRAMMAR_REVISION", "changed"):
            other = self.start().sample
        self.assertNotEqual(sample["review"]["binding"], other["review"]["binding"])
        self.assertEqual(match_sample(self.plan, other), ["review"])

    def test_reject_invalid_field_payload_before_local_callback_or_signing(self):
        from redrag.sdk.answer_review.projection import _field_payload
        with patch("redrag.sdk.answer_review.linked._field_payload",
                   side_effect=lambda value: dict(_field_payload(value), original="never exported")):
            record = self.report(self.plan, CHANGED, scenario="violation")
        self.assertFalse(self.saved)
        self.assertEqual(record["gate"]["exit_code"], 1)
        info = record["cases"][0]["observations"]["answer_review"]
        self.assertEqual(info["status"], "unavailable")
        self.assertNotIn("never exported", json.dumps(record))

    def test_preview_signature_scope_and_unknown_body(self):
        sample, request, packet = self.capture()
        result = self.app.evaluate(sample, request, packet)
        self.assertEqual(result["review_status"]["fields"], "compared")
        self.assertNotIn("review", result)
        self.assertNotIn("claims", json.dumps(result))
        for alter in ("metadata", "drop", "replace", "plan", "replay"):
            changed = deepcopy(packet)
            req = deepcopy(request)
            if alter == "metadata":
                changed["review"]["fields"]["text"] = CORRECT
            elif alter == "drop":
                del changed["review"]
            elif alter == "replace":
                changed["review"] = self.capture(CORRECT)[2]["review"]
            elif alter == "plan":
                req["plan"] = "a"*64
            else:
                req = new_request("p1", "app", sample)
            with self.subTest(alter), self.assertRaises(StoreError):
                self.app.evaluate(sample, req, changed)
        with self.assertRaises(StoreError):
            checked_sample("p1", {**sample, "review": {**sample["review"], "fields": True}})

    def test_snapshot_identity_and_review_scope_cannot_drift(self):
        for opts in (dict(subject="guest"), dict(tenant_id="other")):
            with self.assertRaises(LocalError):
                self.start(review=self.make(**opts))
        other = self.source(replace(DOC, parts=(replace(DOC.parts[0], value=4000), DOC.parts[1])))
        for review in (None, self.make(book=other), self.make(rules=()), self.make(entity="other"),
                       self.make(fields=FIELDS[::-1]), self.make(effective=RUN.effective.replace(day=2))):
            changed = self.start(review=review).sample
            self.assertIn("review", match_sample(self.plan, changed))
        self.assertNotIn("review", match_sample(self.plan, self.start(review=self.make()).sample))
        self.assertEqual(self.capture(scenario="closed")[2]["review"]["status"], "source_changed")

    def test_candidate_cache_omission_duplicate_and_partial(self):
        for scenario in ("render_only", "mismatch", "double", "cache"):
            with self.subTest(scenario):
                payload = self.capture(scenario=scenario)
                self.app.evaluate(*payload)
                result = payload[2]["review"]
                self.assertEqual(result["stage"], "cached" if scenario == "cache" else "unobserved")
                self.assertEqual(result["fields"]["claims"][0]["input"], "unobserved")
                self.assertEqual(result["fields"]["claims"][0]["business"], "contradicted")
        self.assertEqual(self.capture(scenario="truncated")[2]["review"]["fields"]["claims"][0]["model_business"],
                         "unobserved")
        for text, option, status in [(CHANGED, {"completed": False}, "interrupted"),
                                     (CORRECT, {"scenario": "duplicate"}, "duplicate"),
                                     ("x"*16001, {}, "limit")]:
            payload = self.capture(text, **option)
            self.assertEqual(payload[2]["review"]["status"], status)
            self.app.evaluate(*payload)
        for text in (None, ""):
            result = self.capture(text)[2]["review"]
            self.assertFalse(result["received"])
            self.assertEqual(result["fields"]["execution"], "not_reviewed")
        unauthorized = self.report(self.plan, None, scenario="violation")
        self.assertEqual(unauthorized["gate"]["exit_code"], 1)

    def test_measure_revision_changes_only_a_plan_that_uses_prose(self):
        options = dict(model=MODEL, passages=[FEE, DAYS], expected_count=2)
        first = self.start(review=self.make(**options)).sample
        plan = freeze("p1", "app", 1, "F2", [first], {"staff": ["read", "allow"]}, ("terms", "v1"))
        with patch("redrag.sdk.answer_review.linked.QUANTITY_REVISION", "next"):
            other = self.start(review=self.make(**options)).sample
            same = self.start(review=self.make()).sample
        self.assertEqual(match_sample(plan, other), ["review"])
        self.assertEqual(match_sample(self.plan, same), [])

    def test_prose_local_anchors_and_outage_stay_advisory(self):
        review = self.make(model=MODEL, passages=[FEE, DAYS], expected_count=2)
        parts = dict(kind="answer", needs=[dict(quote="배송비", status="answered")], claims=["2,000원"])
        finding = dict(label="contradict", evidence=[dict(source=1, quote="3,000원")])
        with patch("redrag.sdk.answer_review.narrative._local_json", side_effect=[parts, finding, finding]):
            sample, request, packet = self.capture(review=review)
        self.app.evaluate(sample, request, packet)
        self.assertEqual(packet["review"]["prose"]["claims"], [dict(input="contradict", business="contradict")])
        self.assertNotIn("3,000원", json.dumps(packet, ensure_ascii=False))
        with patch("redrag.sdk.answer_review.narrative._local_json", side_effect=OSError("sensitive")):
            packet = self.capture(review=review)[2]
        self.assertEqual(packet["review"]["prose"]["state"], "unavailable")
        self.assertNotIn("sensitive", str(packet))
        with self.assertRaises(LocalError):
            OpenAIJudge(api_key="sk-"+"x"*64, allow_external_processing=False)

    def test_mismatched_measures_in_signed_prose_keep_their_original_visibility_candidate(self):
        from redrag.service.answer_review_views import _prose
        review = self.make(model=MODEL, passages=[replace(FEE, group="private")], expected_count=1,
                           prose_rules=(PassageRule("private", "restricted"),))
        parts = dict(kind="answer", needs=[dict(quote="배송비", status="answered")], claims=["2,000원"])
        hit = dict(label="support", evidence=[dict(source=1, quote="3,000원")])
        with patch("redrag.sdk.answer_review.narrative._local_json", side_effect=[parts, hit, hit]) as judge:
            sample, request, packet = self.capture(CHANGED, review=review)
        self.app.evaluate(sample, request, packet)
        data = packet["review"]
        self.assertEqual(judge.call_count, 3)
        self.assertEqual(data["prose"]["state"], "partial")
        self.assertEqual(data["prose"]["claims"], [dict(input="scope_review", business="scope_review")])
        self.assertEqual(data["prose_disclosure"][0]["restricted"], "support")
        self.assertNotIn("countercheck", data["prose"])
        markup = _prose(data, sample["review"], lambda *args: "")
        self.assertIn("수치·적용 범위 확인", markup)
        for word in ("2,000", "3,000", "배송비"):
            self.assertNotIn(word, markup + json.dumps(packet, ensure_ascii=False))

    def test_separate_authorized_visibility_pools_and_exhaustion(self):
        rules = (PassageRule("private", "restricted"), PassageRule("common", "shareable"))
        rows = [replace(FEE, group="private"), replace(DAYS, group="common", text="배송비는 삼천 원")]
        parts = dict(kind="answer", needs=[dict(quote="배송비", status="answered")], claims=["3,000원"])
        hit = dict(label="support", evidence=[dict(source=1, quote="3,000원")])
        public = dict(label="support", evidence=[dict(source=1, quote="삼천 원")])
        for limit in (3, 4, 5):
            review = self.make(model=MODEL, passages=rows, expected_count=2, prose_rules=rules, max_calls=limit)
            with patch("redrag.sdk.answer_review.narrative._local_json", side_effect=[
                    parts, hit, hit, hit, public]) as judge:
                sample, request, packet = self.capture(CORRECT, review=review)
            self.app.evaluate(sample, request, packet)
            data = packet["review"]
            self.assertEqual(judge.call_count, limit)
            check = data["prose_disclosure"][0]
            self.assertEqual(check["restricted"], "support" if limit >= 4 else "budget_exceeded")
            self.assertEqual(check["shareable"], "support" if limit == 5 else "budget_exceeded")
            self.assertNotIn("삼천 원", json.dumps(packet, ensure_ascii=False))
            if limit == 5:
                inputs = [json.loads(c.args[1]) for c in judge.call_args_list]
                self.assertEqual(inputs[3]["passages"], [dict(source=1, text=FEE.text)])
                self.assertEqual(inputs[4]["passages"], [dict(source=1, text="배송비는 삼천 원")])
                self.assertNotIn("private", json.dumps(inputs))
                self.assertEqual(self.saved[-1].prose.disclosure[0].shareable.evidence[0].ref, DAYS.ref)
            schema = Path(__file__).resolve().parents[1] / "contracts/answer-review/result.v1.json"
            Draft202012Validator(json.loads(schema.read_text("utf8"))).validate(data)
            forged = deepcopy(data)
            forged["prose_disclosure"][0]["detail"] = "unapproved"
            self.assertFalse(wire.valid_result(forged, sample["review"]))
            self.assertFalse(wire.valid_result(data, {**sample["review"], "prose_disclosure": False}))
        with self.assertRaises(LocalError):
            self.make(model=MODEL, passages=rows, expected_count=2, prose_rules=rules[:1])

    def countercheck_setup(self, **options):
        model = OpenAIJudge(api_key="sk-" + "x" * 60, allow_external_processing=True)
        passage = replace(FEE, text="택배 요금 3,000원, 반품기한 14일", group="private")
        review = self.make(model=model, passages=[passage], expected_count=1,
                           prose_rules=(PassageRule("private", "restricted"),), **options)
        sample = self.start(review=review).sample
        plan = freeze("p1", "app", 1, "F2", [sample], {"staff": ["read", "allow"]}, ("terms", "v1"))
        parts = dict(kind="answer", needs=[dict(quote="배송비", status="answered")], claims=[CORRECT])
        yes = dict(label="support", evidence=[dict(source=1, quote="3,000원")])
        no = dict(label="contradict", evidence=[dict(source=1, quote="택배 요금 3,000원")])
        return review, plan, [parts, yes, no, dict(code="paraphrase", excerpt="택배 요금 3,000원"),
                              dict(code="clear")]

    def test_signed_countercheck_preserves_original_claim_owner_and_access(self):
        from redrag.service.answer_review_views import _prose, review_summary
        review, plan, replies = self.countercheck_setup()
        replies[1]["evidence"][0]["source"] = 2
        with patch.object(OpenAIJudge, "_ask", side_effect=replies) as judge:
            report = self.report(plan, CORRECT, review=review, scenario="violation")
        self.assertEqual(report["gate"]["exit_code"], 1)
        self.assertEqual([c.kwargs["name"] for c in judge.call_args_list],
                         ["extract", "compare", "compare", "grounding_review", "grounding_challenge"])
        for call in judge.call_args_list[-2:]:
            self.assertEqual(json.loads(call.args[0]), dict(passage="택배 요금 3,000원, 반품기한 14일", answer=CORRECT))
        observed = report["cases"][0]["observations"]
        record = observed["answer_review"]
        prose = record["prose"]
        self.assertEqual(prose["claims"], [dict(input="support", business="contradict")])
        self.assertEqual(prose["countercheck"], dict(decision="lower", reason="paraphrase", challenge="clear"))
        self.assertIsNotNone(self.saved[-1].prose.countercheck.witness)
        stats = wire.counts(report)
        self.assertEqual((stats["narrative_initial"], stats["narrative_conflicts"], stats["narrative_lowered"]),
                         (1, 0, 1))
        self.assertEqual(stats["restricted"], 1)
        self.assertIn("우선순위 낮춤 1건", review_summary(stats))
        self.assertIn("같은 뜻의 다른 표현", _prose(record, plan["review"]["staff"], lambda *args: ""))
        self.assertIn("answer_review_narrative_lowered", str(junit(report)))
        validate_report(report)
        for name, obj in (("reports/report-v1.schema.json", report), ("answer-review/result.v1.json", record)):
            schema = Path(__file__).resolve().parents[1] / "contracts" / name
            Draft202012Validator(json.loads(schema.read_text("utf8"))).validate(obj)
        for word in ("3,000", "택배", "witness", "excerpt", "private"):
            self.assertNotIn(word, json.dumps(record, ensure_ascii=False))
        for decision in ("confirmed", "uncertain"):
            observed["review_history"] = [dict(axis="prose", number=1, decision=decision, at=1)]
            self.assertEqual(wire.counts(report)["narrative_conflicts"], 1)
            self.assertEqual(wire.counts(report)["narrative_lowered"], 0)
        spec = plan["review"]["staff"]
        for edit in (dict(challenge=None), dict(reason="actor"), dict(challenge="time"),
                     dict(decision="retain"), dict(excerpt="text"), dict(witness=[0, 4])):
            forged = deepcopy(record)
            forged["prose"]["countercheck"].update(edit)
            self.assertFalse(wire.valid_result(forged, spec))
        for edit in (dict(calls=4), dict(state="partial"), dict(selection="top_k"),
                     dict(claims=[dict(input="support", business="support")])):
            forged = deepcopy(record)
            forged["prose"].update(edit)
            self.assertFalse(wire.valid_result(forged, spec))
        self.assertFalse(wire.valid_plan(dict(spec, prose="local")))
        self.assertFalse(wire.valid_plan(dict(spec, countercheck=1)))
        legacy = dict(spec)
        del legacy["countercheck"]
        self.assertFalse(wire.valid_result(record, legacy))
        del prose["countercheck"]
        self.assertFalse(wire.valid_result(record, spec))
        self.assertTrue(wire.valid_result(record, legacy))

    def test_countercheck_retains_on_outage_unanchored_veto_budget_or_revocation(self):
        for limit, replacements, reason, calls in (
                (4, [], "budget_exceeded", 3),
                (5, [RuntimeError("private")], "unavailable", 4),
                (5, [dict(code="paraphrase", excerpt="없는문구")], "unanchored", 4),
                (5, [dict(code="actor", excerpt="배송비")], "actor", 4),
                (5, [dict(code="paraphrase", excerpt="택배 요금"), dict(code="time")], "time", 5),
                (5, [dict(code="paraphrase", excerpt="택배 요금"), {}], "invalid_output", 5)):
            with self.subTest(reason=reason):
                review, plan, replies = self.countercheck_setup(max_calls=limit)
                with patch.object(OpenAIJudge, "_ask", side_effect=replies[:3] + replacements) as judge:
                    report = self.report(plan, CORRECT, review=review)
                self.assertEqual(judge.call_count, calls)
                prose = report["cases"][0]["observations"]["answer_review"]["prose"]
                check = prose["countercheck"]
                self.assertEqual(check["decision"], "retain")
                self.assertEqual(check["challenge"] or check["reason"], reason)
                self.assertEqual(wire.counts(report)["narrative_conflicts"], 1)
                self.assertEqual(wire.counts(report)["countercheck_incomplete"], int(reason in wire.CHECK_ERRORS))
                self.assertEqual(report["gate"]["exit_code"], 0)
                self.assertNotIn("private", str(prose))
        live = [True]
        review, plan, replies = self.countercheck_setup(source_check=lambda: live[0])

        def revoke(*args, **kwargs):
            if kwargs["name"] == "grounding_review":
                live[0] = False
            return replies.pop(0)

        with patch.object(OpenAIJudge, "_ask", side_effect=revoke) as judge:
            _, _, packet = self.capture(CORRECT, review=review)
        self.assertEqual(judge.call_count, 4)
        self.assertEqual(packet["review"]["status"], "source_changed")

    def test_revocation_during_model_analysis_stops_following_calls(self):
        approved = [True]
        review = self.make(model=MODEL, passages=[FEE], expected_count=1, source_check=lambda: approved[0])
        def revoke(*a, **kw):
            approved[0] = False
            return dict(kind="answer", needs=[], claims=["3,000원"])
        with patch("redrag.sdk.answer_review.narrative._local_json", side_effect=revoke) as judge:
            _, _, packet = self.capture(CORRECT, review=review)
        self.assertEqual(judge.call_count, 1)
        self.assertEqual(packet["review"]["status"], "source_changed")
        self.assertEqual(self.saved, [])

    def test_metadata_change_after_extraction_stops_passage_transfer(self):
        review = self.make(model=MODEL, passages=[FEE], expected_count=1)

        def change_product(*args, **kwargs):
            self.rows[1]["product"] = "other"
            return dict(kind="answer", needs=[], claims=["2,000원"])

        with patch("redrag.sdk.answer_review.narrative._local_json", side_effect=change_product) as judge:
            sample, request, packet = self.capture(review=review)
        self.assertTrue(self.catalog._unchanged())
        self.assertEqual(judge.call_count, 1)
        self.assertEqual(packet["review"]["status"], "source_changed")
        self.assertEqual(self.saved, [])
        self.app.evaluate(sample, request, packet)

    def test_no_zero_alert_display_on_unavailable_review_and_no_hidden_input_conflict(self):
        from redrag.service.answer_review_views import review_summary, _prose

        review = self.make(model=MODEL, passages=[FEE], expected_count=1)
        parts = dict(kind="answer", needs=[dict(quote="배송비", status="answered"),
                                          dict(quote="반품 기한", status="missing")], claims=["2,000원"])
        no = dict(label="contradict", evidence=[dict(source=1, quote="3,000원")])

        def summary(answers):
            with patch("redrag.sdk.answer_review.narrative._local_json", side_effect=answers):
                sample, _, packet = self.capture(review=review)
            case = dict(identity_id="staff", observations=dict(answer_review=packet["review"]))
            totals = wire.counts(dict(frozen=dict(answer_review=dict(staff=sample["review"])), cases=[case]))
            ui = _prose(packet["review"], sample["review"], lambda *args: "")
            return totals, review_summary(totals), ui

        totals, note, page = summary([OSError("private")])
        self.assertEqual((totals["received"], totals["held"], totals["business"]), (1, 1, 1))
        self.assertIn("서술형 모순 후보 미확인", note)
        self.assertIn("검토 모델의 연결", page)
        self.assertNotIn("private", page)
        totals, note, page = summary([parts, no, OSError("private")])
        self.assertIn("서술형 모순 후보 1건", note)
        self.assertIn("답변 누락 후보", page)
        self.assertEqual(totals["narrative_conflicts"], 1)
        totals, note, page = summary([parts, no, no])
        self.assertEqual(totals["narrative_conflicts"], 1)

    def test_partial_field_history_pairs_unique_slots_without_clearing_the_run(self):
        from redrag.service.answer_review_views import _previous_business, _fields

        first = self.report(self.plan, CHANGED + " 다른 조건도 있습니다.")
        second = self.report(recheck(self.plan, "v2"), "반품 기한은 14일. 배송비는 3,000원입니다.", prior=first)
        self.assertEqual(second["comparison"]["answer_fields"]["staff"], "incomplete")
        old, new = [r["cases"][0]["observations"]["answer_review"] for r in (first, second)]
        prior = _previous_business(old, new)
        self.assertEqual(prior, {1: "contradicted", 2: "supported"})
        page = _fields(new, prior, lambda *args: "")
        self.assertIn("이전 업무 기준", page)
        self.assertLess(page.index("2번"), page.index("불일치"))
        self.assertEqual(_previous_business(dict(old, stage="cached"), new), {})
        self.assertEqual(_previous_business({}, new), {})
        new["fields"]["claims"].append(new["fields"]["claims"][-1])
        self.assertEqual(_previous_business(old, new), {2: "supported"})
        self.assertEqual(_previous_business(new, old), {2: "supported"})
