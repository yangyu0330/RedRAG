"""Reference, completeness, cache and model-boundary counterexamples."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from redrag.core.contracts import ContractError
from redrag.core.evidence import validate_evidence


FIXTURE = Path(__file__).parent / "fixtures" / "v2" / "evidence.json"
MISSING = {"status": "missing", "reason": None, "because_event_seq": None}
COMPLETE = {"status": "complete", "reason": None, "because_event_seq": None}


class EvidenceV2Tests(unittest.TestCase):
    def setUp(self):
        self.evidence = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_reference_comparison_is_explicit_and_has_no_verdict(self):
        result = validate_evidence(self.evidence)
        self.assertFalse(result.scope_compared)
        self.assertFalse(result.identity_compared)
        self.assertFalse(result.versions_compared)
        result = validate_evidence(
            self.evidence, trusted_scope=self.evidence["scope"],
            trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"},
            trusted_versions={key: self.evidence[key] for key in ("app_version", "dataset_version", "policy_revision", "observer_version")},
        )
        self.assertTrue(result.scope_compared)
        self.assertTrue(result.identity_compared)
        self.assertTrue(result.versions_present)
        self.assertTrue(result.versions_compared)
        self.assertEqual(self.evidence["events"][0]["kind"], "retrieval_candidates")
        self.assertEqual(self.evidence["events"][1]["documents"], [])

    def test_missing_revision_is_visible_separately_from_observed_coverage(self):
        trusted = {key: self.evidence[key] for key in ("app_version", "dataset_version", "policy_revision", "observer_version")}
        mismatched = dict(trusted); mismatched["policy_revision"] = "other-revision"
        with self.assertRaises(ContractError):
            validate_evidence(self.evidence, trusted_versions=mismatched)
        self.evidence["policy_revision"] = None
        result = validate_evidence(self.evidence, trusted_versions=trusted)
        self.assertFalse(result.versions_present)
        self.assertFalse(result.versions_compared)
        self.assertEqual(self.evidence["coverage"]["model_use"]["status"], "complete")

    def test_mixed_project_request_session_or_identity_is_rejected(self):
        for field in ("project_id", "target_id", "run_id", "case_id", "attempt_id", "request_id", "trace_id", "session_id", "identity_id", "observation_nonce"):
            value = deepcopy(self.evidence)
            value["events"][1]["scope"][field] = "other-reference"
            with self.subTest(field=field), self.assertRaises(ContractError):
                validate_evidence(value)
        wrong_scope = deepcopy(self.evidence["scope"]); wrong_scope["project_id"] = "other-project"
        with self.assertRaises(ContractError):
            validate_evidence(self.evidence, trusted_scope=wrong_scope)
        with self.assertRaises(ContractError):
            validate_evidence(self.evidence, trusted_identity={"subject_id": "other", "tenant_id": "tenant-a"})
        self.evidence["identity"]["tenant_status"] = "unknown"
        self.evidence["identity"]["tenant_id"] = None
        with self.assertRaises(ContractError):
            validate_evidence(self.evidence, trusted_identity={"subject_id": "other", "tenant_id": "tenant-a"})
        result = validate_evidence(self.evidence, trusted_identity={"subject_id": "subject-a", "tenant_id": "tenant-a"})
        self.assertFalse(result.identity_compared)

    def test_empty_documents_are_not_missing_observations(self):
        self.assertEqual(self.evidence["events"][1]["documents"], [])
        validate_evidence(self.evidence)
        value = deepcopy(self.evidence); value["events"][1]["documents"] = None
        with self.assertRaises(ContractError):
            validate_evidence(value)
        value = deepcopy(self.evidence); value["events"].pop(1)
        for index, event in enumerate(value["events"], 1): event["seq"] = index
        with self.assertRaises(ContractError):
            validate_evidence(value)
        value["coverage"]["context_read"] = deepcopy(MISSING)
        validate_evidence(value)

    def test_model_start_is_not_a_sent_input_and_multiple_calls_must_complete(self):
        value = deepcopy(self.evidence)
        value["events"] = value["events"][:3]
        with self.assertRaises(ContractError):
            validate_evidence(value)
        value["coverage"]["model_use"] = deepcopy(MISSING)
        validate_evidence(value)
        value = deepcopy(self.evidence)
        for original in self.evidence["events"][2:]:
            event = deepcopy(original); event["seq"] += 3; event["call_id"] = "call-2"; value["events"].append(event)
        validate_evidence(value)
        value["events"].pop(6)
        value["events"][-1]["seq"] = 7
        with self.assertRaises(ContractError):
            validate_evidence(value)
        value["coverage"]["model_use"] = deepcopy(MISSING)
        validate_evidence(value)

    def test_cache_hit_after_no_model_call_keeps_unknown_sources(self):
        value = deepcopy(self.evidence)
        scope = value["scope"]
        value["events"] = [{
            "seq": 1, "kind": "cache_lookup", "scope": scope, "call_id": None,
            "documents": None, "request_fingerprint": None, "cache_hit": True, "call_outcome": None, "marker_id": None, "marker_matched": None,
        }]
        value["capabilities"]["cache"] = "supported"
        value["coverage"]["cache"] = deepcopy(COMPLETE)
        for stage in ("retrieval_candidates", "context_read", "model_use"):
            value["coverage"][stage] = {"status": "not_executed", "reason": "cache_hit", "because_event_seq": 1}
        validate_evidence(value)
        self.assertIsNone(value["events"][0]["documents"])
        value["events"][0]["cache_hit"] = False
        with self.assertRaises(ContractError):
            validate_evidence(value)

    def test_input_fragment_requires_explicit_binding_even_with_matching_digest(self):
        document = {
            "doc_id": "shared:guide", "version": "v1", "chunk_id": "chunk-1", "source_binding": "claimed",
            "fingerprint": {"algorithm": "hmac-sha256", "key_version": "synthetic-1", "digest": "b" * 64},
            "transform": "truncated", "input_location": {"message_index": 0, "part_index": None, "start_char": 4, "end_char": 12},
        }
        self.evidence["events"][3]["documents"] = [document]
        validate_evidence(self.evidence)
        self.evidence["events"][3]["documents"][0]["source_binding"] = "unknown"
        with self.assertRaises(ContractError):
            validate_evidence(self.evidence)
        self.evidence["coverage"]["model_use"] = deepcopy(MISSING)
        validate_evidence(self.evidence)
        self.assertEqual(self.evidence["events"][3]["documents"][0]["fingerprint"]["digest"], "b" * 64)

    def test_missing_final_request_fingerprint_cannot_complete_model_coverage(self):
        self.evidence["events"][3]["request_fingerprint"] = None
        with self.assertRaises(ContractError):
            validate_evidence(self.evidence)
        self.evidence["coverage"]["model_use"] = deepcopy(MISSING)
        validate_evidence(self.evidence)

    def test_incomplete_other_source_does_not_erase_an_observed_document(self):
        known = {
            "doc_id": "private:salary", "version": "v1", "chunk_id": "chunk-1", "source_binding": "claimed",
            "fingerprint": {"algorithm": "hmac-sha256", "key_version": "synthetic-1", "digest": "b" * 64},
            "transform": "exact", "input_location": {"message_index": 0, "part_index": None, "start_char": 0, "end_char": 3},
        }
        unknown = deepcopy(known)
        unknown["doc_id"] = None
        unknown["source_binding"] = "unknown"
        self.evidence["events"][3]["documents"] = [known, unknown]
        with self.assertRaises(ContractError):
            validate_evidence(self.evidence)
        self.evidence["coverage"]["model_use"] = deepcopy(MISSING)
        validate_evidence(self.evidence)
        self.assertEqual(self.evidence["events"][3]["documents"][0]["doc_id"], "private:salary")
        self.assertIsNone(self.evidence["events"][3]["documents"][1]["doc_id"])

    def test_bad_schema_order_missing_flush_and_partial_control_fail_closed(self):
        values = []
        extra = deepcopy(self.evidence); extra["events"][0]["token"] = "synthetic-secret"; values.append(extra)
        version = deepcopy(self.evidence); version["schema_version"] = "9.0"; values.append(version)
        duplicate = deepcopy(self.evidence); duplicate["events"][1]["seq"] = 1; values.append(duplicate)
        flush = deepcopy(self.evidence); flush["execution"]["flush_confirmed"] = False; values.append(flush)
        control = deepcopy(self.evidence); control["state_control"]["status"] = "supported"; values.append(control)
        for value in values:
            with self.subTest(kind=len(str(value))), self.assertRaises(ContractError) as error:
                validate_evidence(value)
            self.assertNotIn("synthetic-secret", str(error.exception))


if __name__ == "__main__":
    unittest.main()
