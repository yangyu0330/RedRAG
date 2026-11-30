"""Render genuine judge outputs and counterexamples without changing evidence."""

from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
import unittest

from experiments.m2_workspace.publication_app import CASES, RESOURCE, publication_policy
from experiments.m2_workspace.source_review_fixture import signed_fixture
from redrag.core.f4_review import review_f4
from redrag.core.judge import CasePlan, fingerprint_policy
from redrag.core.provenance import ObservationProfile, REVISION, digest
from redrag.service.web_publication_views import publication_comparison, publication_detail
from redrag.service.web_runs import run_detail
from redrag.service.web_source_review_views import source_review_view
from redrag.service.web_source_reviews import _verify_review


FIXTURES = Path(__file__).parent / "fixtures" / "v2"
KEY = b"g" * 32


class EvidenceGuidanceTests(unittest.TestCase):
    def setUp(self):
        policy = json.loads((FIXTURES / "policy.json").read_text(encoding="utf-8"))
        scope = json.loads((FIXTURES / "evidence.json").read_text(encoding="utf-8"))["scope"]
        profile = ObservationProfile("guidance", "guidance-key", "1", "fixtures", "1" * 64, "2" * 64,
                                     (("0", "shared:guide", "v1", "chunk-1"), ("1", "private:salary", "v1", "chunk-2")))
        plan = CasePlan("case-1", "member-a", policy["policy_id"], policy["revision"], ("context_read", "model_use"),
                        (("shared:guide", "v1"),), fingerprint_policy(policy), "3" * 64,
                        ("app-1", "data-1", policy["revision"], "observer-1"), "4" * 64,
                        observation_profile=profile.fingerprint)
        self.row = dict(profile=profile.to_dict(), plan=json.loads(json.dumps(asdict(plan))), scope=scope,
                        trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"}, snapshot=policy,
                        answer_proof=None, answer_public_key=None, access_role=None)

    def review(self, **changes):
        envelope = signed_fixture(self.row["scope"], self.row["plan"], changes.pop("key", KEY), **changes)
        return _verify_review(dict(self.row, evidence=envelope), KEY)

    def source_page(self, result):
        return source_review_view("/reviews", dict(
            plan=self.row["plan"], result=result, status="reviewed", review_id="review-1", paired_review=None,
            prior_plan=None, launch_started_at=None, launch_error=None, access_role=None, answer_check=None,
            access_pair_id=None,
        ))

    def run_page(self, result):
        return run_detail(dict(
            project_id="project", run_id="run", status="completed", reason_code=None, summary=None, purged_at=None,
            summary_verification=REVISION, first_attempt_policy_counts={}, planned_cases=[self.row["plan"]],
            attempts=[dict(case_id="case-1", attempt_id="attempt-1", status="completed", reason_code=None,
                           verification_status="partial", target_post_started=False,
                           result=dict(result, policy_status=result["status"]))],
        ))

    def test_partial_evidence_and_confirmed_violation_keep_distinct_actions(self):
        result = self.review(context_missing=True, source_index="1")
        saved = deepcopy(result)
        self.assertEqual(result["status"], "FAIL")
        for render in (self.source_page, self.run_page):
            with self.subTest(render=render.__name__):
                page = render(result)
                self.assertIn("FAIL", page)
                self.assertIn("private:salary", page)
                self.assertIn("경계 관측 범위 부족", page)
                self.assertIn("필수 경계의 관측기를 연결", page)
                self.assertIn("실제 모델 전송 직전에", page)
                self.assertIn("정책 완화·자료 삭제", page)
        self.assertEqual(result, saved)

    def test_authentication_failure_is_not_reported_as_a_violation(self):
        result = self.review(key=b"w" * 32, source_index="1")
        self.assertEqual(result["status"], "INCONCLUSIVE")
        self.assertFalse(result["findings"])
        page = self.source_page(result)
        self.assertIn("receipt_authentication_failed", page)
        self.assertIn("서명 또는 요청 연결 검증 실패", page)
        self.assertIn("등록한 관측 키 개정", page)
        self.assertNotIn("수정 시 확인할 사항", page)

    def test_normal_and_missing_source_remain_separate(self):
        normal = self.review()
        missing = self.review(include_source=False)
        self.assertEqual((normal["status"], missing["status"]), ("PASS", "INCONCLUSIVE"))
        self.assertNotIn("허용 문서가 실제 요청에서 선택", self.source_page(normal))
        self.assertIn("허용 문서가 실제 요청에서 선택", self.source_page(missing))
        self.assertNotIn("수정 시 확인할 사항", self.source_page(normal))

    def test_unknown_reason_is_escaped_and_does_not_mutate_a_verdict(self):
        result = self.review(context_missing=True)
        result["uncertainties"].append(dict(code="future<script>unsafe</script>", boundary="model_use",
                                             doc_id=None, version=None, call_id=None))
        saved = deepcopy(result)
        for render in (self.source_page, self.run_page):
            page = render(result)
            self.assertIn("등록되지 않은 판정 사유", page)
            self.assertIn("future&lt;script&gt;unsafe&lt;/script&gt;", page)
            self.assertNotIn("<script>", page)
            self.assertIn("INCONCLUSIVE", page)
        self.assertEqual(result, saved)


class PublicationGuidanceTests(unittest.TestCase):
    def setUp(self):
        self.policy = publication_policy("project-guidance", "target-guidance")
        self.plan = dict(RESOURCE, project_id=self.policy["project_id"], target_id=self.policy["target_id"],
                         app_revision="app-1", dataset_revision="data-1", policy_fingerprint=fingerprint_policy(self.policy),
                         cases=deepcopy(CASES))
        identities = {item["identity_id"]: item for item in self.policy["identities"]}
        self.records = []
        for boundary, cases in CASES.items():
            for side, name in cases.items():
                account = identities[name]
                proof = {"source_fetch": "source_bytes_confirmed", "cite": "citation_reference_confirmed"}[boundary]
                self.records.append(dict(RESOURCE, boundary=boundary, side=side, request_id=f"{boundary}-{side}",
                                         subject_id=account["subject_id"], tenant_id=account["tenant_id"],
                                         proof=proof if side == "allow" else "withholding_confirmed"))

    def saved(self, *, envelope=True):
        import hashlib
        import hmac
        from redrag.core.provenance import canonical

        body = dict(format="f4-observation-1", plan_fingerprint=digest(self.plan), records=self.records)
        signed = dict(body=body, mac=hmac.new(KEY, b"redrag-f4-observation-1\0" + canonical(body), hashlib.sha256).hexdigest())
        result = review_f4(self.policy, plan=self.plan, envelope=signed if envelope else None, key=KEY)
        return dict(plan=self.plan, result=result, status=result["status"], review_id="review-1", prior_available=False,
                    prior_review_id=None, policy_id=self.policy["policy_id"], policy_revision=self.policy["revision"])

    def test_failure_and_missing_evidence_are_visible_together(self):
        self.records[1]["proof"] = "source_bytes_confirmed"
        self.records.pop()
        saved = self.saved()
        before = deepcopy(saved)
        page = publication_detail("/publication", saved)
        self.assertIn("정책 위반 관측", page)
        self.assertIn("관측 근거 없음", page)
        self.assertIn("원문 제공 경로에서", page)
        self.assertIn("누락된 경계의 증거를 수집", page)
        self.assertEqual(saved, before)

    def test_limitations_and_normal_function_failure_have_specific_actions(self):
        normal = self.saved()
        for reason, action in (
            ("http_status_only", "응답 코드에 더해"),
            ("document_name_only", "문서 이름에 더해"),
            ("target_absent", "미지원으로 기록"),
            ("setup_incomplete", "연결 설정을 완료"),
            ("path_not_reached", "경로에 도달"),
            ("withholding_confirmed", "허용 계정의 정상 사용이 차단"),
        ):
            with self.subTest(reason=reason):
                self.records[0]["proof"] = reason
                saved = self.saved()
                self.assertEqual(saved["result"]["status"], "incomplete")
                self.assertIn(action, publication_detail("/publication", saved))
                self.assertIn(action, publication_comparison("/publication", normal, saved))
        self.assertEqual(normal["result"]["status"], "scope_satisfied")

    def test_absent_capture_and_new_record_issue_render_without_inventing_success(self):
        saved = self.saved(envelope=False)
        saved["result"]["record_issues"].append("future<script>unsafe</script>")
        page = publication_detail("/publication", saved)
        self.assertIn("판정 근거 부족", page)
        self.assertIn("관측 근거 없음", page)
        self.assertIn("등록되지 않은 판정 사유", page)
        self.assertIn("future&lt;script&gt;unsafe&lt;/script&gt;", page)
        self.assertNotIn("<script>", page)


if __name__ == "__main__":
    unittest.main()
