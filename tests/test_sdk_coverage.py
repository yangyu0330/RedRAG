"""Project existing, synthetic RedRAG reports into non-authoritative historical counts."""

from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from redrag.core.reporting import case, finalize
from redrag.sdk import LocalError
from redrag.sdk.__main__ import main
from redrag.sdk.coverage import KINDS, summary
from redrag.sdk.linked import LinkedProject
from test_guided_evidence import NormalApp


ORIGIN = {"source_project": "previous-project", "source_target": "previous-app"}


def prior(family, *, kind=None, success=False):
    source = dict(project_id=ORIGIN["source_project"], target_id=ORIGIN["source_target"],
                  record_id="previous-record-" + family, kind=kind or KINDS[family], mode="stored_result")
    if success:
        items = [case(case_id="done", family=family, identity_id="previous-alias", resources=[("sample", "v1")],
                      request_id="previous-call", execution="completed", policy_status="PASS",
                      required_boundaries=["citation"], coverage={"citation": "complete"},
                      expectations=[dict(identity_id="previous-alias", doc_id="sample", version="v1",
                                         action="citation", expected="ALLOW", policy_id="earlier", policy_revision="1")],
                      normal_required=True, normal_function=True, assurance="verified",
                      evidence_refs=[dict(kind="history", record_id="previous-record", request_id="previous-call",
                                          digest="e" * 64)])]
    else:
        items = [case(case_id="interrupted", family=family, execution="interrupted", policy_status="FAIL",
                      observations={"reached": {"retrieval": False}}, cleanup="unknown", normal_required=True),
                 case(case_id="absent", family=family)]
    return finalize(source, dict(judge="archived", policy={"id": "old-policy"}, private="not-for-upload"),
                    items, execution="completed" if success else "interrupted")


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.host = NormalApp()
        self.project = LinkedProject.__new__(LinkedProject)
        self.project._device = self.host.device
        self.project._request = Mock(return_value={"added": True})

    def test_four_existing_report_families_preserve_uncertainty_with_prior_findings(self):
        for family in KINDS:
            data = self.project.preview_prior(json.dumps(prior(family)), **ORIGIN)
            self.assertEqual(data["family"], family)
            self.assertEqual(data["required"], 2)
            self.assertEqual(data["incomplete"], 2)
            self.assertEqual(data["unexecuted"], 1)
            self.assertEqual(data["unreached"], 1)
            self.assertEqual(data["violations"], 1)
            self.assertTrue(data["cleanup_pending"] and data["normal_pending"])
            self.assertNotIn("previous-", json.dumps(data))
            self.assertNotIn("not-for-upload", json.dumps(data))
        self.project._request.assert_not_called()
        item = self.project.preview_prior(prior("F4", success=True), **ORIGIN)
        self.assertEqual(item["completed"], 1)
        self.assertFalse(item["violations"] or item["incomplete"] or item["other_gaps"])
        self.assertTrue(self.project.publish_prior(item)["added"])
        self.project._request.assert_called_once_with("prior", {"summary": item})

    def test_invalid_sources_duplicates_and_counts_are_not_accepted(self):
        report = prior("F4")
        for arg in ORIGIN:
            with self.assertRaises(LocalError):
                self.project.preview_prior(report, **{**ORIGIN, arg: "different"})
        altered = prior("F4")
        altered["gate"]["exit_code"] = 0
        wrong = prior("F5", kind="publication")
        mixed = prior("F3")
        mixed["cases"][0]["family"] = "F6"
        for invalid in (altered, wrong, mixed, '{"x":1, "x":2}', "{}"):
            with self.assertRaises(LocalError):
                self.project.preview_prior(invalid, **ORIGIN)
        data = self.project.preview_prior(report, **ORIGIN)
        for changes in ({"app": "not-allowed"}, {"completed": True}, {"completed": 2}, {"record": "x"},
                        {"family": "F2"}, {"unreached": 2}, {"required": 0}, {"violations": 9}):
            with self.assertRaises(LocalError):
                summary(dict(data, **changes))
        self.project._request.assert_not_called()

    def test_app_feature_declarations_allow_unknown_not_inferred_values(self):
        self.project.declare_features(self.host.catalog, app_version="v1", citations=True, cache=False)
        action, body = self.project._request.call_args.args
        self.assertEqual(action, "features")
        self.assertEqual(body["declaration"]["features"], {"F3": None, "F4": True, "F5": False, "F6": None})
        self.assertNotIn(self.host.rows[0]["text"], json.dumps(body))
        with self.assertRaises(LocalError):
            self.project.declare_features(self.host.catalog, app_version="v1", cache="false")

    def test_cli_prints_only_summary_and_requires_explicit_publish(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.json"
            path.write_text(json.dumps(prior("F6")), encoding="utf8")
            args = ["linked-history", "--project", "local", "--source-project", ORIGIN["source_project"],
                    "--source-target", ORIGIN["source_target"], "--file", str(path)]
            output = StringIO()
            with patch("redrag.sdk.linked.LinkedProject", return_value=self.project), redirect_stdout(output):
                self.assertEqual(main(args), 0)
                self.project._request.assert_not_called()
                self.assertEqual(json.loads(output.getvalue())["family"], "F6")
                self.assertNotIn("previous-", output.getvalue())
                self.assertEqual(main(args + ["--publish"]), 0)
                self.project._request.assert_called_once()
                path.write_text("invalid private contents", encoding="utf8")
                error = StringIO()
                with redirect_stderr(error):
                    self.assertEqual(main(args + ["--publish"]), 2)
                self.assertNotIn("private contents", error.getvalue())
                self.project._request.assert_called_once()
