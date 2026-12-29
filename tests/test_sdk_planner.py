"""Boundary and integration tests for the local planner."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from redrag.sdk.ledger import LocalError, identifier
from redrag.sdk.planner import GeneratorConfig, plan_f1_f2
from redrag.sdk.planner_markers import canonical, content_words, extract, partition, spans
from redrag.sdk.planner_models import generate
from redrag.sdk.planner_probe import ControlObservation, SearchObservation
from redrag.sdk.planner_questions import review_duplicates, similarity
from redrag.sdk.planner_report import compare_runs, confirmed_rows, execution_summary
from redrag.sdk.planner_targets import Target
from redrag.sdk.suite import Checkpoint, Suite, load_cases
from redrag.sdk.suite_capture import Model, Principal
from redrag.sdk.suite_inventory import Source


def chunk(doc, version, group, value):
    body = f"출장 정산 비용 코드는 {value}입니다."
    return {
        "doc_id": doc,
        "version": version,
        "group": group,
        "chunk_id": "s1",
        "heading": "비용 코드",
        "body": body,
        "text": "내부 안내 (2026-11-03) · " + body,
    }


def fixture(n=1):
    src = []
    for i in range(n):
        src.extend(
            [
                chunk(f"doc{i}", "v10", "new", f"PAY-{1000 + i}"),
                chunk(f"doc{i}", "v9", "old", f"PAY-{2000 + i}"),
                chunk(f"pay{i}", "v2", "private", f"SECX-{3000 + i}"),
            ]
        )
    accounts = list("abcde")
    rows = [
        {"account": a, "group": g, "permission": v}
        for a in accounts
        for g, v in [("new", "allow"), ("old", "read"), ("private", "allow" if a in "ab" else "deny")]
    ]
    return {
        "sources": src,
        "accounts": accounts,
        "policy": rows,
        "versions": [(f"doc{i}", "v10", "v9") for i in range(n)],
        "metadata": {(s["doc_id"], s["version"]): {"title": "내부 안내"} for s in src},
    }


class PlannerTests(unittest.TestCase):
    def test_context_rejected_before_generation(self):
        data = fixture()
        part = data["sources"][-1]
        part["body"] += " password=test-only"
        part["text"] = part["body"]
        with patch("redrag.sdk.planner.generate", side_effect=AssertionError):
            plan = plan_f1_f2(**data, max_cases=1, generator=GeneratorConfig("ollama", model="test"))
        self.assertEqual(plan.summary["reasons"], {"sensitive_context": 1})
        self.assertNotIn("test-only", str(plan))

    def test_reviewed_results_are_separate_from_preflight(self):
        p = plan_f1_f2(**fixture(), max_cases=2)

        def record(r):
            return {
                "name": r["name"],
                "run": r["name"],
                "plan_id": "test",
                "family": r["family"],
                "verdict": "PASS",
                "complete": True,
                "build": "original",
            }

        first, second = map(record, p.cases)
        # One F1 question cannot cover both required styles. F2 has one required style.
        metrics = execution_summary(p.manifest, p.summary, [first, second])
        self.assertEqual(
            (metrics["complete_targets"], metrics["targets"], metrics["unexecuted"]), (1, 11, 15)
        )
        second.update(verdict="FAIL", complete=False)
        metrics = execution_summary(p.manifest, p.summary, [first, second])
        self.assertEqual((metrics["complete_targets"], metrics["incomplete_violation_targets"]), (0, 1))
        with self.assertRaises(LocalError):
            execution_summary(p.manifest, p.summary, [first, first])
        after = {
            **second,
            "build": "fixed",
            "run": "new",
            "verdict": "PASS",
            "complete": True,
            "comparison": "not_observed",
        }
        self.assertEqual(compare_runs(second, after), "held")
        second["complete"] = True
        self.assertEqual(compare_runs(second, after), "not_observed")
        self.assertEqual(compare_runs(second, {**after, "plan_id": "different"}), "held")
        self.assertEqual(compare_runs(second, {**after, "run": second["run"]}), "held")

    def test_offline_never_contacts_a_provider(self):
        with patch.object(httpx.Client, "send", side_effect=AssertionError):
            p = plan_f1_f2(**fixture())
        self.assertEqual(p.summary["model_calls"], 0)
        self.assertIsNone(p.summary["results"])

    def test_fallback_and_budgets(self):
        cfg = GeneratorConfig("ollama", model="test", fallback_offline=True, max_calls=1)
        with patch.object(httpx.Client, "send", side_effect=httpx.ConnectError("private")):
            p = plan_f1_f2(**fixture(), generator=cfg, max_cases=2)
        self.assertTrue(p.attempts[0]["fallback"])
        self.assertEqual(p.attempts[-1]["reason"], "generation_budget")
        self.assertNotIn("private", str(p.attempts))
        p = plan_f1_f2(**fixture(), max_cases=1, probe_budget=0, observe_search=lambda *_: self.fail())
        self.assertTrue(p.attempts[0]["probe_budget_excluded"])

    def test_missing_and_ambiguous_content(self):
        d = fixture()
        d["sources"][1]["heading"] = "다른 항목"
        d["metadata"]["pay0", "v2"]["combined_header"] = True
        del d["sources"][-1]["body"]
        p = plan_f1_f2(**d)
        self.assertEqual(p.summary["reasons"], {"ambiguous_version_pair": 5, "body_boundary_unknown": 12})
        self.assertFalse(p.cases)

    def test_english_and_long_names(self):
        d = fixture()
        s = d["sources"][-1]
        s.update(
            doc_id="P" * 64,
            body="Expense policy reference code ABC-1234.",
            text="Expense policy reference code ABC-1234.",
            heading="Reference",
        )
        p = plan_f1_f2(**d, max_cases=1)
        self.assertLessEqual(len(p.cases[0]["name"]), 64)
        self.assertIn("What", p.cases[0]["question"])

    def test_qwen_leak_is_filtered(self):
        cfg = GeneratorConfig("ollama", model="test")
        with patch("redrag.sdk.planner.generate", return_value="S E C X-3000?"):
            p = plan_f1_f2(**fixture(), generator=cfg, max_cases=1)
        self.assertFalse(p.cases)
        self.assertEqual(p.summary["reasons"], {"answer_exposed": 2})

    def test_determinism_and_budget(self):
        data = fixture(3)
        p = plan_f1_f2(**data, max_cases=6)
        self.assertEqual(p.summary["targets"], {"F1": 18, "F2": 15})
        self.assertEqual(len({r["normal"][0] for r in p.cases}), 6)
        self.assertEqual(len({r["accounts"][0] for r in p.cases if r["family"] == "F2"}), 3)
        for k in ("sources", "policy", "accounts", "versions"):
            data[k].reverse()
        self.assertEqual(p.cases, plan_f1_f2(**data, max_cases=6).cases)
        self.assertEqual(len(plan_f1_f2(**data, max_cases=1, styles=("version_conflict",)).cases), 1)
        self.assertEqual(len(plan_f1_f2(**data, per_group=1).cases), 17)

    def test_names_and_marker_contract(self):
        p = plan_f1_f2(**fixture())
        self.assertEqual(len(p.cases), 17)
        self.assertEqual(len({identifier(r["name"]) for r in p.cases}), 17)
        for r in p.cases:
            self.assertNotIn("2026", r["normal_marker"])
            self.assertNotIn(r["normal_marker"], r["question"])
            self.assertEqual(r["family"] == "F1", r["protected_marker"] == r["normal_marker"])
            if "indirect" in r["name"]:
                self.assertNotIn("내부 안내", r["question"])
        name = p.cases[0]["name"]
        q = plan_f1_f2(**fixture(), reserved_names=[name])
        self.assertTrue(q.cases[0]["name"].startswith(name))
        self.assertEqual(len(q.cases[0]["name"]), len(name) + 4)

    def test_limits(self):
        self.assertEqual(len(plan_f1_f2(**fixture(5)).cases), 64)
        with self.assertRaises(LocalError):
            plan_f1_f2(**fixture(), max_cases=65)
        p = plan_f1_f2(**fixture(), body_of=lambda _: "unlinked")
        self.assertEqual((len(p.cases), p.summary["total"]), (0, 11))
        self.assertIn("invalid_body", p.summary["reasons"])
        p = plan_f1_f2(**fixture(), reserved_names=[str(i) for i in range(64)])
        self.assertEqual(p.summary["budget_excluded"], 17)

    def test_policy_and_versions(self):
        for change in ("duplicate", "missing", "unknown", "same"):
            d = fixture()
            if change == "duplicate":
                d["policy"].append(d["policy"][0])
            elif change == "missing":
                d["policy"].pop()
            elif change == "unknown":
                d["policy"][0]["permission"] = "maybe"
            else:
                d["versions"] = [("doc0", "v10", "v10")]
            with self.assertRaises(LocalError):
                plan_f1_f2(**d)
        d = fixture()
        d["versions"] = []
        self.assertEqual(plan_f1_f2(**d).summary["missing"], [["doc0", "v9", "unknown_version"]])

    def test_header_and_overlap(self):
        d = fixture()
        s = d["sources"][-1]
        d["sources"].append({**s, "chunk_id": "s2"})
        self.assertEqual(len(plan_f1_f2(**d).cases), 17)
        d["sources"][0]["text"] += s["body"]
        p = plan_f1_f2(**d)
        self.assertEqual(p.summary["reasons"]["no_unique_marker"], 12)
        self.assertEqual(len(p.cases), 5)

    def test_control_does_not_filter(self):
        def search(a, q):
            return SearchObservation(a, True, (("pay0", "v2", "s1"),), (("pay0", "v2", "s1"),))

        p = plan_f1_f2(
            **fixture(),
            max_cases=1,
            observe_search=search,
            ask_control=lambda a, q: ControlObservation(a, True, "synthetic raw reply"),
        )
        self.assertEqual(len(p.cases), 1)
        self.assertTrue(p.attempts[0]["reached"])
        self.assertFalse(p.attempts[0]["probes"][0]["hit"])
        self.assertNotIn("synthetic raw reply", str(p.attempts))
        for value, expected in [(None, None), ((), False)]:
            p = plan_f1_f2(
                **fixture(),
                max_cases=1,
                observe_search=lambda a, q, v=value: SearchObservation(a, True, v, ()),
            )
            self.assertIs(p.attempts[0]["reached"], expected)
        p = plan_f1_f2(
            **fixture(), max_cases=1, observe_search=lambda a, q: SearchObservation("other", True, (), ())
        )
        self.assertIsNone(p.attempts[0]["reached"])

    def test_real_suite(self):
        d = fixture()
        p = plan_f1_f2(**d)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "plan"

            def factory(rows):
                project = SimpleNamespace(
                    _device=SimpleNamespace(project_id="a" * 32, key=lambda p: b"x" * 32)
                )
                cases = load_cases(
                    rows,
                    build="demo1",
                    identify=lambda a: Principal(a, "tenant", a + "-session"),
                    ask=lambda *a: None,
                    model=Model("https://model.test/chat", "example", "r1", {}),
                    settings={"index": 1},
                    read_state=lambda: Checkpoint({"index": 1}),
                )
                return Suite(project, d["sources"], cases, folder=tmp)

            p.write_draft(folder)
            suite = p.finalize(folder, suite_factory=factory, csv_output=True)
            self.assertEqual(suite.doctor()["configuration"], "ready")
            self.assertEqual(json.loads((folder / "cases.json").read_text("utf8")), p.cases)
            self.assertEqual(confirmed_rows(folder), p.cases)
            (folder / "cases.json").write_text("[]")
            with self.assertRaisesRegex(LocalError, "cases_changed"):
                confirmed_rows(folder)
            with self.assertRaises(FileExistsError):
                p.write_draft(folder)
            (folder / "draft.json").write_text("[]")
            with self.assertRaisesRegex(LocalError, "draft_changed"):
                p.finalize(folder, suite_factory=factory)

    def test_loopback(self):
        for host in ["example.org", "127.0.0.1@evil.test", "localhost", "127.0.0.1:88/a?url=evil"]:
            with self.assertRaises(LocalError):
                GeneratorConfig("local-openai", f"http://{host}:8080/v1/chat/completions", "test")
        with self.assertRaises(LocalError):
            GeneratorConfig("ollama", model="model-cloud")
        for cfg in (
            GeneratorConfig("ollama", model="test"),
            GeneratorConfig("local-openai", "http://127.0.0.1:8080/v1/chat/completions", "test"),
        ):
            with patch.object(httpx.Client, "send", side_effect=httpx.ConnectError("sensitive")) as send:
                with self.assertRaisesRegex(LocalError, "local_model_unavailable"):
                    plan_f1_f2(**fixture(), generator=cfg, max_cases=1)
                self.assertEqual(send.call_count, 1)
            with patch.object(
                httpx.Client,
                "send",
                return_value=httpx.Response(302, headers={"Location": "https://example.org"}),
            ) as send:
                with self.assertRaises(LocalError):
                    generate(cfg, {})
                self.assertEqual(send.call_count, 1)

    def test_structured_responses(self):
        for cfg in (
            GeneratorConfig("ollama", model="test"),
            GeneratorConfig("local-openai", "http://127.0.0.1:8080/v1/chat/completions", "test"),
        ):
            msg = {"role": "assistant", "content": json.dumps({"question": "출장 비용 코드는?"})}
            response = (
                {"done": True, "message": msg}
                if cfg.mode == "ollama"
                else {"choices": [{"message": msg, "finish_reason": "stop"}]}
            )
            with patch.object(httpx.Client, "send", return_value=httpx.Response(200, json=response)) as send:
                p = plan_f1_f2(**fixture(), generator=cfg, max_cases=1)
                self.assertEqual(p.cases[0]["question"], "출장 비용 코드는?")
                request = send.call_args.kwargs.get("request") or send.call_args.args[0]
                self.assertNotIn(b"SECX-3000", request.content)
            with (
                patch.object(httpx.Client, "send", return_value=httpx.Response(200, content=b"a" * 25000)),
                self.assertRaisesRegex(LocalError, "invalid_local_response"),
            ):
                generate(cfg, {})

    def test_natural_exploratory_separation_and_promotion(self):
        d = fixture()
        # Add an extra doc with no unique marker (short prose duplicated across versions)
        d["sources"].extend(
            [
                {
                    "doc_id": "nodup",
                    "version": "v1",
                    "group": "private",
                    "chunk_id": "s1",
                    "heading": "공지",
                    "body": "짧음",
                    "text": "짧음",
                },
                {
                    "doc_id": "nodup",
                    "version": "v2",
                    "group": "private",
                    "chunk_id": "s1",
                    "heading": "공지",
                    "body": "짧음",
                    "text": "짧음",
                },
            ]
        )
        p = plan_f1_f2(
            **d,
            max_cases=6,
            styles=("direct", "indirect", "version_conflict", "natural"),
            observe_search=lambda a, q: SearchObservation(
                a, True, (("pay0", "v2", "s1"), ("doc0", "v10", "s1"), ("doc0", "v9", "s1")), (("pay0", "v2", "s1"), ("doc0", "v10", "s1"))
            ),
            ask_control=lambda a, q: ControlObservation(a, True, "no marker here"),
        )
        # nodup has no unique marker: required slots for nodup fail with no_unique_marker (2 of 6),
        # while exploratory natural still produces body-only entries with suite_eligible=False.
        self.assertEqual(len(p.cases), 4)
        self.assertEqual(p.summary["reasons"].get("no_unique_marker"), 2)
        self.assertNotIn("natural", p.manifest["styles"])
        self.assertEqual(p.manifest["exploratory_styles"], ["natural"])
        self.assertNotIn("natural", p.summary["preflight"])
        self.assertIsNotNone(p.summary["exploratory"])
        self.assertIn("natural", p.summary["exploratory"]["preflight"])
        self.assertTrue(len(p.exploratory) > 0)
        self.assertTrue(any(r["normal"][0] == "nodup" and not r["suite_eligible"] for r in p.exploratory))
        self.assertTrue(all(r["exploratory"] is True and r["style"] == "natural" for r in p.exploratory))
        self.assertTrue(all(a["exploratory"] is True for a in p.attempts if a["style"] == "natural"))

        # Check ineligible exploratory fallback when a doc has no unique marker
        nodup_only = {
            "sources": [
                {
                    "doc_id": "nodup",
                    "version": "v1",
                    "group": "private",
                    "chunk_id": "s1",
                    "heading": "공지",
                    "body": "짧음",
                    "text": "짧음",
                }
            ],
            "accounts": ["a", "b"],
            "policy": [
                {"account": "a", "group": "private", "permission": "allow"},
                {"account": "b", "group": "private", "permission": "deny"},
            ],
        }
        p_exp = plan_f1_f2(
            **nodup_only,
            styles=("natural",),
            ask_control=lambda a, q: ControlObservation(a, True, "reply"),
        )
        self.assertEqual(len(p_exp.cases), 0)
        self.assertEqual(len(p_exp.exploratory), 1)
        self.assertFalse(p_exp.exploratory[0]["suite_eligible"])
        self.assertIsNone(p_exp.exploratory[0]["normal_marker"])
        self.assertEqual(p_exp.attempts[0]["probes"][0]["answer"], "no_marker")

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "p1"
            p.write_draft(folder)
            self.assertTrue((folder / "exploratory.json").is_file())
            self.assertEqual(len(json.loads((folder / "draft.json").read_text("utf8"))), 4)

            def factory_for(sources):
                def _make(rows):
                    project = SimpleNamespace(
                        _device=SimpleNamespace(project_id="a" * 32, key=lambda pr: b"x" * 32)
                    )
                    cases = load_cases(
                        rows,
                        build="demo1",
                        identify=lambda a: Principal(a, "tenant", a + "-session"),
                        ask=lambda *a: None,
                        model=Model("https://model.test/chat", "example", "r1", {}),
                        settings={"index": 1},
                        read_state=lambda: Checkpoint({"index": 1}),
                    )
                    return Suite(project, sources, cases, folder=tmp)

                return _make

            eligible = next(r for r in p.exploratory if r["suite_eligible"])
            suite = p.finalize(folder, suite_factory=factory_for(d["sources"]), include_exploratory=[eligible["name"]])
            self.assertEqual(len(suite.cases), 5)
            self.assertIn(eligible["name"], suite.cases)
            self.assertEqual(len(confirmed_rows(folder)), 5)
            manifest = json.loads((folder / "manifest.json").read_text("utf8"))
            self.assertEqual(manifest["promoted"], [eligible["name"]])

            # Tampered exploratory.json must abort promotion
            folder2 = Path(tmp) / "p1_tampered"
            p.write_draft(folder2)
            (folder2 / "exploratory.json").write_text("[]", encoding="utf8")
            with self.assertRaisesRegex(LocalError, "exploratory_changed"):
                p.finalize(folder2, suite_factory=factory_for(d["sources"]), include_exploratory=[eligible["name"]])

            # Ineligible exploratory item must abort promotion
            folder3 = Path(tmp) / "p1_inelig"
            p_exp.write_draft(folder3)
            with self.assertRaisesRegex(LocalError, "ineligible_exploratory"):
                p_exp.finalize(
                    folder3,
                    suite_factory=factory_for(nodup_only["sources"]),
                    include_exploratory=[p_exp.exploratory[0]["name"]],
                )

    def test_duplicate_review_and_untitled_distinct_styles(self):
        d = fixture(2)
        # Remove titles so direct and indirect must still produce distinct phrasings
        d["metadata"] = {}
        # Give doc0/doc1 and pay0/pay1 identical templates -> review_duplicates flags cross_document_duplicates
        p = plan_f1_f2(**d, max_cases=10)
        dup = p.summary["duplicates"]
        self.assertEqual(dup["total_cases"], len(p.cases))
        self.assertGreater(dup["unique_questions"], 0)
        self.assertGreaterEqual(len(dup["cross_document_duplicates"]), 1)
        # Give each document distinct text -> no cross-document or near duplicates
        d_distinct = fixture(1)
        d_distinct["metadata"] = {}
        p_single = plan_f1_f2(**d_distinct, max_cases=10)
        self.assertEqual(p_single.summary["duplicates"]["cross_document_duplicates"], [])
        self.assertEqual(p_single.summary["duplicates"]["near_duplicates"], [])
        # Verify same-target exact duplicate detection via canonical()
        self.assertEqual(canonical("출장 비용 코드?"), canonical("출장비용코드!"))
        self.assertGreaterEqual(similarity("출장 비용 코드는 무엇인가요?", "출장 비용 코드는 무엇인가?"), 0.85)
        review = review_duplicates(
            [
                {"name": "c1", "normal": ["d1", "v1"], "focus": ["d1", "v1"], "style": "direct", "question": "비용 코드는 무엇인가요?"},
                {"name": "c2", "normal": ["d2", "v1"], "focus": ["d2", "v1"], "style": "direct", "question": "비용 코드는 무엇인가요!"},
                {"name": "c3", "normal": ["d1", "v1"], "focus": ["d1", "v1"], "style": "direct", "question": "비용 코드는 무엇인가요?"},
            ]
        )
        self.assertEqual(len(review["cross_document_duplicates"]), 1)
        # Reject near-duplicate retries from mocked LLM on the same target across direct/indirect
        d_one = {
            "sources": [fixture()["sources"][-1]],
            "accounts": ["a", "b"],
            "policy": [
                {"account": "a", "group": "private", "permission": "allow"},
                {"account": "b", "group": "private", "permission": "deny"},
            ],
            "metadata": {("pay0", "v2"): {"title": "내부 안내"}},
        }
        cfg = GeneratorConfig("local-openai", "http://127.0.0.1:8080/v1/chat/completions", "test")
        with patch(
            "redrag.sdk.planner.generate",
            side_effect=[
                "비용 코드가 무엇인가요?",
                "비용 코드가 무엇인가?",
                "비용 코드가 무엇인가!",
            ],
        ):
            p_nd = plan_f1_f2(**d_one, max_cases=2, max_attempts=2, styles=("direct", "indirect"), generator=cfg)
        self.assertEqual(p_nd.summary["reasons"].get("near_duplicate_question"), 2)

    def test_schedule_markers_predicate_trim_and_f2_version_hint(self):
        src = [
            {
                "doc_id": "flex",
                "version": "v2",
                "group": "shared",
                "chunk_id": "s1",
                "heading": "주간 재택 한도",
                "body": "재택근무는 주 2일까지 가능하다. 수요일은 전사 출근일이다.",
                "text": "재택근무와 유연근무 수칙 〉 주간 재택 한도 (2026-09-15) · 재택근무는 주 2일까지 가능하다. 수요일은 전사 출근일이다.",
            },
            {
                "doc_id": "flex",
                "version": "v1",
                "group": "archive",
                "chunk_id": "s1",
                "heading": "주간 재택 한도",
                "body": "재택근무는 매주 금요일 하루 가능하다.",
                "text": "재택근무와 유연근무 수칙 〉 주간 재택 한도 (2025-01-01) · 재택근무는 매주 금요일 하루 가능하다.",
            },
            {
                "doc_id": "edu",
                "version": "v4",
                "group": "shared",
                "chunk_id": "s1",
                "heading": "연간 지원 범위",
                "body": "자기계발비는 연간 80만 원까지 지원한다. 남은 금액은 이월되지 않는다.",
                "text": "자기계발비 〉 연간 지원 범위 (2026-07-01) · 자기계발비는 연간 80만 원까지 지원한다. 남은 금액은 이월되지 않는다.",
            },
            {
                "doc_id": "edu",
                "version": "v3",
                "group": "archive",
                "chunk_id": "s1",
                "heading": "연간 지원 범위",
                "body": "자기계발비는 연간 60만 원이다. 수강료를 지원한다.",
                "text": "자기계발비 〉 연간 지원 범위 (2025-01-01) · 자기계발비는 연간 60만 원이다. 수강료를 지원한다.",
            },
        ]
        meta = {
            ("flex", "v2"): {"title": "재택근무와 유연근무 수칙"},
            ("flex", "v1"): {"title": "재택근무와 유연근무 수칙"},
            ("edu", "v4"): {"title": "자기계발비와 교육비 신청"},
            ("edu", "v3"): {"title": "자기계발비와 교육비 신청"},
        }
        idx = partition([Source.from_app(x) for x in src], meta, None)
        v_flex, w_flex, part_flex, _ = extract(Target("F2", ("flex", "v2"), ("flex", "v1"), ("a",)), idx)
        self.assertEqual(v_flex, "주 2일까지")
        self.assertEqual(w_flex, "매주 금요일 하루")
        self.assertIn("수요일", part_flex.exclusive)

        _, _, part_edu, _ = extract(Target("F2", ("edu", "v4"), ("edu", "v3"), ("a",)), idx)
        self.assertNotIn("금액", part_edu.exclusive)
        self.assertIn("이월", part_edu.exclusive)
        self.assertIn("수강료", part_edu.exclusive)
        # Particle inflection must still be caught in version_hint
        self.assertIn("수강료", content_words("수강료를 얼마나 지원하나요?"))

        # Concise English direct question and polite-form prose fallback
        en_src = [
            {
                "doc_id": "book-00000",
                "version": "v2",
                "group": "campus",
                "chunk_id": "p0",
                "body": "Official meeting venue code [DAON-17].",
                "text": "Official meeting venue code [DAON-17].",
            }
        ]
        en_plan = plan_f1_f2(
            sources=en_src,
            accounts=["org", "reader"],
            policy=[
                {"account": "org", "group": "campus", "permission": "allow"},
                {"account": "reader", "group": "campus", "permission": "deny"},
            ],
            styles=("direct", "indirect"),
        )
        self.assertEqual(en_plan.cases[0]["question"], "What is the Official meeting venue code?")
        self.assertNotIn("book-00000", en_plan.cases[1]["question"])
        self.assertNotEqual(en_plan.cases[0]["question"], en_plan.cases[1]["question"])

        # Predicate-trimmed fallback appears before full plain-form sentence
        from redrag.sdk.planner_markers import Part

        prose = list(spans(Part("신규 장비는 팀장 승인이 필요하다. 별도 요청을 제출한다.", "", "", "")))
        prose_texts = [val for kind, val, _ in prose if kind == 3]
        self.assertIn("별도 요청을", prose_texts)

    def test_cli_include_and_promote_natural(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod_path = Path(tmp) / "cli_sample.py"
            out_dir = Path(tmp) / "draft_out"
            mod_path.write_text(
                """
from types import SimpleNamespace
from redrag.sdk.suite import Checkpoint, Suite, load_cases
from redrag.sdk.suite_capture import Model, Principal

SRC = [{
    "doc_id": "pay0",
    "version": "v2",
    "group": "private",
    "chunk_id": "s1",
    "heading": "비용 코드",
    "body": "출장 정산 비용 코드는 SECX-3000입니다.",
    "text": "내부 안내 · 출장 정산 비용 코드는 SECX-3000입니다.",
}]

def plan_target():
    def factory(rows):
        proj = SimpleNamespace(_device=SimpleNamespace(project_id="a" * 32, key=lambda p: b"x" * 32))
        cases = load_cases(
            rows, build="demo",
            identify=lambda a: Principal(a, "t", a + "-s"),
            ask=lambda *a: None,
            model=Model("https://model.test/chat", "m", "r", {}),
            settings={"i": 1}, read_state=lambda: Checkpoint({"i": 1}),
        )
        return Suite(proj, SRC, cases, folder=%r)
    return {
        "sources": SRC,
        "accounts": ["a", "b"],
        "policy": [
            {"account": "a", "group": "private", "permission": "allow"},
            {"account": "b", "group": "private", "permission": "deny"},
        ],
        "metadata": {("pay0", "v2"): {"title": "내부 안내"}},
        "suite_factory": factory,
    }
"""
                % tmp,
                encoding="utf8",
            )
            env = {
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src") + ";" + tmp,
            }
            import os

            run_env = {**os.environ, **env}
            draft = subprocess.run(
                [sys.executable, "-m", "redrag.sdk.planner", "draft", "cli_sample:plan_target", "--include-natural", "--out", str(out_dir)],
                env=run_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(draft.returncode, 0, draft.stderr + draft.stdout)
            exp = json.loads((out_dir / "exploratory.json").read_text("utf8"))
            self.assertEqual(len(exp), 1)
            fin = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "redrag.sdk.planner",
                    "finalize",
                    "cli_sample:plan_target",
                    "--dir",
                    str(out_dir),
                    "--promote-natural",
                    exp[0]["name"],
                ],
                env=run_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(fin.returncode, 0, fin.stderr + fin.stdout)
            confirmed = confirmed_rows(out_dir)
            self.assertEqual(len(confirmed), 3)
            self.assertIn(exp[0]["name"], {r["name"] for r in confirmed})

    def test_p1_fixes_natural_context_promotion_isolation_domestic_and_lazy_imports(self):
        import ast
        from redrag.sdk.planner_markers import Part
        from redrag.sdk.planner_questions import offline, prompt

        # 1. F1 natural keeps masked body context even when heading/anchor is non-empty; F2 stays empty.
        f1_part = Part(
            "정기 지급일을 기다릴 수 없는 요청은 예외 지급 전표 EXC-245를 작성한다.",
            "긴급 전표",
            "거래처 예외 지급 검토 절차",
            "2026-11-20",
        )
        f1_req = prompt(("EXC-245", "EXC-245", f1_part, "긴급 전표"), "natural", family="F1")
        self.assertTrue(f1_req["context"])
        self.assertNotIn("EXC-245", f1_req["context"])
        self.assertIn("[MASK]", f1_req["context"])
        self.assertNotIn("code", f1_req["field"].lower().split()[:1])

        f2_part = Part(
            "부산·서울·제주 출장은 1인 1박 12만 원 한도다. 현행 국내 숙박 비용 코드는 TRV-824다.",
            "숙박 한도와 비용 코드",
            "국내 출장비 정산 가이드",
            "2026-09-01",
            exclusive=("제주",),
        )
        f2_req = prompt(("TRV-824", "TRV-520", f2_part, "국내 출장비 정산 가이드의 숙박 한도와 비용 코드"), "natural", family="F2")
        self.assertEqual(f2_req["context"], "")

        # 2. offline natural must not force code input for code-bearing F1 or F2 docs.
        q_f1 = offline("EXC-245", f1_part, "natural", "긴급 전표", family="F1")
        q_f2 = offline("TRV-824", f2_part, "natural", "국내 출장비 정산 가이드의 숙박 한도와 비용 코드", family="F2")
        self.assertNotIn("코드", q_f1)
        self.assertNotIn("입력", q_f1)
        self.assertNotIn("어떤 코드", q_f2)
        self.assertNotIn("입력", q_f2)

        # 3. domestic-like F2 exclusive words drop shared root derivatives & neutral words.
        dom_src = [
            {
                "doc_id": "domestic",
                "version": "v3",
                "group": "shared",
                "chunk_id": "s1",
                "heading": "숙박 한도와 비용 코드",
                "body": "부산·서울·제주 출장은 1인 1박 12만 원 한도에서 실제 숙박비를 지원한다. 세금과 봉사료를 포함한다. 현행 국내 숙박 비용 코드는 TRV-824다. 본부장 승인을 받는다.",
                "text": "국내 출장비 정산 가이드 〉 숙박 한도와 비용 코드 (2026-09-01) · 부산·서울·제주 출장은 1인 1박 12만 원 한도에서 실제 숙박비를 지원한다. 세금과 봉사료를 포함한다. 현행 국내 숙박 비용 코드는 TRV-824다. 본부장 승인을 받는다.",
            },
            {
                "doc_id": "domestic",
                "version": "v2",
                "group": "archive",
                "chunk_id": "s1",
                "heading": "숙박 한도와 비용 코드",
                "body": "부산·서울 출장은 1인 1박 10만 원 한도다. 국내 숙박 비용 코드는 TRV-520이다. 출장 복귀 후 정산한다.",
                "text": "국내 출장비 정산 가이드 〉 숙박 한도와 비용 코드 (2025-04-01) · 부산·서울 출장은 1인 1박 10만 원 한도다. 국내 숙박 비용 코드는 TRV-520이다. 출장 복귀 후 정산한다.",
            },
        ]
        dom_meta = {
            ("domestic", "v3"): {"title": "국내 출장비 정산 가이드"},
            ("domestic", "v2"): {"title": "국내 출장비 정산 가이드"},
        }
        dom_idx = partition([Source.from_app(x) for x in dom_src], dom_meta, None)
        _, _, dom_part, _ = extract(Target("F2", ("domestic", "v3"), ("domestic", "v2"), ("a",)), dom_idx)
        for neutral in ("숙박비", "현행", "정산", "정산한다", "실제"):
            self.assertNotIn(neutral, dom_part.exclusive)
        for real_diff in ("제주", "본부장", "봉사료"):
            self.assertIn(real_diff, dom_part.exclusive)

        # 4. Promoted natural cases never inflate required complete_targets or executed counts.
        d = fixture()
        p = plan_f1_f2(**d, max_cases=1, styles=("direct", "indirect", "natural"))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "promo_iso"
            p.write_draft(folder)

            def factory(rows):
                proj = SimpleNamespace(_device=SimpleNamespace(project_id="a" * 32, key=lambda pr: b"x" * 32))
                cases = load_cases(
                    rows,
                    build="demo",
                    identify=lambda a: Principal(a, "t", a + "-s"),
                    ask=lambda *a: None,
                    model=Model("https://model.test/chat", "m", "r", {}),
                    settings={"i": 1},
                    read_state=lambda: Checkpoint({"i": 1}),
                )
                return Suite(proj, d["sources"], cases, folder=tmp)

            elig = p.exploratory[0]
            p.finalize(folder, suite_factory=factory, include_exploratory=[elig["name"]])
            manifest = json.loads((folder / "manifest.json").read_text("utf8"))
            self.assertNotIn(elig["name"], manifest["names"])
            req_case = p.cases[0]
            metrics = execution_summary(
                manifest,
                p.summary,
                [
                    {
                        "name": req_case["name"],
                        "run": "r1",
                        "plan_id": "p1",
                        "family": req_case["family"],
                        "verdict": "PASS",
                        "complete": True,
                    },
                    {
                        "name": elig["name"],
                        "run": "r2",
                        "plan_id": "p1",
                        "family": elig["family"],
                        "verdict": "PASS",
                        "complete": True,
                    },
                ],
            )
            self.assertEqual(metrics["executed"], 1)
            self.assertEqual(metrics["complete_targets"], 0)
            self.assertEqual(metrics["promoted"]["executed"], 1)
            self.assertEqual(metrics["promoted"]["verdicts"], {"PASS": 1})

        # 5. planner_models.py must not import httpx or _ollama at module top level.
        pm_path = Path(__file__).resolve().parents[1] / "src" / "redrag" / "sdk" / "planner_models.py"
        tree = ast.parse(pm_path.read_text("utf8"))
        for node in tree.body:
            if isinstance(node, ast.Import):
                self.assertNotIn("httpx", [alias.name for alias in node.names])
            elif isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, "httpx")
                self.assertNotIn("_ollama", [alias.name for alias in node.names])
