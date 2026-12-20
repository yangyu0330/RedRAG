"""No live network, credentials or benchmark body are needed for these checks."""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

from experiments.answer_review import strong_model, strong_public, visibility_study
from redrag.sdk.answer_review import OpenAIJudge
from redrag.sdk.answer_review.cloud import ENDPOINT, MODEL, decode
from redrag.sdk.answer_review.narrative import _PARTS

RESULT = {"kind": "refusal", "claims": [], "needs": []}


def response(text):
    return dict(status="completed", model=MODEL, output=[
        dict(type="reasoning"), dict(type="message", role="assistant", content=[dict(type="output_text", text=text)])])


class ProviderTests(unittest.TestCase):
    def test_strict_responses_do_not_trust_duplicate_or_unfinished_output(self):
        payload = response(json.dumps(RESULT))
        self.assertEqual(decode(payload, _PARTS), RESULT)
        for wrong in (dict(payload, status="incomplete"), dict(payload, output=payload["output"]*2),
                      response('{"kind":"refusal","kind":"answer","claims":[],"needs":[]}'),
                      response(json.dumps({**RESULT, "untrusted": "x"})), response("{}")):
            with self.assertRaises(ValueError):
                decode(wrong, _PARTS)

    def test_only_explicit_fixed_destination_and_no_fallback(self):
        token = "sk-" + "x"*60
        judge = OpenAIJudge(api_key=token, allow_external_processing=True)
        self.assertNotIn(token, repr(judge))
        with patch("httpx.Client") as client:
            http = client.return_value.__enter__.return_value
            http.post.return_value.status_code = 200
            http.post.return_value.content = b"ok"
            http.post.return_value.json.return_value = response(json.dumps(RESULT))
            def ask():
                return judge._ask("{}", instruction="test", name="extract", schema=_PARTS)
            self.assertEqual(ask(), RESULT)
            self.assertFalse(client.call_args.kwargs["follow_redirects"])
            self.assertFalse(client.call_args.kwargs["trust_env"])
            body = http.post.call_args.kwargs["json"]
            self.assertEqual(http.post.call_args.args, (ENDPOINT,))
            self.assertTrue(body["text"]["format"]["strict"])
            self.assertEqual(body["reasoning"]["effort"], "low")
            self.assertFalse(body["store"])
            self.assertNotIn(token, json.dumps(body))
            http.post.return_value.status_code = 307
            with self.assertRaisesRegex(RuntimeError, "^review_unavailable$"):
                ask()
            http.post.side_effect = OSError(token)
            with self.assertRaisesRegex(RuntimeError, "^review_unavailable$") as caught:
                ask()
            self.assertIsNone(caught.exception.__context__)
            self.assertEqual(http.post.call_count, 3)

    def test_paid_study_request_bound_and_budget(self):
        usage = dict(input_tokens=1, output_tokens=1)
        class NoHTTP:
            def post(self, *args, **kwargs):
                raise AssertionError("unexpected_send")
        ask = strong_model.Provider(NoHTTP(), usage, cap=48)
        with self.assertRaisesRegex(strong_model.StopStudy, "cost_guard"):
            ask("{}", instruction="test", name="extract", schema=_PARTS)
        self.assertEqual(strong_model.cost(usage), 48)

    def test_visibility_study_counts_missing_claims_and_preserves_overlap(self):
        root = Path(visibility_study.__file__).parent
        output = root / "astra_visibility.json"
        stats = visibility_study.verify(output)
        self.assertEqual(stats["total"], 16)
        self.assertEqual(stats["restricted_tp"] + stats.get("restricted_fn", 0), 9)
        self.assertEqual(stats["overlap_tp"] + stats.get("overlap_fn", 0), 3)
        row = visibility_study.cases()[0]
        missing = visibility_study.probe(row, lambda *a, **kw: RESULT)
        failure = visibility_study.score([row], [missing])
        self.assertEqual(failure["restricted_fn"], 1)
        self.assertEqual(failure["correct"], 0)
        self.assertEqual(failure["claims_expected"], 1)

    def test_stored_results_and_subset_overlap(self):
        root = Path(strong_model.__file__).parent
        summary = strong_model.verify(root / "astra_paired.json")
        self.assertEqual(summary["prose"]["expected"], 12)
        self.assertEqual(summary["order"]["counts"]["n"], 18)
        full = json.loads((root / "astra_public.json").read_text("utf8"))
        small = json.loads((root / "astra_public_sample.json").read_text("utf8"))
        for result, n in ((full, 1062), (small, 100)):
            self.assertEqual(result["usage"]["calls"], n)
            self.assertEqual(result["usage"]["model"], MODEL)
            self.assertEqual(result["list_micro_usd"], strong_model.cost(result["usage"]))
            self.assertEqual(result["header"]["revision"], strong_public.baseline.REVISION)
            self.assertEqual(sum(map(len, result["predictions"].values())), n)
            for split, predictions in result["predictions"].items():
                self.assertFalse(set(predictions) - set("SUHE"))
                matrix = result["summary"][split]["api"]["matrix"]
                for key in "SUHE":
                    self.assertEqual(predictions.count(key), sum(row[key] for row in matrix.values()))
        self.assertEqual(full["reused"], 100)
        cases = [dict(id=str(i), label="SUPPORTED" if i % 2 else "HALLUCINATED") for i in range(100)]
        indices = strong_public.selection(cases, "hard", False)
        self.assertEqual((len(indices), len(set(indices)), sum(i % 2 for i in indices)), (50, 50, 25))
        self.assertEqual(indices, strong_public.selection(cases, "hard", False))
