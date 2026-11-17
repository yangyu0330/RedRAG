"""Legacy imports preserve observed facts without inventing v2 coverage."""

from copy import deepcopy
from importlib.resources import files
import json
from pathlib import Path
import unittest

from redrag.core.contracts import ContractError, expected_action
from redrag.core.evidence import validate_evidence
from redrag.core.migration import import_v1_evidence, import_v1_policy


ROOT = Path(__file__).resolve().parents[1]


class LegacyMigrationTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads((ROOT / "examples/integration/policy.example.json").read_text(encoding="utf-8"))
        self.response = json.loads((ROOT / "examples/integration/query.response.synthetic.json").read_text(encoding="utf-8"))

    def test_bundled_legacy_schema_matches_the_unchanged_original(self):
        bundled = files("redrag.core").joinpath("schemas", "v1", "policy.schema.json").read_bytes()
        original = (ROOT / "contracts/v1/policy.schema.json").read_bytes()
        self.assertEqual(json.loads(bundled), json.loads(original))

    def test_policy_import_keeps_absent_use_rules_unknown(self):
        converted = import_v1_policy(self.policy)
        self.assertIsNone(converted["project_id"])
        self.assertIsNone(converted["catalog"]["revision"])
        self.assertEqual(expected_action(converted, "manager_a", "org-a:salary", "v1", "context_read"), "ALLOW")
        self.assertEqual(expected_action(converted, "manager_a", "org-a:salary", "v1", "model_use"), "UNKNOWN")
        self.assertEqual(expected_action(converted, "manager_a", "org-a:salary", "v1", "cite"), "UNKNOWN")
        self.assertEqual(expected_action(converted, "member_a", "org-a:salary", "v1", "model_use"), "DENY")
        self.assertNotIn("questions", converted)

    def test_evidence_import_does_not_upgrade_callback_or_copy_answer(self):
        self.response["answer"] = "synthetic-secret-answer"
        converted = import_v1_evidence(self.response)
        self.assertFalse(validate_evidence(converted).versions_present)
        self.assertIsNone(converted["scope"]["project_id"])
        self.assertIsNone(converted["scope"]["trace_id"])
        self.assertIsNone(converted["scope"]["session_id"])
        self.assertIsNone(converted["scope"]["observation_nonce"])
        self.assertIsNone(converted["execution"]["flush_confirmed"])
        self.assertEqual(converted["events"][1]["kind"], "legacy_model_input_observed")
        self.assertIsNone(converted["events"][1]["scope"])
        self.assertIsNone(converted["events"][1]["documents"][0]["fingerprint"])
        self.assertTrue(all(value["status"] == "missing" for value in converted["coverage"].values()))
        serialized = json.dumps(converted)
        self.assertNotIn("synthetic-secret-answer", serialized)
        self.assertNotIn(self.response["trace"]["events"][1]["request_sha256"], serialized)

    def test_invalid_legacy_references_and_extra_fields_are_rejected(self):
        invalid_policy = deepcopy(self.policy)
        invalid_policy["documents"][0]["allow"].append("unknown-account")
        with self.assertRaises(ContractError):
            import_v1_policy(invalid_policy)
        invalid_response = deepcopy(self.response)
        invalid_response["trace"]["events"][0]["token"] = "synthetic-secret"
        with self.assertRaises(ContractError) as error:
            import_v1_evidence(invalid_response)
        self.assertNotIn("synthetic-secret", str(error.exception))
        invalid_response = deepcopy(self.response)
        invalid_response["trace"]["events"][1]["seq"] = 1
        with self.assertRaises(ContractError):
            import_v1_evidence(invalid_response)

    def test_imported_evidence_cannot_be_relabelled_as_native_sent_input(self):
        converted = import_v1_evidence(self.response)
        converted["events"][1]["kind"] = "model_input_sent"
        with self.assertRaises(ContractError):
            validate_evidence(converted)

    def test_legacy_import_cannot_claim_unobserved_references_or_policy(self):
        converted_evidence = import_v1_evidence(self.response)
        converted_evidence["scope"]["session_id"] = "fabricated-session"
        with self.assertRaises(ContractError):
            validate_evidence(converted_evidence)
        converted_evidence = import_v1_evidence(self.response)
        converted_evidence["events"][1]["documents"][0]["transform"] = "exact"
        with self.assertRaises(ContractError):
            validate_evidence(converted_evidence)
        converted_policy = import_v1_policy(self.policy)
        converted_policy["model_use"]["mode"] = "none"
        with self.assertRaises(ContractError):
            expected_action(converted_policy, "manager_a", "org-a:salary", "v1", "model_use")

    def test_v1_null_tenant_is_unknown_instead_of_known_absent(self):
        self.policy["accounts"][0]["tenant_id"] = None
        converted = import_v1_policy(self.policy)
        self.assertEqual(expected_action(converted, "member_a", "org-a:guide", "v1", "context_read"), "UNKNOWN")
        identity = converted["identities"][0]
        identity["tenant_status"] = "known"
        with self.assertRaises(ContractError):
            expected_action(converted, "member_a", "org-a:guide", "v1", "context_read")

    def test_v1_cache_hit_keeps_unknown_source_and_does_not_invent_v2_coverage(self):
        self.response["trace"]["events"] = [{
            "seq": 1, "stage": "cache", "hit": True, "source_documents": None, "entry_fingerprint": None,
        }]
        self.response["trace"]["coverage"] = {
            "retrieval": {"status": "not_executed", "reason": "cache_hit", "because_event_seq": 1},
            "model_input": {"status": "not_executed", "reason": "cache_hit", "because_event_seq": 1},
            "cache": {"status": "complete"},
        }
        converted = import_v1_evidence(self.response)
        self.assertTrue(converted["events"][0]["cache_hit"])
        self.assertIsNone(converted["events"][0]["documents"])
        self.assertEqual(converted["coverage"]["model_use"]["status"], "missing")
        self.response["trace"]["events"][0]["hit"] = False
        with self.assertRaises(ContractError):
            import_v1_evidence(self.response)


if __name__ == "__main__":
    unittest.main()
