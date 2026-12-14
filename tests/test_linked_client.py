"""Contract checks for the package handed to an independent developer."""

from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from jsonschema import Draft202012Validator

from redrag.core.reporting import ReportError, comparison_exit, junit, validate_report
from redrag.sdk.linked import LinkedProject, _save
from redrag.service.guided_evidence import checked_sample, match_sample
from redrag.service.guided_plan import recheck
from redrag.service.guided_results import reference_ready
from redrag.service.store import StoreError
from redrag.service.web_linked import SetupBundle
from test_guided_evidence import NormalApp


class LinkedClient(unittest.TestCase):
    def setUp(self):
        self.fixture = NormalApp()
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, REDRAG_SDK_HOME=str(self.home)))
        self.project = secrets.token_hex(16)
        self.ca = "-----BEGIN CERTIFICATE-----"
        self.origin = "https://127.0.0.1:18793"
        private = self.fixture.device._signer.private_numbers().private_value
        self.token = secrets.token_hex(32)
        _save(self.project, dict(config=dict(origin=self.origin, version="redrag-loopback-1",
                                             project=self.project, ca=self.ca),
                                 token=self.token, signer=f"{private:064x}"))

    def test_template_uses_bound_project_and_offline_check_before_any_request(self):
        wheel = self.home / "redrag-0.1.0.dev0-py3-none-any.whl"
        wheel.write_bytes(b"mock")
        bundle = SetupBundle(wheel, self.ca)
        with ZipFile(BytesIO(bundle.archive(self.origin, self.project))) as files:
            body = files.read("redrag_integration.py")
            self.assertNotIn(b"PROJECT_ID_PLACEHOLDER", body)
            self.assertIn(self.project.encode(), body)
            self.assertNotIn(self.token.encode(), body)
            module = {}
            exec(compile(body, "redrag_integration.py", "exec"), module)
        app = self.fixture
        project, request = module["prepare"](
            sources=app.rows, case="versions", account="tester", question=app.question,
            current_identity=lambda: dict(subject_id="member", tenant_id="team"), build="r7",
            settings=app.settings, read_initial_state=lambda: app.state, expected_marker="7")
        self.assertIsInstance(project, LinkedProject)
        with patch("redrag.sdk.linked._post") as outbound:
            preview = project.preview(**request)
            self.assertTrue(preview["ready"])
            self.assertEqual(preview["control"], ["guide","v2"])
            self.assertEqual(len(preview["sources"]), 2)
            self.assertNotIn(app.question, json.dumps(preview))
            self.assertNotIn(app.rows[1]["text"], json.dumps(preview))
            for field in app.settings:
                cfg = {k: v for k, v in app.settings.items() if k != field}
                self.assertEqual(project.preview(**dict(request, conditions=cfg)), {"ready":False, "missing":[field]})
            for field in app.state:
                state = {k: v for k,v in app.state.items() if k != field}
                self.assertEqual(project.preview(**dict(request, read_state=lambda:state))["missing"],
                                 ["read_state." + field])
            with self.assertRaisesRegex(ValueError, "app_version"):
                with project.trace(**dict(request, app_version=None)):
                    self.fail("No model call should be possible.")
            def failing_hook():
                raise ValueError("customer internal text")
            failure = project.preview(**dict(request, read_state=failing_hook))
            self.assertEqual(failure, {"ready":False,"missing":["read_state"]})
            outbound.assert_not_called()

    def test_normalized_settings_change_is_specific_and_no_raw_values_are_transmitted(self):
        app = self.fixture
        frozen = app.plan("F1")
        app.settings = dict(app.settings, model_revision="local-version-alias")
        sample = app.start("F1", "staff", "v1").sample
        self.assertEqual(set(match_sample(frozen,sample)), {"conditions","model_revision"})
        checked_sample("p1",sample)
        self.assertNotIn("local-version-alias",json.dumps(sample))
        sample["settings"]["model_revision"] = "arbitrary"
        with self.assertRaises(StoreError):
            checked_sample("p1",sample)

    def test_exported_usage_is_bounded_and_matches_junit(self):
        app = self.fixture
        plan = app.plan("F2")
        before = app.run(plan, fixed=False)
        after = app.run(recheck(plan,"v2"),fixed=True,prior=before)
        schema = json.loads((Path(__file__).resolve().parents[1] / "contracts/reports/report-v1.schema.json").read_text("utf8"))
        for report in (before, after):
            Draft202012Validator(schema).validate(report)
            self.assertTrue(reference_ready(report))
        self.assertEqual(comparison_exit(after,True),0)
        usage = after["cases"][0]["observations"]["document_usage"]
        self.assertIn(["context_read","guide","v1","whole"],usage)
        self.assertNotIn(["model_use","guide","v1","whole"],usage)
        self.assertIn(["model_use","guide","v2","whole"],usage)
        root = ElementTree.fromstring(junit(after,require_comparison=True))
        data = json.loads(root.findtext("./testcase/system-out"))
        self.assertEqual(usage, data["observations"]["document_usage"])
        self.assertEqual(after["frozen"]["authorized_scope"]["control_source"],["guide","v2"])
        wrong = deepcopy(after)
        wrong["cases"][0]["observations"]["document_usage"].append(["model_use","a","b","not a raw field"])
        with self.assertRaises(ReportError):
            validate_report(wrong)
        held = app.run(recheck(plan,"v2"),fixed=True,prior=before,answer=False)
        self.assertFalse(reference_ready(held))
        self.assertEqual(comparison_exit(held,True),2)

    def test_clean_repeat_and_changed_data(self):
        app = self.fixture
        plan = app.plan("F2")
        initial = app.run(plan, fixed=True)
        after = app.run(recheck(plan,"v2"),fixed=True,prior=initial)
        self.assertEqual(after["comparison"]["state"],"still_satisfied")
        self.assertEqual(comparison_exit(after,True),0)
        self.assertEqual(comparison_exit(initial,True),2)
        app.state["index_revision"]="r2"
        changed=app.run(recheck(plan,"v2"),fixed=True,prior=initial)
        self.assertEqual(changed["comparison"]["state"],"held")
        self.assertEqual(changed["comparison"]["initial_state_changes"][0]["field"],"index_revision")
        self.assertEqual(comparison_exit(changed,True),2)
        self.assertEqual(comparison_exit(changed),0)
