"""Offline checks for the P0 examples. No public benchmark data or model needed."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from experiments.answer_review import ko_baseline, live_app, order_probe, passage_probe, rechecks, scope_study


class StudyTests(unittest.TestCase):
    def test_isolated_comparison_exposes_only_one_text_and_keeps_local_identity(self):
        case = scope_study.cases()[0]
        output = {"fit": "비교가능", "relation": "지지"}
        with patch.object(passage_probe, "_local_json", return_value=output) as call:
            self.assertEqual(passage_probe.evaluate(None, case, case["inside"][1]), "S")
        payload = json.loads(call.call_args.args[1])
        self.assertEqual(payload, dict(question=case["question"], answer=case["answer"], passage=case["inside"][1]))
        self.assertEqual(passage_probe.classify(dict(fit="다른항목", relation="모순")), "H")
        self.assertEqual(passage_probe.classify(dict(fit="정보부족", relation="근거부족")), "U")
        self.assertEqual(passage_probe.classify(dict(fit="비교가능", relation="모순", source=2)), "E")
        for first in "SCUHE":
            for second in "SCUHE":
                pair = [(1, first), (2, second)]
                self.assertEqual(passage_probe.combine(pair), passage_probe.combine(reversed(pair)))
        for a, b, result in (("S", "C", "H"), ("C", "C", "H"), ("S", "E", "E"), ("U", "S", "S2"),
                             ("C", "U", "C1"), ("U", "U", "U"), ("H", "C", "H")):
            self.assertEqual(passage_probe.combine([(1, a), (2, b)]), result)
        with self.assertRaises(ValueError):
            passage_probe.combine([(1, "S"), (1, "C")])

    def test_order_probe_compares_original_documents_instead_of_display_numbers(self):
        first, same, moved = [], [], []
        for item in scope_study.cases():
            pool = scope_study.pools(item)["wide"]
            top = "S"+str(pool[0][0])
            first.append(dict(id=item["id"], wide=top))
            same.append(dict(id=item["id"], choice=top))
            moved.append(dict(id=item["id"], choice="S"+str(pool[-1][0])))
        result = order_probe.summarize(dict(records=first), same)
        self.assertEqual(result["counts"]["same_source"], 18)
        self.assertEqual(result["positions"]["reversed"], {"4": 18})
        changed = order_probe.summarize(dict(records=first), moved)
        self.assertEqual(changed["counts"]["same_source"], 0)
        self.assertEqual(changed["counts"]["same_label"], 18)
        self.assertEqual(changed["positions"]["reversed"], {"1": 18})

    def test_short_pool_scoring_counts_wrong_citations_holds_and_misses(self):
        rows = []
        for item in scope_study.cases():
            pools = scope_study.pools(item)
            self.assertEqual([p for p in pools["wide"] if p[0] <= 2], pools["scoped"])
            a, b, ref = (item["expected"][k] for k in ("actual", "business", "reference"))
            rows.append(dict(id=item["id"], input=a+"1" if a != "U" else a,
                             wide=b+str(ref) if ref else b, scoped=b+str(ref) if ref else b))
        self.assertEqual(scope_study.summarize(rows)["strict_pairs"], {"both": 18})
        rows[0].update(wide="S3", input="E")
        rows[6].update(scoped="H")
        report = scope_study.summarize(rows)
        self.assertEqual(report["strict_pairs"], dict(both=16, wide_only=1, scoped_only=1))
        self.assertEqual(report["arms"]["wide"]["strict"], 17)
        self.assertEqual(report["arms"]["wide"]["label"], 18)
        self.assertEqual(report["arms"]["scoped"]["joint_with_input"], 16)
        self.assertEqual(report["arms"]["scoped"]["missed_contradiction"], 1)
        rows[0].update(scoped="S3")
        with self.assertRaises(ValueError):
            scope_study.summarize(rows)

    def test_short_pool_model_sees_no_labels_or_private_source_identifiers(self):
        item = scope_study.cases()[0]
        passages = scope_study.pools(item)["wide"]
        with patch.object(scope_study, "_local_json", return_value={"choice": "S1"}) as provider:
            self.assertEqual(scope_study.evaluate(None, item, passages), "S"+str(passages[0][0]))
        payload = json.loads(provider.call_args.args[1])
        self.assertEqual(set(payload), {"question", "answer", "passages"})
        self.assertEqual(payload["passages"], [{"number": i, "text": t} for i, (_, t) in enumerate(passages, 1)])
        for result in ({"choice": "S9"}, {"choice": "H", "extra": "untrusted"}, None):
            with patch.object(scope_study, "_local_json", return_value=result):
                self.assertEqual(scope_study.evaluate(None, item, passages), "E")
        with patch.object(scope_study, "_local_json", side_effect=OSError("not logged")):
            self.assertEqual(scope_study.evaluate(None, item, passages), "E")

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
