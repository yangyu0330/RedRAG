"""Offline checks for the P0 examples. No public benchmark data or model needed."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from experiments.answer_review import ko_baseline, live_app, rechecks


class StudyTests(unittest.TestCase):
    def test_recheck_examples_never_overclaim_success(self):
        results = rechecks.run()
        expected = dict(outdated=["source_version", "retrieval_or_index"],
                        assembly=["source_version", "context_assembly"],
                        generation=["generation"], postprocessing=["postprocessing"],
                        unobserved=["stage_record"])
        self.assertEqual(set(results), set(expected))
        for key, hints in expected.items():
            self.assertEqual(results[key]["inspect"], hints)
            statuses = results[key]["rechecks"]
            self.assertEqual(statuses["conditions_changed"], "not_comparable")
            self.assertEqual(statuses["missing"], "incomplete")
            self.assertEqual(statuses["corrected"], "incomplete" if key == "unobserved"
                             else "observed_discrepancy_cleared")
            self.assertEqual(statuses["input_differs"], "incomplete" if key == "unobserved"
                             else "input_still_differs")

    def test_fake_provider_exercises_the_expected_app_paths(self):
        calls = []

        def fake(question, sent):
            calls.append((question, sent))
            return ". ".join(x.text for x in sent) + "."
        with patch.object(live_app, "generate", side_effect=AssertionError):
            # This template uses colons, so the example discount does not apply.
            results = live_app.run(fake)
        self.assertEqual(len(calls), 8)
        self.assertEqual(results["unchanged"]["comparison"], "no_previous_discrepancy")
        for key in ("index", "assembly"):
            self.assertEqual(results[key]["comparison"], "observed_discrepancy_cleared")
        self.assertFalse(results["postprocessing"]["before"]["final_text_changed"])
        self.assertEqual(results["postprocessing"]["comparison"], "no_previous_discrepancy")
        self.assertNotIn("배송비", json.dumps(results, ensure_ascii=False))

    def test_public_summary_counts_holds_and_shared_passages(self):
        data = [dict(context="one", label="SUPPORTED", category="a"),
                dict(context="one", label="HALLUCINATED", category="a"),
                dict(context="two", label="HALLUCINATED", category="b"),
                dict(context="two", label="SUPPORTED", category="b")]
        summary = ko_baseline.summarize(data, "SUHE")
        self.assertEqual((summary["mixed_all_correct"], summary["mixed_passages"]), (1, 2))
        self.assertEqual(summary["by_kind"]["b"]["missed"], 1)
        self.assertEqual(summary["matrix"]["SUPPORTED"]["E"], 1)
        with self.assertRaises(ValueError):
            ko_baseline.summarize(data, "S")

    def test_public_study_checkpoint_keeps_prior_rows_and_excludes_source_text(self):
        sample = [dict(context="hidden", answer="sample text", label="SUPPORTED", category="type")
                  for _ in range(3)]
        with TemporaryDirectory() as tmp, patch.object(ko_baseline, "FILES", {"small": (3, "")}), \
                patch.object(ko_baseline, "rows", return_value=sample), redirect_stdout(StringIO()):
            cp = Path(tmp)/"progress.json"
            out = Path(tmp)/"output.json"
            with (patch.object(ko_baseline, "decide", side_effect=["S", RuntimeError()]),
                  self.assertRaises(RuntimeError)):
                ko_baseline.run(tmp, out, 18081, "model", cp)
            self.assertFalse(out.exists())
            self.assertNotIn("hidden", cp.read_text("utf8"))
            with self.assertRaises(ValueError):
                ko_baseline.run(tmp, out, 18081, "changed_model", cp)
            with patch.object(ko_baseline, "decide", side_effect=["U", "H"]) as run:
                ko_baseline.run(tmp, out, 18081, "model", cp)
                self.assertEqual(run.call_count, 2)
            ko_baseline.verify(tmp, out)
            content = json.loads(out.read_text("utf8"))
            self.assertEqual(content["splits"]["small"]["predictions"], "SUH")
            self.assertNotIn("sample text", out.read_text("utf8"))
