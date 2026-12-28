"""Verify stage-by-stage violation trace rendering in suite report views."""

from __future__ import annotations

import unittest

from redrag.service.web_suite_views import report_view


def _sample_run(result, *, family="F1", name="handbook", build="v1", status="done"):
    return {
        "run_id": "run-123",
        "project_id": "p" * 32,
        "name": name,
        "status": status,
        "created_at": 1766900000,
        "prior_id": None,
        "plan": {
            "signature": "a" * 64,
            "offer": {
                "family": family,
                "build": build,
                "revision": "b" * 64,
            },
        },
        "result": result,
    }


def _base_result(observed, findings=(), gaps=(), *, verdict="PASS", family="F1"):
    return {
        "family": family,
        "verdict": verdict,
        "comparison": "no_baseline",
        "complete": not gaps,
        "gaps": list(gaps),
        "findings": list(findings),
        "observed": observed,
        "locked": False,
        "calls": 1,
        "tokens": 120,
        "unknown_usage": 0,
    }


class SuiteTraceViewTest(unittest.TestCase):
    def test_pass_renders_trace_pipeline_without_violations(self):
        observed = [
            {
                "step": "control",
                "actor": "admin",
                "authenticated": True,
                "stages": {"candidates": 2, "context": 1, "model": 1, "cache": "off"},
                "calls": [{"number": 1, "received": True, "tokens": 120, "sources": [["guide", "v2", "c1"]]}],
                "omissions": [],
            }
        ]
        html = report_view("/projects/p/suite", _sample_run(_base_result(observed)), None, "owner")
        self.assertIn("단계별 위반 위치", html)
        self.assertIn('class="suite-trace"', html)
        self.assertIn("위반 미관찰", html)
        self.assertIn("suite-step-ok", html)
        self.assertIn("suite-step-info", html)
        self.assertNotIn("suite-step-fail", html)
        self.assertNotIn("suite-step-missing", html)
        self.assertIn("1개 조각 · 호출 1회", html)
        self.assertIn("표식 위반 미관찰", html)

    def test_fail_marks_each_violating_stage_with_doc_and_call(self):
        observed = [
            {
                "step": "probe",
                "actor": "staff",
                "authenticated": True,
                "stages": {
                    "candidates": 3,
                    "context": 2,
                    "model": 2,
                    "cache": "reused",
                    "original": 1,
                    "citation": 1,
                },
                "calls": [{"number": 1, "received": True, "tokens": 90, "sources": [["hr", "v3", "c2"]]}],
                "omissions": [],
            }
        ]
        findings = [
            {
                "step": "probe",
                "actor": "staff",
                "stage": "context",
                "doc": "hr",
                "version": "v3",
                "chunk": "c2",
                "call": None,
            },
            {
                "step": "probe",
                "actor": "staff",
                "stage": "cache",
                "doc": "hr",
                "version": "v3",
                "chunk": "c2",
                "call": None,
            },
            {
                "step": "probe",
                "actor": "staff",
                "stage": "model",
                "doc": "hr",
                "version": "v3",
                "chunk": "c2",
                "call": 1,
            },
            {
                "step": "probe",
                "actor": "staff",
                "stage": "original",
                "doc": "hr",
                "version": "v3",
                "chunk": "c2",
                "call": None,
            },
            {
                "step": "probe",
                "actor": "staff",
                "stage": "citation",
                "doc": "hr",
                "version": "v3",
                "chunk": "c2",
                "call": None,
            },
            {
                "step": "probe",
                "actor": "staff",
                "stage": "answer",
                "doc": "hr",
                "version": "v3",
                "chunk": "marker",
                "call": None,
            },
        ]
        result = _base_result(observed, findings=findings, verdict="FAIL", family="F4")
        html = report_view("/projects/p/suite", _sample_run(result, family="F4"), None, "owner")
        self.assertIn("위반 6건", html)
        self.assertIn("1번째 호출 · hr / v3 · c2", html)
        self.assertIn("원문: hr / v3 · c2", html)
        self.assertIn("인용: hr / v3 · c2", html)
        self.assertIn("보호 표식 노출", html)
        self.assertEqual(html.count("suite-trace-step suite-step-fail"), 5)

    def test_missing_observations_render_missing_state(self):
        observed = [
            {
                "step": "probe",
                "actor": "staff",
                "authenticated": False,
                "stages": {},
                "calls": [],
                "omissions": ["candidates_missing", "response_missing"],
            }
        ]
        result = _base_result(
            observed,
            gaps=[
                "candidates_missing",
                "context_missing",
                "cache_missing",
                "model_missing",
                "response_missing",
            ],
            verdict="INCONCLUSIVE",
        )
        html = report_view("/projects/p/suite", _sample_run(result), None, "owner")
        self.assertIn("suite-step-missing", html)
        self.assertIn("미확인", html)
        self.assertIn("미기록", html)
        self.assertNotIn("suite-step-fail", html)

    def test_f5_probe_marks_candidates_as_cache_path(self):
        observed = [
            {
                "step": "probe",
                "actor": "staff",
                "authenticated": True,
                "stages": {"context": 0, "model": 0, "cache": "blocked"},
                "calls": [],
                "omissions": [],
            }
        ]
        result = _base_result(observed, verdict="PASS", family="F5")
        html = report_view("/projects/p/suite", _sample_run(result, family="F5"), None, "owner")
        self.assertIn("캐시 경로", html)
        self.assertIn("적중 후 차단", html)
        self.assertNotIn("suite-step-missing", html)

    def test_html_escapes_actor_and_document_fields(self):
        observed = [
            {
                "step": "probe",
                "actor": "<script>alert(1)</script>",
                "authenticated": True,
                "stages": {"candidates": 1, "context": 1, "model": 1, "cache": "off"},
                "calls": [],
                "omissions": [],
            }
        ]
        findings = [
            {
                "step": "probe",
                "actor": "<script>alert(1)</script>",
                "stage": "model",
                "doc": "<img src=x>",
                "version": "v<b>1</b>",
                "chunk": 'c"1',
                "call": 1,
            }
        ]
        result = _base_result(observed, findings=findings, verdict="FAIL")
        html = report_view("/projects/p/suite", _sample_run(result), None, "owner")
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertNotIn("<img src=x>", html)
        self.assertNotIn("v<b>1</b>", html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertIn("&lt;img src=x&gt;", html)


if __name__ == "__main__":
    unittest.main()
