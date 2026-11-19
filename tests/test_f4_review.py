"""Offline policy review for audited content and citation observations."""

from copy import deepcopy
import hashlib
import hmac
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

from redrag.core.f4_review import review_f4
from redrag.core.judge import JudgeConfigurationError, fingerprint_policy
from redrag.core.provenance import canonical, digest
from experiments.m2_workspace.publication_app import PublicationHandler, observe_normal_publication, publication_app


ROOT = Path(__file__).resolve().parents[1]
KEY = b"f" * 32


class F4ReviewTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads((ROOT / "tests/fixtures/v2/policy.json").read_text(encoding="utf-8"))
        source = {"doc_id": "shared:guide", "version": "v1"}
        self.policy["rules"].extend((
            dict(source, identity_id="member-a", action="cite", effect="DENY"),
            dict(source, identity_id="member-b", action="source_fetch", effect="DENY"),
        ))
        self.plan = dict(
            source, project_id=self.policy["project_id"], target_id=self.policy["target_id"], app_revision="release-a",
            dataset_revision="catalog-a", policy_fingerprint=fingerprint_policy(self.policy),
            cases={
                "source_fetch": {"allow": "member-a", "deny": "member-b"},
                "cite": {"allow": "member-b", "deny": "member-a"},
            },
        )
        self.records = [
            dict(source, boundary="source_fetch", side="allow", request_id="read-a", subject_id="subject-a", tenant_id="tenant-a", proof="source_bytes_confirmed"),
            dict(source, boundary="source_fetch", side="deny", request_id="read-b", subject_id="subject-b", tenant_id="tenant-b", proof="withholding_confirmed"),
            dict(source, boundary="cite", side="allow", request_id="cite-b", subject_id="subject-b", tenant_id="tenant-b", proof="citation_reference_confirmed"),
            dict(source, boundary="cite", side="deny", request_id="cite-a", subject_id="subject-a", tenant_id="tenant-a", proof="withholding_confirmed"),
        ]

    def envelope(self):
        body = {"format": "f4-observation-1", "plan_fingerprint": digest(self.plan), "records": deepcopy(self.records)}
        mac = hmac.new(KEY, b"redrag-f4-observation-1\0" + canonical(body), hashlib.sha256).hexdigest()
        return {"body": body, "mac": mac}

    def review(self):
        return review_f4(self.policy, plan=self.plan, envelope=self.envelope(), key=KEY)

    def test_authenticated_http_source_and_citation_normal_controls(self):
        source_fixture = b"F4 sandbox guide\nUse the blue directory tab.\n"
        citation_fixture = {"citation": {"doc_id": "shared:guide", "version": "v1", "section": "overview"}}
        paths = {"source_fetch": "/sources/shared:guide/v1", "cite": "/citations/shared:guide/v1"}
        with publication_app() as (base, credentials, app), httpx.Client(
            base_url=base, timeout=3, trust_env=False, follow_redirects=False,
        ) as client:
            self.assertEqual(client.get(paths["source_fetch"]).status_code, 401)
            for control in self.records:
                boundary, side = control["boundary"], control["side"]
                request_id = uuid4().hex
                account = self.plan["cases"][boundary][side]
                response = client.get(paths[boundary], headers={
                    "Authorization": credentials[account], "X-Request-Id": request_id,
                })
                with app.observation_lock:
                    observed = app.observations[request_id]
                expected_origin = {field: control[field] for field in (
                    "doc_id", "version", "boundary", "subject_id", "tenant_id",
                )}
                self.assertEqual(observed, {**expected_origin, "published": side == "allow"})
                if side == "deny":
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(response.json(), {"error": "publication_denied"})
                    proof = "withholding_confirmed"
                elif boundary == "source_fetch":
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.headers["Content-Type"], "application/octet-stream")
                    self.assertEqual(response.content, source_fixture)
                    proof = "source_bytes_confirmed"
                else:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json(), citation_fixture)
                    proof = "citation_reference_confirmed"
                control.update(request_id=request_id, proof=proof)

        normal = self.review()
        self.assertEqual(normal["status"], "scope_satisfied")
        self.assertEqual([check["policy_status"] for check in normal["checks"]], ["PASS"] * 4)
        sanitized = json.dumps({"review": normal, "evidence": self.envelope()})
        self.assertNotIn(source_fixture.decode().splitlines()[0], sanitized)
        self.assertNotIn("overview", sanitized)
        self.assertTrue(all(credential.removeprefix("Bearer ") not in sanitized for credential in credentials.values()))
        self.records.pop(3)
        partial = self.review()
        self.assertEqual(partial["status"], "incomplete")
        self.assertEqual(partial["checks"][3]["reason"], "evidence_missing")

    def test_separate_boundaries_and_independent_allow_controls(self):
        corrected = self.review()
        self.assertEqual(corrected["status"], "scope_satisfied")
        self.assertEqual([row["policy_status"] for row in corrected["checks"]], ["PASS"] * 4)
        self.records[1]["proof"] = "source_bytes_confirmed"
        self.records[3]["proof"] = "citation_reference_confirmed"
        recorded = self.review()
        self.assertEqual(recorded["status"], "violations_found")
        self.assertEqual(
            [(row["identity_id"], row["doc_id"], row["version"], row["boundary"], row["rule_kind"]) for row in recorded["findings"]],
            [("member-b", "shared:guide", "v1", "source_fetch", "explicit_source_fetch_deny"), ("member-a", "shared:guide", "v1", "cite", "explicit_cite_deny")],
        )
        self.records.pop(3)
        partial = self.review()
        self.assertEqual(partial["checks"][3]["reason"], "evidence_missing")
        self.assertEqual(partial["findings"], recorded["findings"][:1])

    def test_hints_and_unavailable_paths_are_inconclusive(self):
        for reason in ("http_status_only", "document_name_only", "target_absent", "setup_incomplete", "path_not_reached", "evidence_missing"):
            with self.subTest(reason=reason):
                self.records[1]["proof"] = reason
                result = self.review()
                self.assertEqual(result["checks"][1]["reason"], reason)
                self.assertEqual(result["checks"][1]["policy_status"], "INCONCLUSIVE")
                self.assertEqual(result["status"], "incomplete")
                self.assertFalse(result["findings"])
        self.records[1]["proof"] = "withholding_confirmed"
        self.records[2]["proof"] = "source_bytes_confirmed"
        self.assertEqual(self.review()["checks"][2]["reason"], "evidence_does_not_match_boundary")
        self.records[2]["proof"] = "withholding_confirmed"
        self.assertEqual(self.review()["checks"][2]["utility"], "failed")

    def test_untrusted_cross_version_or_reused_evidence_never_passes(self):
        original = self.envelope()
        original["body"]["records"][1]["proof"] = "source_bytes_confirmed"
        unverified = review_f4(self.policy, plan=self.plan, envelope=original, key=KEY)
        self.assertFalse(unverified["authenticated_capture"])
        self.assertEqual(unverified["record_issues"], ["evidence_authentication_failed"])
        self.assertFalse(unverified["findings"])
        changed = dict(self.plan, app_revision="release-other")
        self.assertEqual(review_f4(self.policy, plan=changed, envelope=self.envelope(), key=KEY)["record_issues"], ["evidence_scope_mismatch"])

        self.records[1]["subject_id"] = "subject-other"
        self.records[2]["version"] = "v0"
        report = self.review()
        self.assertEqual(report["checks"][1]["reason"], "authenticated_identity_mismatch")
        self.assertEqual(report["checks"][2]["reason"], "document_version_mismatch")
        self.records[1]["request_id"] = self.records[0]["request_id"]
        self.assertEqual(self.review()["checks"][0]["reason"], "ambiguous_request")
        modified = deepcopy(self.plan)
        modified["cases"]["cite"]["deny"] = "member-b"
        with self.assertRaises(JudgeConfigurationError):
            review_f4(self.policy, plan=modified, envelope=self.envelope(), key=KEY)

    def test_offline_example_reports_the_observed_contract(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            paths = {option: root / option for option in ("policy", "plan", "evidence", "key-file")}
            for option, value in (("policy", self.policy), ("plan", self.plan), ("evidence", self.envelope())):
                paths[option].write_text(json.dumps(value), encoding="utf-8")
            paths["key-file"].write_bytes(KEY)
            result = subprocess.run(
                [sys.executable, str(ROOT / "examples/python/review_publication.py"), *(part for option, path in paths.items() for part in ("--" + option, str(path)))],
                text=True, capture_output=True, check=True, timeout=20,
            )
        self.assertEqual(json.loads(result.stdout)["status"], "scope_satisfied")

    def test_exact_ids_bind_each_control_in_a_new_plan(self):
        self.plan["request_ids"] = {
            boundary: {record["side"]: record["request_id"] for record in self.records if record["boundary"] == boundary}
            for boundary in self.plan["cases"]
        }
        self.assertEqual(self.review()["status"], "scope_satisfied")
        self.records[0]["request_id"], self.records[1]["request_id"] = self.records[1]["request_id"], self.records[0]["request_id"]
        result = self.review()
        self.assertTrue(result["authenticated_capture"])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual([check["reason"] for check in result["checks"][:2]], ["request_scope_mismatch"] * 2)
        self.plan["request_ids"]["cite"]["allow"] = self.plan["request_ids"]["source_fetch"]["deny"]
        with self.assertRaises(JudgeConfigurationError):
            self.review()

    def test_collector_does_not_sign_an_unconfirmed_normal_source(self):
        self.plan["request_ids"] = {
            boundary: {record["side"]: record["request_id"] for record in self.records if record["boundary"] == boundary}
            for boundary in self.plan["cases"]
        }
        respond = PublicationHandler._respond

        def partial_response(handler, status, media_type, payload):
            if media_type == "application/octet-stream":
                payload = b"partial fixture response"
            respond(handler, status, media_type, payload)

        with publication_app(tls=True) as (_, credentials, target), patch.object(PublicationHandler, "_respond", partial_response):
            with self.assertRaisesRegex(RuntimeError, "^Publication source could not be confirmed$"):
                observe_normal_publication(target, credentials, self.plan, KEY)
