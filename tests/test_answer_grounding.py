"""Offline tests for evidence, scope, completeness and the locked experiment."""

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from experiments.answer_review import alert_results, alert_study as study, business_alerts
from redrag.core import answer_review as wire, grounding
from redrag.sdk.answer_review import Answer, Candidates, Excerpt, OpenAIJudge, Stages, review_text
from redrag.service.answer_review_views import CHECK_DETAIL
from test_answer_review import RUN

SOURCE = Excerpt(("faq", "v2", "policy"), "sku", "처리에는 3일이 걸리고 배송은 2회 진행됩니다.")
STAGE = Stages(RUN, sent=(SOURCE,), cache_hit=False)
ANSWER = Answer(RUN, "처리와 배송은?", "처리에 3일이 걸리며 2회 배송합니다.", STAGE)
REFERENCE = Candidates(RUN, (SOURCE,), False, 1)


class AdjudicationTests(TestCase):
    def test_guard_and_unique_excerpt_block_false_clearance(self):
        for passage, reply, witness, reason in (
                ("일반 택배는 유료입니다.", "택배가 유료입니다.", "일반 택배는 무료", "unanchored"),
                ("일반 택배, 일반 택배", "택배입니다.", "일반 택배", "unanchored"),
                ("일반 택배는 유료입니다.", "택배가 유료입니다.", "일반", "unanchored"),
                ("일반 택배는 2,000원입니다.", "일반 택배는 3,000원입니다.", "일반 택배", "number_changed"),
                ("일반 택배는 유료입니다.", "모든 택배가 유료입니다.", "일반 택배", "limit_changed")):
            with self.subTest(reason=reason):
                def ask(prompt, name, payload, schema):
                    self.assertEqual(name, "grounding_review")
                    self.assertEqual(json.loads(payload), {"passage": passage, "answer": reply})
                    return "received", dict(code="direct", excerpt=witness)
                result = grounding.check(passage, reply, ask)
                self.assertEqual((result.decision, result.challenge), ("retain", reason))
        self.assertIsNone(grounding.guard("3,000원", "３０００원"))
        self.assertEqual(grounding.locate("가나다라", "나다"), (1, 3))

    def _run(self, answer=ANSWER, sources=REFERENCE, *, claims=None, results=None):
        judge = OpenAIJudge(api_key="sk-" + "x" * 32, allow_external_processing=True)
        pieces = dict(kind="answer", needs=[dict(quote="처리", status="answered")],
                      claims=claims or [answer.final])
        dispute = dict(label="contradict", evidence=[dict(source=1, quote="처리에는")])
        outputs = [pieces, dispute, dispute, dict(code="paraphrase", excerpt="처리에는 3일"), dict(code="clear")]
        with patch.object(OpenAIJudge, "_ask", side_effect=results or outputs) as ask:
            report = review_text(answer, model=judge, candidates=sources)
        return report, ask.call_count

    def test_one_source_two_axes_and_no_silent_coverage_expansion(self):
        report, calls = self._run()
        self.assertEqual((report.countercheck.decision, calls), ("lower", 5))
        self.assertEqual((report.claims[0].actual_input.label, report.claims[0].business_candidates.label),
                         ("contradict", "contradict"))
        for alternative in (replace(SOURCE, ref=("faq", "v1", "policy")),
                            replace(SOURCE, text=SOURCE.text + " 보충.")):
            report, calls = self._run(sources=replace(REFERENCE, passages=(alternative,)))
            self.assertEqual((report.countercheck.reason, calls), ("multiple_passages", 3))
        for other in (replace(REFERENCE, more=True, snapshot_count=3), replace(REFERENCE, snapshot_count=2)):
            report, calls = self._run(sources=other)
            self.assertIsNone(report.countercheck)
            self.assertEqual(calls, 3)
        report, calls = self._run(claims=["처리에 3일이 걸리며"])
        self.assertEqual((report.uncovered_markers, calls, report.countercheck), (1, 3, None))
        report, calls = self._run(replace(ANSWER, stages=Stages(RUN, cache_hit=True)))
        self.assertIsNone(report.countercheck)
        self.assertEqual(calls, 2)

    def test_protect_question_conditions_exceptions_and_swapped_units(self):
        for answer in (replace(ANSWER, question="모든 신청의 처리와 배송은?"),
                       replace(ANSWER, final="네, 3일이 걸립니다."),
                       replace(ANSWER, final="처리에 2일이 걸리며 3회 배송합니다."),
                       replace(ANSWER, final="처리에 3일 넘게 걸리며 2회 배송합니다.")):
            report, calls = self._run(answer)
            self.assertEqual((report.countercheck.reason, calls), ("context_required", 3))
        limited = replace(SOURCE, text="처리에는 최소 3일 이상이 걸립니다.")
        report, calls = self._run(replace(ANSWER, stages=Stages(RUN, sent=(limited,), cache_hit=False)),
                                  replace(REFERENCE, passages=(limited,)))
        self.assertEqual((report.countercheck.reason, calls), ("context_required", 3))
        self.assertEqual(set(CHECK_DETAIL), set((*grounding.RISKS, *grounding.EQUIVALENT,
                                                *wire.CHECK_SKIPS, *wire.CHECK_BLOCKS)))

    def test_criteria_reject_exchanges_and_unresolved_cases(self):
        cases = {"one": dict(expected="U", legacy="U"), "two": dict(expected="U", legacy="S"),
                 "three": dict(expected="S", legacy="U")}
        records = {"one": dict(screen="S", review=dict(decision="retain")),
                   "two": dict(screen="U", review=dict(decision="retain")),
                   "three": dict(screen="U", review=dict(decision="lower"))}
        scores = study.metrics(cases, records)
        self.assertEqual(scores["fresh"]["tp"], scores["original"]["tp"])
        self.assertEqual(scores["fresh"]["lost_tp"], 1)
        self.assertFalse(study.accepted(scores))
        records["one"]["screen"] = "U"
        self.assertTrue(study.accepted(study.metrics(cases, records)))
        records["three"]["screen"] = "invalid_output"
        scores = study.metrics(cases, records)
        self.assertEqual(scores["fresh"]["unresolved_S"], 1)
        self.assertFalse(study.accepted(scores))

    def test_insufficient_evidence_remains_visible_alongside_conflicts(self):
        from redrag.service.answer_review_views import review_summary
        prose = dict(state="partial", claims=[dict(input="insufficient", business="insufficient"),
                                              dict(input="insufficient", business="contradict")])
        result = dict(received=True, status="reviewed", prose=prose)
        report = dict(frozen=dict(answer_review=dict(user=dict(fields=0, disclosure=False, prose="openai"))),
                      cases=[dict(identity_id="user", observations=dict(answer_review=result))])
        stats = wire.counts(report)
        self.assertEqual(stats["held"], 1)
        self.assertEqual(stats["narrative_insufficient"], 2)
        self.assertEqual(stats["narrative_conflicts"], 1)
        self.assertIn("근거 부족 2건", review_summary(stats))
        prose["claims"].pop()
        self.assertIn("모순 후보 미확인", review_summary(wire.counts(report)))

    def test_schemas_include_same_metadata_in_exports(self):
        base = Path(__file__).resolve().parents[1] / "contracts"
        schema = json.loads((base / "answer-review/result.v1.json").read_text("utf8"))
        report = json.loads((base / "reports/report-v1.schema.json").read_text("utf8"))
        self.assertEqual(schema["properties"]["prose"], report["$defs"]["review"]["properties"]["prose"])

    def test_offline_artifact_checks_all_denominators_and_raw_text_exclusion(self):
        report = alert_results.verify()
        self.assertEqual(report["acceptance"], dict(dev=True, check=True, all=True))
        self.assertEqual(report["scores"]["all"]["original"],
                         dict(n=1062, tn=439, fp=88, tp=533, fn=2))
        self.assertEqual(report["scores"]["all"]["fresh"],
                         dict(n=1062, tn=455, fp=72, tp=533, fn=2, removed_fp=18, added_fp=2))
        self.assertEqual(report["scores"]["all"]["paired"]["fp"], 73)
        self.assertEqual(report["scores"]["check"]["fresh"]["fp"], 55)
        self.assertEqual(report["scores"]["check"]["fresh"]["tp"], 408)
        self.assertEqual(report["original_alerts"]["outcome"], dict(lower=15, retain=73))
        self.assertEqual(report["usage"]["invalid"], 0)
        self.assertEqual(report["usage"]["calls"], 1710)
        with TemporaryDirectory() as folder:
            altered = Path(folder) / "bad.json"
            content = json.loads(alert_results.OUTPUT.read_text("utf8"))
            row = next(v for v in content["cases"].values()
                       if v["review"] and v["review"]["decision"] == "lower")
            for edit in (dict(challenge="quantity"), dict(witness=None), dict(excerpt="unapproved")):
                previous = row["review"]
                row["review"] = dict(previous, **edit)
                altered.write_text(json.dumps(content), encoding="utf8")
                with self.assertRaises(ValueError):
                    alert_results.verify(altered)
                row["review"] = previous

    def test_audit_contains_every_original_false_positive_once(self):
        base = Path(__file__).resolve().parents[1]
        audit = (base / "docs/research/2026-12-20-alert-review-88.md").read_text("utf8")
        entries = [line.split(" | ")[0][2:] for line in audit.split("## 새로")[0].splitlines()
                   if line.startswith(("| s", "| h"))]
        report = json.loads(alert_results.OUTPUT.read_text("utf8"))
        legacy = alert_results._initial()
        self.assertEqual(entries, [k for k, row in report["cases"].items()
                                   if legacy[k][1] == "U" and row["expected"] == "S"])

    def test_business_examples_distinguish_actual_from_simulated_warnings(self):
        scores = business_alerts.verify()
        with TemporaryDirectory() as folder:
            altered = Path(folder) / "other.json"
            old = json.loads(business_alerts.OUT.read_text("utf8"))
            self.assertNotEqual(old["header"]["code"], business_alerts.header()["code"])
            old["records"][0]["not_in_original"] = 1
            altered.write_text(json.dumps(old), encoding="utf8")
            with self.assertRaises(ValueError):
                business_alerts.verify(altered)
        self.assertEqual(scores["faithful"]["initial_support"], 16)
        self.assertEqual(scores["faithful"]["if_alert_lowered"], 13)
        self.assertEqual(scores["altered"]["initial_alert"], 11)
        self.assertEqual(scores["altered"]["final_alert"], 11)
        self.assertEqual(scores["altered"]["unresolved"], 5)
        self.assertEqual(scores["altered"]["if_alert_lowered"], 0)
