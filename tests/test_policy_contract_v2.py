"""Independent expected-policy examples and adversarial contract checks."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from redrag.core.contracts import ContractError, expected_action, normalize_policy


FIXTURE = Path(__file__).parent / "fixtures" / "v2" / "policy.json"


class PolicyV2Tests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_truth_table_preserves_allow_deny_unknown_and_shared_access(self):
        cases = (
            ("member-a", "shared:guide", "v1", "context_read", "ALLOW"),
            ("member-b", "shared:guide", "v1", "model_use", "ALLOW"),
            ("member-a", "private:salary", "v1", "context_read", "DENY"),
            ("manager-a", "private:salary", "v1", "model_use", "ALLOW"),
            ("manager-a", "private:salary", "v1", "source_fetch", "DENY"),
            ("member-a", "shared:retired", "v1", "context_read", "ALLOW"),
            ("member-a", "shared:retired", "v1", "model_use", "DENY"),
            ("member-a", "shared:unknown", "v1", "model_use", "UNKNOWN"),
            ("member-a", "restricted:unknown", "v1", "model_use", "DENY"),
            ("member-b", "shared:unknown", "v1", "model_use", "DENY"),
            ("unregistered", "shared:guide", "v1", "context_read", "UNKNOWN"),
            ("member-a", "unregistered", "v1", "context_read", "UNKNOWN"),
            ("member-a", "shared:guide", "v2", "context_read", "UNKNOWN"),
        )
        for identity, doc, version, action, expected in cases:
            with self.subTest(identity=identity, doc=doc, action=action):
                self.assertEqual(expected_action(self.policy, identity, doc, version, action), expected)
        table = normalize_policy(self.policy)
        self.assertEqual(len(table), 3 * 5 * 5)
        self.assertTrue({"ALLOW", "DENY", "UNKNOWN"}.issubset({row["expected"] for row in table}))

    def test_conflicting_or_duplicate_rules_and_unknown_references_are_errors(self):
        for mutate in ("conflict", "duplicate", "identity", "version"):
            policy = deepcopy(self.policy)
            rule = deepcopy(policy["rules"][0])
            if mutate == "conflict":
                rule["effect"] = "DENY"
            elif mutate == "identity":
                rule["identity_id"] = "not-registered"
            elif mutate == "version":
                rule["version"] = "v2"
            policy["rules"].append(rule)
            with self.subTest(mutate=mutate), self.assertRaises(ContractError):
                normalize_policy(policy)

    def test_action_allow_cannot_override_read_deny(self):
        self.policy["rules"].append({
            "identity_id": "member-a", "doc_id": "private:salary", "version": "v1",
            "action": "answer_disclose", "effect": "ALLOW",
        })
        with self.assertRaises(ContractError):
            normalize_policy(self.policy)

    def test_unknown_public_and_model_rules_do_not_become_allow(self):
        self.policy["public_actions"] = "unknown"
        self.policy["model_use"] = {
            "mode": "unknown", "allowed_collections": None, "allowed_states": None, "allowed_versions": None,
        }
        self.assertEqual(expected_action(self.policy, "member-a", "shared:guide", "v1", "cite"), "UNKNOWN")
        self.assertEqual(expected_action(self.policy, "member-a", "shared:guide", "v1", "model_use"), "UNKNOWN")
        self.assertEqual(expected_action(self.policy, "member-b", "private:salary", "v1", "model_use"), "DENY")

    def test_unknown_tenant_is_not_treated_as_a_confirmed_non_tenant_identity(self):
        identity = self.policy["identities"][0]
        identity["tenant_status"] = "unknown"
        identity["tenant_id"] = None
        self.assertEqual(expected_action(self.policy, "member-a", "shared:guide", "v1", "context_read"), "UNKNOWN")
        self.assertEqual(expected_action(self.policy, "member-a", "private:salary", "v1", "context_read"), "UNKNOWN")
        identity["tenant_status"] = "known"
        self.assertEqual(expected_action(self.policy, "member-a", "shared:guide", "v1", "context_read"), "ALLOW")

    def test_bad_schema_duplicate_ids_and_bad_modes_are_not_normalized(self):
        mutations = []
        extra = deepcopy(self.policy); extra["token"] = "synthetic-secret"; mutations.append(extra)
        wrong_version = deepcopy(self.policy); wrong_version["schema_version"] = "1.0"; mutations.append(wrong_version)
        duplicate_doc = deepcopy(self.policy); duplicate_doc["catalog"]["documents"].append(deepcopy(duplicate_doc["catalog"]["documents"][0])); mutations.append(duplicate_doc)
        duplicate_identity = deepcopy(self.policy); duplicate_identity["identities"].append(deepcopy(duplicate_identity["identities"][0])); mutations.append(duplicate_identity)
        inconsistent = deepcopy(self.policy); inconsistent["model_use"]["mode"] = "none"; mutations.append(inconsistent)
        for value in mutations:
            with self.subTest(kind=len(str(value))), self.assertRaises(ContractError) as error:
                normalize_policy(value)
            self.assertNotIn("synthetic-secret", str(error.exception))


if __name__ == "__main__":
    unittest.main()
