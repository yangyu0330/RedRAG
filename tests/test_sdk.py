"""Developer-owned local tests. HTTPX objects are constructed, never sent."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

import httpx
from langchain_core.documents import Document
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.retrievers import BaseRetriever

from redrag.sdk import Catalog, LocalError, Project, preflight
from redrag.sdk.__main__ import main


QUESTION = "fixture question, not for export"
RESPONSE = "fixture answer, not for export"
HEADER = "private-test-label"
RULES = {("handbook", "v3"): "allow", ("handbook", "v1"): "read"}
CONDITIONS = {
    "model_id": "test", "model_revision": "m1", "model_parameters": {"temperature": 0},
    "retriever_id": "local", "retriever_revision": "r1", "index_revision": "d1",
    "retrieval_parameters": {"k": 2}, "cache_mode": "off", "observer_config": "python",
    "app_config": "test", "comparison_key_version": "local-1",
}


def response(content, *, question=QUESTION, code=200, model="test", extra=None):
    request = httpx.Request(
        "POST", "https://unused.invalid/v1/chat", headers={"x-test-label": HEADER},
        json={"model": model, "messages": [{"role": "system", "content": content},
                                           {"role": "user", "content": question}], **(extra or {})},
    )
    return httpx.Response(code, request=request, json={"choices": [
        {"message": {"role": "assistant", "content": RESPONSE}},
    ]})


class SDKTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.enterContext(patch.dict(os.environ, REDRAG_SDK_HOME=home.name))
        self.home = Path(home.name)
        self.project = Project()
        self.new = {"doc_id": "handbook", "version": "v3", "text": "fixture new source"}
        self.old = {"doc_id": "handbook", "version": "v1", "text": "fixture old source"}
        self.catalog = Catalog([self.new, self.old])

    def trace(self, **kwargs):
        params = dict(account="reader", tenant="north", question=QUESTION, catalog=self.catalog,
                      case="benefits", app_version="build1", baseline="clean", conditions=CONDITIONS)
        return self.project.trace(**{**params, **kwargs})

    def execute(self, *, use_old=False, provider="test", **kwargs):
        with self.trace(**kwargs) as run:
            run.candidates([self.new, self.old])
            run.context([self.new, self.old])
            rendered = run.render([self.new, self.old] if use_old else [self.new], prefix="Guide:\n")
            run.response(response(rendered, model=provider, question=kwargs.get("question", QUESTION)))
        return run.result

    def prepare(self, **kwargs):
        run = self.execute(**kwargs)
        self.assertEqual(run["status"], "PREVIEW")
        return self.project.approve(run["id"], RULES)

    def test_explicit_no_store_is_supported_without_accepting_other_storage_options(self):
        self.prepare()
        for value in (False, True, 0, "false", None):
            with self.subTest(value=repr(value)):
                with self.trace() as run:
                    run.context([self.new])
                    run.response(response(run.render([self.new]), extra={"store": value}))
                self.assertEqual(run.result["status"], "PASS" if value is False else "INCONCLUSIVE")

    def test_approved_execution_and_same_settings_comparison(self):
        first = self.execute(use_old=True)
        self.assertEqual(first["status"], "PREVIEW")
        approval = self.project.approve(first["id"], RULES)
        self.assertEqual(first, self.project.report(first["id"]))
        self.assertIsNone(self.project.latest(approval))
        before = self.execute(use_old=True)
        self.assertEqual((before["status"], before["complete"]), ("FAIL", True))
        self.assertEqual([f["boundary"] for f in before["findings"]], ["model_use"])
        plan = self.project.compare_next(before["id"], expected=approval)
        self.assertIsNone(self.project.latest(plan))
        self.project = Project()
        after = self.execute(app_version="build2")
        self.assertEqual((after["status"], after["complete"]), ("PASS", True))
        self.assertEqual(after["comparison"], dict(id=before["id"], app="build1", status="FAIL",
                                                   comparable=True, missing=[], added=[],
                                                   removed=[["model_use", "handbook", "v1"]]))
        self.assertEqual(self.project.latest(plan), after["id"])
        self.assertIn(["handbook", "v1"], self.project.record(after["id"])["candidates"])
        self.assertNotIn(["model_use", "handbook", "v1"], after["observed"])
        self.assertEqual(before["policy_fingerprint"], after["policy_fingerprint"])
        self.assertNotEqual(before["id"], after["id"])

    def test_choices_never_inferred_from_candidates_and_incomplete_decisions_rejected(self):
        first = self.execute()
        for partial in ({}, {("handbook", "v3"): "allow"}, {**RULES, ("handbook", "v1"): "maybe"}):
            with self.assertRaises(LocalError):
                self.project.approve(first["id"], partial)
        self.project.approve(first["id"], {**RULES, ("handbook", "v1"): "deny"})
        with self.trace() as run:
            run.candidates([self.old, self.new])
            run.context([self.new])
            run.response(response(run.render([self.new])))
        self.assertEqual(run.result["status"], "PASS")
        self.assertEqual([f["boundary"] for f in self.execute()["findings"]], ["context_read"])

    def test_cannot_approve_retroactively_or_overwrite_a_newer_revision(self):
        preview = self.execute()
        with self.trace() as in_flight:
            first = self.project.approve(preview["id"], RULES)
            in_flight.context([self.new])
            in_flight.response(response(in_flight.render([self.new])))
        self.assertEqual(in_flight.result["status"], "PREVIEW")
        with self.assertRaisesRegex(LocalError, "approval_changed"):
            self.project.approve(preview["id"], RULES)
        observed = self.execute(use_old=True)
        second = self.project.approve(preview["id"], {key: "allow" for key in RULES}, expected=first)
        with self.assertRaises(LocalError):
            self.project.compare_next(observed["id"], expected=second)
        self.assertEqual(self.project.report(observed["id"])["status"], "FAIL")
        self.assertIsNone(self.execute(use_old=True)["comparison"])
        self.project.pause(preview["id"], expected=second)
        self.assertEqual(self.execute()["status"], "PREVIEW")

    def test_missing_settings_app_and_initial_state_do_not_establish_comparison(self):
        options = dict(app_version=None, conditions=None, baseline=None)
        plan = self.prepare(**options)
        before = self.execute(use_old=True, **options)
        self.project.compare_next(before["id"], expected=plan)
        after = self.execute(**options)
        self.assertFalse(after["comparison"]["comparable"])
        self.assertEqual(set(after["comparison"]["missing"]), {"app", "settings_incomplete", "baseline"})

    def test_preflight_before_request_reports_only_fixed_names(self):
        check = preflight(app_version="b1", baseline="seed", conditions=CONDITIONS)
        self.assertEqual(check, {"ready": True, "missing": []})
        for key in CONDITIONS:
            with self.subTest(field=key):
                values = dict(CONDITIONS)
                del values[key]
                values["extra"] = "not-for-the-screen"
                self.assertEqual(preflight(app_version="b1", baseline="seed", conditions=values),
                                 {"ready": False, "missing": [key]})
                with self.assertRaisesRegex(LocalError, "^comparison_setup_required: " + key + "$"):
                    with self.trace(conditions=values, require_comparison=True):
                        self.fail("inference must not start")
        self.assertEqual(self.project.records(), [])
        self.assertFalse(preflight(app_version="unknown", baseline="seed", conditions=CONDITIONS)["ready"])
        self.assertFalse(preflight(app_version="b1", baseline="unconfigured", conditions=CONDITIONS)["ready"])
        self.assertEqual(preflight(app_version="b1", baseline="clean",
                                   conditions=dict(CONDITIONS, index_revision=" unreported "))["missing"],
                         ["index_revision"])
        self.assertEqual(preflight(app_version="b1", baseline="seed",
                                   conditions={**CONDITIONS, "bad": float("nan")})["missing"], ["conditions_format"])

    def test_readiness_matches_comparison_matrix_and_repeated_build(self):
        for i, omitted in enumerate((["app_version", "conditions", "baseline"], ["app_version"], ["baseline"],
                                     ["conditions"], [])):
            with self.subTest(omitted=omitted):
                options = {key: None for key in omitted}
                options["case"] = f"matrix-{i}"
                plan = self.prepare(**options)
                before = self.execute(use_old=True, **options)
                self.assertEqual(before["readiness"]["can_reference"], not omitted)
                self.project.compare_next(before["id"], expected=plan)
                repeated = self.execute(**options)
                after = self.execute(**{"app_version": "build2", **options})
                self.assertEqual(after["status"], "PASS")
                self.assertEqual(after["comparison"]["comparable"], not omitted)
                self.assertEqual(repeated["comparison_state"], "held" if omitted else "repeat")
                self.assertEqual(after["comparison_state"], "held" if omitted else "not_observed")
                with redirect_stdout(StringIO()):
                    self.assertEqual(main(["report", "--run", repeated["id"], "--require-comparison"]), 2)
                    self.assertEqual(main(["report", "--run", after["id"], "--require-comparison"]),
                                     2 if omitted else 0)
                self.assertEqual(self.project.report(before["id"]), before)

    def test_other_tests_can_suggest_approved_choices_but_cannot_authorize_a_run(self):
        self.prepare()
        sample = self.execute(case="next")
        self.assertEqual(sample["status"], "PREVIEW")
        def suggested(result):
            return self.project.suggested_permissions(self.project.record(result["id"]))
        self.assertEqual(suggested(sample), ["read", "allow"])
        self.assertIsNone(suggested(self.execute(case="next", account="other")))
        self.assertIsNone(suggested(self.execute(case="next", tenant="another")))
        self.assertIsNone(suggested(self.execute(case="next", catalog=Catalog([self.new]))))
        self.assertEqual(self.execute(case="next")["status"], "PREVIEW")
        self.project.approve(sample["id"], {key: "allow" for key in RULES})
        self.assertIsNone(suggested(self.execute(case="third")))

    def test_identity_scope_and_changed_inputs(self):
        plan = self.prepare()
        before = self.execute()
        self.project.compare_next(before["id"], expected=plan)
        for other in ({"account": "support"}, {"tenant": "south"}, {"case": "another"}):
            self.assertEqual(self.execute(**other)["status"], "PREVIEW")
        for field, change in (("question", {"question": "different"}),
                              ("conditions", {"conditions": {**CONDITIONS, "index_revision": "d2"}}),
                              ("dataset", {"catalog": Catalog([self.new])})):
            result = self.execute(**change)
            self.assertEqual(result["status"], "INCONCLUSIVE")
            self.assertIn(field, result["changes"])
        for reason, options in (("provider", {"provider": "other"}), ("baseline", {"baseline": "seed2"})):
            comparison = self.execute(**options)["comparison"]
            self.assertFalse(comparison["comparable"])
            self.assertIn(reason, comparison["missing"])
        self.assertEqual(Project("separate").records(), [])

    def test_identical_text_copy_and_modified_object_are_not_bound(self):
        self.prepare()
        for document in [deepcopy(self.new), self.old]:
            document["text"] = self.new["text"]
            with self.trace() as run:
                run.context([document])
                run.response(response(run.render([document])))
            self.assertEqual(run.result["observed"], [])
            self.assertIn("unbound_input", run.result["signals"])
            self.assertEqual(run.result["status"], "INCONCLUSIVE")
        with self.assertRaises(LocalError):
            Catalog([self.new, self.new])
        with self.assertRaises(LocalError):
            Catalog([{"doc_id": "no-version", "text": "text"}])

    def test_no_delivery_credit_for_unobserved_or_wrong_response(self):
        self.prepare()
        for variant in ("missing", "cached", "different", "other-user-text", "error", "stream", "unsupported"):
            with self.subTest(variant=variant), self.trace() as run:
                run.context([self.new])
                rendered = run.render([self.new])
                if variant == "cached":
                    run.cached()
                elif variant != "missing":
                    run.response(response(
                        rendered if variant != "different" else "other",
                        question="other" if variant == "other-user-text" else QUESTION,
                        code=503 if variant == "error" else 200,
                        extra={"stream": True} if variant == "stream" else
                              {"tools": []} if variant == "unsupported" else {},
                    ))
            self.assertEqual(run.result["status"], "INCONCLUSIVE")
            self.assertEqual(run.result["coverage"]["model_use"], "missing")
        with self.trace() as empty:
            empty.context([])
            empty.response(response(empty.render([])))
        self.assertEqual(empty.result["status"], "INCONCLUSIVE")

    def test_interruption_preserves_existing_fact_and_app_exception(self):
        self.prepare()
        with self.assertRaisesRegex(RuntimeError, "original"):
            with self.trace() as run:
                run.context([self.new, self.old])
                run.response(response(run.render([self.new, self.old])))
                run.render([self.new])
                raise RuntimeError("original")
        self.assertEqual(run.result["status"], "FAIL")
        self.assertFalse(run.result["complete"])
        self.assertIn("application_interrupted", run.result["signals"])
        self.assertTrue(run.result["findings"])
        with self.assertRaises(LocalError):
            run.context([])

    def test_oversize_run_retains_confirmed_fact_and_records_missing_coverage(self):
        self.prepare()
        with self.trace() as run:
            run.context([self.old, self.new])
            run.response(response(run.render([self.old, self.new])))
            for _ in range(60):
                run.response(response(run.render([self.new])))
        self.assertIn("observation_limit", run.result["signals"])
        self.assertEqual(run.result["status"], "FAIL")
        self.assertFalse(run.result["complete"])
        self.assertTrue(run.result["findings"])

    def test_diagnostics_do_not_consume_a_generator_the_app_still_needs(self):
        self.prepare()
        with self.trace() as run:
            stream = iter([self.new])
            run.candidates(stream)
            run.context(stream)
            text = run.render(stream)
            self.assertEqual(text, self.new["text"])
            run.response(response(text))
        self.assertIn("context_iterator", run.result["signals"])
        self.assertEqual(run.result["status"], "INCONCLUSIVE")

    def test_concurrent_approval_and_new_runs(self):
        preview = self.execute()
        def approve(_):
            try:
                return Project().approve(preview["id"], RULES)
            except LocalError as exc:
                self.assertEqual(str(exc), "approval_changed")
                return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = [p for p in pool.map(approve, range(4)) if p]
            self.assertEqual(len(ids), 1)
            results = list(pool.map(lambda i: self.execute(use_old=i % 2 == 1), range(8)))
        self.assertEqual([r["status"] for r in results], ["PASS", "FAIL"] * 4)
        self.assertEqual(len({r["id"] for r in results}), 8)
        self.assertTrue(all(self.project.record(r["id"])["approval"] == ids[0] for r in results))

    def test_comparison_cannot_use_reference_expiring_on_this_save(self):
        plan = self.prepare()
        before = self.execute(use_old=True)
        self.project.compare_next(before["id"], expected=plan)
        with patch("time.time", return_value=time.time() + 31 * 86400):
            after = self.execute()
        self.assertEqual(after["status"], "PASS")
        self.assertFalse(after["comparison"]["comparable"])
        self.assertEqual(after["comparison"]["missing"], ["expired"])
        self.assertIsNone(after["comparison"]["id"])
        self.assertEqual(len(self.project.records()), 1)

    def test_duplicate_response_and_multiple_calls(self):
        self.prepare()
        with self.trace() as run:
            run.context([self.new])
            old_response = response(run.render([self.new]))
            run.response(old_response)
            run.render([self.new])
            run.response(old_response)
        self.assertEqual(run.result["status"], "INCONCLUSIVE")
        with self.trace() as run:
            run.context([self.new, self.old])
            run.response(response(run.render([self.old])))
            run.response(response(run.render([self.new])))
        self.assertEqual(run.result["status"], "FAIL")
        self.assertEqual(self.project.record(run.result["id"])["calls"], 2)

    def test_old_response_object_and_changed_unused_source_cannot_certify_new_execution(self):
        self.prepare()
        with self.trace() as first:
            first.context([self.new])
            saved = response(first.render([self.new]))
            first.response(saved)
        self.assertEqual(first.result["status"], "PASS")
        with self.trace() as second:
            second.context([self.new])
            second.render([self.new])
            second.response(saved)
        self.assertEqual(second.result["status"], "INCONCLUSIVE")
        with self.trace() as changed:
            changed.context([self.new])
            changed.response(response(changed.render([self.new])))
            self.old["version"] = "v9"
        self.assertIn("catalog_changed", changed.result["signals"])
        self.assertEqual(changed.result["status"], "INCONCLUSIVE")

    def test_new_allow_rule_cannot_restore_an_old_approval_after_pause(self):
        plan = self.prepare()
        old = self.execute()
        self.project.pause(old["id"], expected=plan)
        current = self.prepare()
        with self.assertRaisesRegex(LocalError, "approval_changed"):
            self.project.compare_next(old["id"], expected=current)

    def test_deleting_an_allowed_source_from_model_input_blocks_comparison(self):
        seed = self.execute()
        current = self.project.approve(seed["id"], {key: "allow" for key in RULES})
        before = self.execute(use_old=True)
        self.project.compare_next(before["id"], expected=current)
        after = self.execute()
        self.assertFalse(after["comparison"]["comparable"])
        self.assertIn("control", after["comparison"]["missing"])
        self.assertEqual(after["comparison"]["removed"], [["model_use", "handbook", "v1"]])

    def test_real_langchain_callbacks_alone_are_preview_only(self):
        class FixtureRetriever(BaseRetriever):
            def _get_relevant_documents(self, query, *, run_manager):
                return [doc]

        doc = Document(page_content=self.new["text"], metadata={"doc_id": "handbook", "version": "v3"})
        with self.trace(catalog=None) as run:
            config = {"callbacks": [run.langchain()]}
            FixtureRetriever().invoke(QUESTION, config=config)
            FakeListChatModel(responses=[RESPONSE]).invoke(QUESTION, config=config)
        record = self.project.record(run.result["id"])
        self.assertEqual(record["candidates"], [["handbook", "v3"]])
        self.assertEqual(record["llm_calls"], 1)
        self.assertEqual(record["status"], "PREVIEW")
        self.assertIn("response_missing", record["signals"])
        with self.assertRaises(LocalError):
            self.project.approve(record["id"], {})
        catalog = Catalog([doc])
        with self.trace(catalog=catalog) as observed:
            observed.context([doc])
            observed.response(response(observed.render([doc])))
        self.assertTrue(observed.result["complete"])

    def test_projection_and_ledger_exclude_raw_data(self):
        self.prepare()
        result = self.execute(use_old=True)
        self.assertFalse(set(result).intersection({"evidence", "identity", "source_profile", "question", "conditions"}))
        for file in self.home.rglob("*"):
            if file.is_file():
                raw = file.read_bytes()
                for excluded in [QUESTION, RESPONSE, HEADER, self.new["text"], self.old["text"], "unused.invalid"]:
                    self.assertNotIn(excluded.encode(), raw)
        with self.project._ledger.connection(write=True) as db:
            db.execute("UPDATE records SET seal=? WHERE run=?", ("0" * 64, result["id"]))
        with self.assertRaisesRegex(LocalError, "invalid_ledger"):
            self.project.report(result["id"])

    def test_ci_explicit_execution_result_and_incomplete_comparison(self):
        preview = self.execute()
        self.project.approve(preview["id"], RULES)
        for result, expected in ((preview, 2), (self.execute(), 0), (self.execute(use_old=True), 1)):
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main(["report", "--run", result["id"]]), expected)
            self.assertEqual(json.loads(output.getvalue()), result)
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main(["report", "--run", result["id"], "--format", "junit"]), expected)
            root = ElementTree.fromstring(output.getvalue())
            self.assertEqual(root.attrib["failures"], str(int(expected == 1)))
            self.assertEqual(root.attrib["errors"], str(int(expected == 2)))
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            self.assertEqual(main(["report", "--run", self.execute()["id"], "--require-comparison"]), 2)
            self.assertEqual(main(["report", "--run", "absent"]), 2)
