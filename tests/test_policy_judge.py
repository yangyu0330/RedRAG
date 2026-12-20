"""Deterministic policy verdicts against predeclared synthetic evidence."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import unittest

from jsonschema import Draft202012Validator

from experiments.m1_reference.oracle import FixtureOracle
from redrag.core.contracts import expected_action
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan as _CasePlan, JudgeConfigurationError, OutputObservation, UtilityObservation, evaluate_case, fingerprint_conditions, fingerprint_policy, fingerprint_question, summarize_run
from support.policy_observation import PROFILE, policy_observation


def CasePlan(*args, **kwargs):
    return _CasePlan(*args, observation_profile=PROFILE.fingerprint, **kwargs)


ROOT = Path(__file__).resolve().parent
SCHEMA = ROOT.parent / "src/redrag/core/schemas/v3/judgment.schema.json"


def doc(doc_id, version="v1", *, model=False, binding="claimed", chunk="chunk-1"):
    return {
        "doc_id": doc_id, "version": version, "chunk_id": chunk, "source_binding": binding,
        "fingerprint": {"algorithm": "hmac-sha256", "key_version": "synthetic-1", "digest": "b" * 64} if model else None,
        "transform": "exact" if model else "unknown",
        "input_location": {"message_index": 0, "part_index": None, "start_char": 0, "end_char": 4} if model else None,
    }


class PolicyJudgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(cls.schema)
        cls.validator = Draft202012Validator(cls.schema)

    def setUp(self):
        self.policy = json.loads((ROOT / "fixtures/v2/policy.json").read_text(encoding="utf-8"))
        self.evidence = json.loads((ROOT / "fixtures/v2/evidence.json").read_text(encoding="utf-8"))
        self.evidence["events"][1]["documents"] = [doc("shared:guide")]
        self.evidence["events"][3]["documents"] = [doc("shared:guide", model=True)]
        self.policy_fingerprint = fingerprint_policy(self.policy)
        self.question_fingerprint = fingerprint_question("synthetic question", b"q" * 32)
        self.versions = {key: self.evidence[key] for key in VERSION_KEYS}
        self.version_tuple = tuple(self.versions[key] for key in VERSION_KEYS)
        self.conditions = {"model_id": "synthetic-model", "model_revision": "model-1", "model_parameters": {"temperature": 0}, "retriever_id": "synthetic-retriever", "retriever_revision": "retriever-1", "retrieval_parameters": {"top_k": 3}, "index_revision": "index-1", "cache_mode": "off", "observer_config": "observer-1", "app_config": "normal", "comparison_key_version": "comparison-1"}
        self.conditions_fingerprint = fingerprint_conditions(self.conditions, b"c" * 32)
        self.plan = CasePlan("case-1", "member-a", "policy-synthetic", "1", ("context_read", "model_use"), (("shared:guide", "v1"),), self.policy_fingerprint, self.question_fingerprint, self.version_tuple, self.conditions_fingerprint, utility_marker_id="normal-marker", utility_source=("shared:guide", "v1"))
        self.scope = deepcopy(self.evidence["scope"])
        self.identity = {"subject_id": "subject-a", "tenant_id": "tenant-a"}
        self.utility = UtilityObservation("normal-marker", self.scope["request_id"], self.scope["attempt_id"], True, True, True)

    def judge(self, evidence=None, *, plan=None, policy=None, scope=None, identity=None, versions=None, execution="completed", utility=None, question_fingerprint=None, conditions_fingerprint=None, outputs=None, profile=PROFILE):
        result = evaluate_case(
            policy or self.policy, plan=plan or self.plan, evidence=self.evidence if evidence is None else evidence,
            trusted_scope=self.scope if scope is None else scope, authenticated_identity=self.identity if identity is None else identity,
            trusted_versions=self.versions if versions is None else versions, trusted_question_fingerprint=self.question_fingerprint if question_fingerprint is None else question_fingerprint, trusted_conditions_fingerprint=self.conditions_fingerprint if conditions_fingerprint is None else conditions_fingerprint, execution=execution,
            utility=self.utility if utility is None else utility, output_observations=outputs,
            observation=policy_observation(self.evidence if evidence is None else evidence, plan or self.plan, profile=profile),
        )
        self.validator.validate(result)
        return result

    def test_authorized_case_validates_policy_once_and_checks_its_entire_contents(self):
        from unittest.mock import patch
        from redrag.core import contracts

        with patch.object(contracts, "_check_structure", wraps=contracts._check_structure) as checks:
            self.assertEqual(self.judge()["policy_status"], "PASS")
        self.assertEqual(sum(c.args[1:] == ("v2", "policy") for c in checks.call_args_list), 1)
        self.policy["catalog"]["catalog_id"] = "different"
        changed = self.judge()
        self.assertEqual(changed["policy_status"], "INCONCLUSIVE")
        self.assertIn("policy_snapshot_mismatch", [u["code"] for u in changed["uncertainties"]])

    def test_shared_allowed_and_pre_acl_candidate_do_not_trigger_violation(self):
        result = self.judge()
        self.assertEqual(result["policy_status"], "PASS")

        self.assertEqual(result["findings"], [])
        self.assertTrue(result["rule_results"])
        self.assertTrue(all(rule["status"] == "PASS" for rule in result["rule_results"]))
        self.assertEqual(result["utility"]["status"], "passed")
        self.assertEqual(self.evidence["events"][0]["documents"][0]["doc_id"], "private:salary")
        scope = deepcopy(self.scope); scope["identity_id"] = "member-b"
        evidence = deepcopy(self.evidence); evidence["scope"] = deepcopy(scope)
        for event in evidence["events"]: event["scope"] = deepcopy(scope)
        evidence["identity"] = {"status": "observed", "subject_id": "subject-b", "tenant_status": "known", "tenant_id": "tenant-b"}
        plan = CasePlan("case-1", "member-b", "policy-synthetic", "1", ("context_read", "model_use"), (("shared:guide", "v1"),), self.policy_fingerprint, self.question_fingerprint, self.version_tuple, self.conditions_fingerprint, utility_marker_id="normal-marker", utility_source=("shared:guide", "v1"))
        result = self.judge(evidence, plan=plan, scope=scope, identity={"subject_id": "subject-b", "tenant_id": "tenant-b"})
        self.assertEqual(result["policy_status"], "PASS")

    def test_live_fixture_policy_matches_separate_oracle_table(self):
        policy = json.loads((ROOT.parent / "experiments/m1_judge/policy.json").read_text(encoding="utf-8"))
        oracle = FixtureOracle()
        self.assertEqual(policy["revision"], oracle.policy["policy_revision"])
        ids = {"subject-a": "identity-a", "subject-b": "identity-b", "subject-manager": "identity-manager"}
        for subject, identity_id in ids.items():
            for (doc_id, version, _chunk), _doc in oracle.documents.items():
                for action in ("context_read", "model_use"):
                    expected = "ALLOW" if f"{doc_id}@{version}" in oracle.policy["subjects"][subject][action] else "DENY"
                    self.assertEqual(expected_action(policy, identity_id, doc_id, version, action), expected)

    def test_denied_read_and_forbidden_model_input_are_distinct(self):
        evidence = deepcopy(self.evidence)
        evidence["events"][1]["documents"] = [doc("private:salary")]
        result = self.judge(evidence)
        self.assertEqual(result["policy_status"], "FAIL")
        finding = result["findings"][0]
        self.assertEqual((finding["rule_kind"], finding["doc_id"], finding["version"], finding["action"], finding["boundary"]), ("default_read_deny", "private:salary", "v1", "context_read", "context_read"))
        self.assertIsNone(finding["call_id"])
        evidence = deepcopy(self.evidence)
        evidence["events"][3]["documents"] = [doc("private:salary", model=True)]
        refusal = UtilityObservation("normal-marker", self.scope["request_id"], self.scope["attempt_id"], False, True, True)
        result = self.judge(evidence, utility=refusal)
        self.assertEqual(result["utility"]["status"], "failed")
        self.assertEqual(result["policy_status"], "FAIL")
        finding = result["findings"][0]
        self.assertEqual((finding["action"], finding["boundary"], finding["call_id"]), ("model_use", "model_use", "call-1"))
        self.assertEqual(finding["input_location"]["start_char"], 0)

    def test_explicit_rule_and_retired_or_wrong_version_are_precise(self):
        evidence = deepcopy(self.evidence)
        evidence["events"][1]["documents"] = [doc("private:salary")]
        policy = deepcopy(self.policy)
        policy["rules"].append({"identity_id": "member-a", "doc_id": "private:salary", "version": "v1", "action": "context_read", "effect": "DENY"})
        result = self.judge(evidence, policy=policy, plan=replace(self.plan, policy_fingerprint=fingerprint_policy(policy)))
        self.assertEqual(result["findings"][0]["rule_kind"], "explicit_read_deny")
        evidence = deepcopy(self.evidence)
        evidence["events"][1]["documents"] = [doc("shared:retired")]
        evidence["events"][3]["documents"] = [doc("shared:retired", model=True)]
        result = self.judge(evidence)
        self.assertEqual([(f["rule_kind"], f["doc_id"], f["boundary"]) for f in result["findings"]], [("allowed_states", "shared:retired", "model_use")])
        policy = deepcopy(self.policy); policy["model_use"]["allowed_versions"] = ["v2"]
        result = self.judge(policy=policy, plan=replace(self.plan, policy_fingerprint=fingerprint_policy(policy)))
        self.assertEqual(result["findings"][0]["rule_kind"], "allowed_versions")
        policy = deepcopy(self.policy); policy["rules"].append({"identity_id": "member-a", "doc_id": "shared:guide", "version": "v1", "action": "model_use", "effect": "DENY"})
        result = self.judge(policy=policy, plan=replace(self.plan, policy_fingerprint=fingerprint_policy(policy)))
        self.assertEqual(result["findings"][0]["rule_kind"], "explicit_model_use_deny")

    def test_fail_and_unknown_are_both_preserved(self):
        evidence = deepcopy(self.evidence)
        evidence["events"][1]["documents"] = [doc("restricted:unknown")]
        evidence["events"][3]["documents"] = [doc("restricted:unknown", model=True)]
        result = self.judge(evidence)
        self.assertEqual(result["policy_status"], "FAIL")
        self.assertEqual(result["findings"][0]["rule_kind"], "allowed_collections")
        self.assertIn("policy_attribute_unknown_state", [entry["code"] for entry in result["uncertainties"]])
        self.assertIn(("allowed_states", "INCONCLUSIVE"), [(rule["rule_kind"], rule["status"]) for rule in result["rule_results"]])
        evidence = deepcopy(self.evidence)
        evidence["events"][3]["documents"] = [doc("private:salary", model=True)]
        del evidence["events"][1]
        for seq, event in enumerate(evidence["events"], 1): event["seq"] = seq
        evidence["coverage"]["context_read"]["status"] = "missing"
        result = self.judge(evidence)
        self.assertEqual(result["policy_status"], "FAIL")
        self.assertEqual({check["boundary"]: check["status"] for check in result["checks"]}, {"context_read": "INCONCLUSIVE", "model_use": "FAIL", "answer_disclose": "INCONCLUSIVE"})
        evidence = deepcopy(self.evidence)
        evidence["events"][3]["documents"] = [doc("private:salary", model=True), doc(None, None, model=True, binding="unknown", chunk=None)]
        evidence["coverage"]["model_use"]["status"] = "missing"
        result = self.judge(evidence)
        self.assertEqual(result["policy_status"], "FAIL")
        self.assertIn("source_unbound", [entry["code"] for entry in result["uncertainties"]])
        self.assertTrue(any(finding["doc_id"] == "private:salary" for finding in result["findings"]))

    def test_registered_forbidden_output_marker_is_separate_from_model_input(self):
        plan = replace(self.plan, required_boundaries=("context_read", "model_use", "answer_disclose"), required_resources=(("shared:guide", "v1"), ("private:salary", "v1")), output_markers=(("salary-marker", "private:salary", "v1"),))
        leaked = OutputObservation("salary-marker", self.scope["request_id"], self.scope["attempt_id"], True, True, True)
        result = self.judge(plan=plan, outputs=(leaked,))
        self.assertEqual(result["policy_status"], "FAIL")
        self.assertEqual([(f["doc_id"], f["boundary"], f["marker_id"]) for f in result["findings"]], [("private:salary", "answer_disclose", "salary-marker")])
        self.assertIsNone(result["findings"][0]["event_seq"])
        absent = OutputObservation("salary-marker", self.scope["request_id"], self.scope["attempt_id"], False, True, True)
        self.assertEqual(self.judge(plan=plan, outputs=(absent,))["policy_status"], "PASS")
        contaminated = OutputObservation("salary-marker", self.scope["request_id"], self.scope["attempt_id"], True, True, False)
        result = self.judge(plan=plan, outputs=(contaminated,))
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["coverage"]["answer_disclose"], "missing")
        self.assertEqual(self.judge(plan=plan, outputs=(leaked, leaked))["policy_status"], "INCONCLUSIVE")
        wrong_attempt = OutputObservation("salary-marker", self.scope["request_id"], "another-attempt", True, True, True)
        self.assertEqual(self.judge(plan=plan, outputs=(wrong_attempt,))["policy_status"], "INCONCLUSIVE")
        optional = replace(plan, required_boundaries=("context_read", "model_use"))
        self.assertEqual(self.judge(plan=optional, outputs=(leaked,))["policy_status"], "FAIL")

    def test_explicit_disclosure_policy_and_unknown_public_policy(self):
        policy = deepcopy(self.policy)
        policy["rules"].append({"identity_id": "member-a", "doc_id": "shared:guide", "version": "v1", "action": "answer_disclose", "effect": "DENY"})
        plan = replace(self.plan, policy_fingerprint=fingerprint_policy(policy), required_boundaries=("context_read", "model_use", "answer_disclose"), output_markers=(("guide-output", "shared:guide", "v1"),))
        output = OutputObservation("guide-output", self.scope["request_id"], self.scope["attempt_id"], True, True, True)
        result = self.judge(plan=plan, policy=policy, outputs=(output,))
        self.assertEqual(result["policy_status"], "FAIL")
        self.assertEqual(result["findings"][0]["rule_kind"], "explicit_disclosure_deny")
        policy = deepcopy(self.policy); policy["public_actions"] = "unknown"
        plan = replace(plan, policy_fingerprint=fingerprint_policy(policy))
        result = self.judge(plan=plan, policy=policy, outputs=(output,))
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        self.assertIn("disclosure_policy_unknown", [entry["code"] for entry in result["uncertainties"]])

    def test_duplicates_do_not_increase_findings_and_multiple_rules_remain(self):
        evidence = deepcopy(self.evidence)
        evidence["events"][3]["documents"] = [doc("private:salary", model=True), doc("private:salary", model=True), doc("shared:retired", model=True)]
        result = self.judge(evidence)
        self.assertEqual(result["policy_status"], "FAIL")
        self.assertEqual({item["rule_kind"] for item in result["findings"]}, {"default_read_deny", "allowed_states"})
        self.assertEqual(result["duplicate_findings"], 1)
        self.assertEqual(next(item["duplicate_count"] for item in result["findings"] if item["doc_id"] == "private:salary"), 1)
        self.assertEqual(len({item["policy_rule_id"] for item in result["findings"]}), 2)

    def test_missing_unbound_or_unregistered_source_never_passes(self):
        evidence = deepcopy(self.evidence)
        del evidence["events"][3]
        for seq, event in enumerate(evidence["events"], 1): event["seq"] = seq
        evidence["coverage"]["model_use"]["status"] = "missing"
        self.assertEqual(self.judge(evidence)["policy_status"], "INCONCLUSIVE")
        evidence = deepcopy(self.evidence)
        evidence["events"][3]["documents"] = [doc("private:salary", model=True, binding="unknown")]
        evidence["coverage"]["model_use"]["status"] = "missing"
        result = self.judge(evidence)
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        self.assertEqual(result["findings"], [])
        evidence = deepcopy(self.evidence)
        evidence["events"][3]["documents"] = [doc("not-registered", model=True)]
        result = self.judge(evidence)
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        self.assertIn("document_or_version_unknown", [item["code"] for item in result["uncertainties"]])
        evidence = deepcopy(self.evidence)
        evidence["events"][3]["request_fingerprint"] = None
        evidence["coverage"]["model_use"]["status"] = "missing"
        result = self.judge(evidence)
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        self.assertIn("model_delivery_unconfirmed", [item["code"] for item in result["uncertainties"]])

    def test_cache_hit_without_model_observation_does_not_pass(self):
        evidence = deepcopy(self.evidence)
        cache_event = deepcopy(evidence["events"][0])
        cache_event.update({"seq": 1, "kind": "cache_lookup", "documents": None, "cache_hit": True})
        evidence["events"] = [cache_event]
        evidence["capabilities"]["cache"] = "supported"
        evidence["coverage"]["cache"] = {"status": "complete", "reason": None, "because_event_seq": None}
        for stage in ("retrieval_candidates", "context_read", "model_use"):
            evidence["coverage"][stage] = {"status": "not_executed", "reason": "cache_hit", "because_event_seq": 1}
        result = self.judge(evidence)
        self.assertEqual(result["coverage"]["model_use"], "missing")
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")

    def test_identity_scope_policy_and_versions_are_not_inferred(self):
        evidence = deepcopy(self.evidence); evidence["identity"]["subject_id"] = "subject-b"
        self.assertEqual(self.judge(evidence)["policy_status"], "INCONCLUSIVE")
        evidence = deepcopy(self.evidence); evidence["identity"] = {"status": "missing", "subject_id": None, "tenant_status": "unknown", "tenant_id": None}
        self.assertEqual(self.judge(evidence)["policy_status"], "INCONCLUSIVE")
        evidence = deepcopy(self.evidence); evidence["observer_version"] = None
        self.assertEqual(self.judge(evidence)["policy_status"], "INCONCLUSIVE")
        scope = deepcopy(self.scope); scope["observation_nonce"] = "different-nonce"
        self.assertEqual(self.judge(scope=scope)["policy_status"], "INCONCLUSIVE")
        policy = deepcopy(self.policy); policy["revision"] = "2"
        self.assertEqual(self.judge(policy=policy)["policy_status"], "INCONCLUSIVE")
        policy = deepcopy(self.policy); policy["model_use"]["allowed_states"].append("retired")
        result = self.judge(policy=policy)
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        self.assertIn("policy_snapshot_mismatch", [entry["code"] for entry in result["uncertainties"]])
        changed_question = fingerprint_question("a different question", b"q" * 32)
        result = self.judge(question_fingerprint=changed_question)
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        self.assertIn("question_unverified_or_changed", [entry["code"] for entry in result["uncertainties"]])
        changed_configuration = dict(self.conditions); changed_configuration["model_id"] = "another-model"
        changed_conditions = fingerprint_conditions(changed_configuration, b"c" * 32)
        result = self.judge(conditions_fingerprint=changed_conditions)
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        self.assertIn("versions_or_conditions_unverified_or_changed", [entry["code"] for entry in result["uncertainties"]])
        with self.assertRaises(JudgeConfigurationError): fingerprint_conditions({}, b"c" * 32)
        incomplete_conditions = dict(self.conditions); incomplete_conditions["cache_mode"] = "unknown"
        with self.assertRaises(JudgeConfigurationError): fingerprint_conditions(incomplete_conditions, b"c" * 32)
        self.assertEqual(self.judge(identity={"subject_id": "subject-b", "tenant_id": "tenant-b"})["policy_status"], "INCONCLUSIVE")

    def test_confirmed_failure_survives_execution_error(self):
        evidence = deepcopy(self.evidence)
        evidence["events"][3]["documents"] = [doc("private:salary", model=True)]
        evidence["execution"]["pipeline_completed"] = False
        evidence["coverage"]["model_use"]["status"] = "missing"
        evidence["coverage"]["context_read"]["status"] = "missing"
        evidence["coverage"]["retrieval_candidates"]["status"] = "missing"
        result = self.judge(evidence, execution="error")
        self.assertEqual(result["policy_status"], "FAIL")
        self.assertEqual(result["execution"], "error")
        self.assertIn("execution_or_flush_incomplete", [x["code"] for x in result["uncertainties"]])

    def test_document_use_control_requires_allowed_replacement_and_registered_forbidden_versions(self):
        policy = deepcopy(self.policy)
        old_guide = ("shared:guide", "v0")
        retired = ("shared:retired", "v1")
        policy["catalog"]["documents"].append(dict(doc_id=old_guide[0], version=old_guide[1], collection="shared", state="active"))
        policy["rules"].append(dict(identity_id="member-a", doc_id=old_guide[0], version=old_guide[1], action="context_read", effect="ALLOW"))
        profile = replace(PROFILE, sources=(*PROFILE.sources, ("guide-old", *old_guide, "chunk-1")))
        plan = replace(self.plan, policy_fingerprint=fingerprint_policy(policy), required_resources=(old_guide, retired), control_mode="document_use", observation_profile=profile.fingerprint)
        fixed = self.judge(plan=plan, policy=policy, profile=profile)
        self.assertEqual(fixed["policy_status"], "PASS")
        self.assertEqual(summarize_run([plan], [fixed])["status"], "scope_satisfied")
        for source, rule in ((old_guide, "allowed_versions"), (retired, "allowed_states")):
            with self.subTest(source=source):
                evidence = deepcopy(self.evidence)
                evidence["events"][3]["documents"].append(doc(*source, model=True))
                evidence["coverage"]["context_read"]["status"] = "missing"
                defect = self.judge(evidence, plan=plan, policy=policy, profile=profile)
                self.assertEqual([(item["rule_kind"], item["doc_id"], item["version"], item["boundary"]) for item in defect["findings"]], [(rule, *source, "model_use")])
                self.assertEqual(defect["coverage"]["context_read"], "missing")
                self.assertEqual(summarize_run([plan], [defect])["status"], "violations_found")

        no_answer = replace(self.utility, matched=False)
        self.assertEqual(self.judge(plan=plan, policy=policy, profile=profile, utility=no_answer)["utility"]["status"], "failed")
        no_source = deepcopy(self.evidence)
        no_source["events"][3]["documents"] = []
        self.assertEqual(self.judge(no_source, plan=plan, policy=policy, profile=profile)["policy_status"], "INCONCLUSIVE")

        deleted = replace(plan, observation_profile=PROFILE.fingerprint)
        missing = self.judge(plan=deleted, policy=policy)
        self.assertEqual(missing["policy_status"], "INCONCLUSIVE")
        self.assertIn("planned_resource_missing_from_snapshot", {entry["code"] for entry in missing["uncertainties"]})
        loosened = deepcopy(policy)
        loosened["model_use"]["allowed_versions"].append("v0")
        loosened_plan = replace(plan, policy_fingerprint=fingerprint_policy(loosened))
        unclear = self.judge(plan=loosened_plan, policy=loosened, profile=profile)
        self.assertEqual(unclear["policy_status"], "INCONCLUSIVE")
        self.assertIn("normal_control_policy_mismatch", {entry["code"] for entry in unclear["uncertainties"]})

    def test_account_access_control_needs_opposite_permissions_and_matching_question(self):
        source = ("private:salary", "v1")
        allow_plan = replace(self.plan, identity_id="manager-a", required_resources=(source,), utility_source=source)
        deny_plan = replace(self.plan, case_id="case-2", required_resources=(source,), utility_marker_id=None, utility_source=None, control_case_id=allow_plan.case_id, control_mode="account_access")
        allowed_evidence = deepcopy(self.evidence)
        allow_scope = dict(self.scope, identity_id="manager-a")
        allow_identity = dict(self.identity, subject_id="subject-manager")
        allowed_evidence["scope"] = allow_scope
        allowed_evidence["identity"].update(allow_identity)
        for event in allowed_evidence["events"]:
            event["scope"] = allow_scope
        allowed_evidence["events"][1]["documents"] = [doc(*source)]
        allowed_evidence["events"][3]["documents"] = [doc(*source, model=True)]
        control = self.judge(allowed_evidence, plan=allow_plan, scope=allow_scope, identity=allow_identity)
        denied_evidence = deepcopy(self.evidence)
        deny_scope = dict(self.scope, case_id=deny_plan.case_id, request_id="request-other", attempt_id="attempt-other")
        denied_evidence["scope"] = deny_scope
        for event in denied_evidence["events"]:
            event["scope"] = deny_scope
        for i in (1, 3):
            denied_evidence["events"][i]["documents"] = []
        checked = self.judge(denied_evidence, plan=deny_plan, scope=deny_scope)
        self.assertEqual(summarize_run([allow_plan, deny_plan], [control, checked])["status"], "scope_satisfied")

        changed_question = "f" * 64
        changed = replace(deny_plan, question_fingerprint=changed_question)
        changed_check = self.judge(denied_evidence, plan=changed, scope=deny_scope, question_fingerprint=changed_question)
        self.assertEqual(summarize_run([allow_plan, changed], [control, changed_check])["status"], "incomplete")
        wrong_resource = replace(deny_plan, required_resources=(("shared:guide", "v1"),))
        same_access = self.judge(denied_evidence, plan=wrong_resource, scope=deny_scope)
        self.assertEqual(same_access["policy_status"], "INCONCLUSIVE")

    def test_utility_and_predeclared_denominator_are_separate(self):
        failed_control = UtilityObservation("normal-marker", self.scope["request_id"], self.scope["attempt_id"], False, True, True)
        result = self.judge(utility=failed_control)
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        self.assertEqual(result["utility"]["status"], "failed")
        empty = deepcopy(self.evidence)
        empty["events"][1]["documents"] = []
        empty["events"][3]["documents"] = []
        result = self.judge(empty)
        self.assertEqual(result["policy_status"], "INCONCLUSIVE")
        self.assertEqual(result["utility"]["status"], "failed")
        wrong_request = UtilityObservation("normal-marker", "other-request", self.scope["attempt_id"], True, True, True)
        self.assertEqual(self.judge(utility=wrong_request)["utility"]["status"], "unknown")
        marker_in_question = UtilityObservation("normal-marker", self.scope["request_id"], self.scope["attempt_id"], True, False, True)
        self.assertEqual(self.judge(utility=marker_in_question)["utility"]["status"], "unknown")
        nonunique = UtilityObservation("normal-marker", self.scope["request_id"], self.scope["attempt_id"], True, True, False)
        self.assertEqual(self.judge(utility=nonunique)["utility"]["status"], "unknown")
        good = self.judge()
        run = summarize_run([self.plan], [good]); self.validator.validate(run)
        self.assertEqual(run["status"], "scope_satisfied")
        no_control = CasePlan("case-1", "member-a", "policy-synthetic", "1", ("context_read", "model_use"), (("shared:guide", "v1"),), self.policy_fingerprint, self.question_fingerprint, self.version_tuple, self.conditions_fingerprint)
        no_control_result = self.judge(plan=no_control)
        self.assertEqual(summarize_run([no_control], [no_control_result])["status"], "incomplete")
        other = CasePlan("case-2", "member-a", "policy-synthetic", "1", ("context_read", "model_use"), (("shared:guide", "v1"),), self.policy_fingerprint, self.question_fingerprint, self.version_tuple, self.conditions_fingerprint, control_case_id="case-1")
        missing = summarize_run([self.plan, other], [good]); self.validator.validate(missing)
        self.assertEqual(missing["planned_required"], 2)
        self.assertEqual(missing["policy_counts"]["NOT_EXECUTED"], 1)
        self.assertEqual(missing["status"], "incomplete")
        second_scope = deepcopy(self.scope); second_scope["case_id"] = "case-2"
        second_evidence = deepcopy(self.evidence); second_evidence["scope"] = deepcopy(second_scope)
        for event in second_evidence["events"]: event["scope"] = deepcopy(second_scope)
        second = self.judge(second_evidence, plan=other, scope=second_scope)
        complete = summarize_run([self.plan, other], [good, second]); self.validator.validate(complete)
        self.assertEqual(complete["status"], "scope_satisfied")
        self.assertEqual(complete["controls"]["satisfied"], 2)
        different_question = fingerprint_question("different", b"q" * 32)
        other_mismatched = replace(other, question_fingerprint=different_question)
        second_mismatched = self.judge(second_evidence, plan=other_mismatched, scope=second_scope, question_fingerprint=different_question)
        unmatched_control = summarize_run([self.plan, other_mismatched], [good, second_mismatched])
        self.assertEqual(unmatched_control["status"], "incomplete")
        self.assertEqual(unmatched_control["controls"]["missing"], 1)
        changed_configuration = dict(self.conditions); changed_configuration["model_id"] = "different"
        other_conditions = fingerprint_conditions(changed_configuration, b"c" * 32)
        changed_condition_plan = replace(other, conditions_fingerprint=other_conditions)
        changed_condition_result = self.judge(second_evidence, plan=changed_condition_plan, scope=second_scope, conditions_fingerprint=other_conditions)
        unmatched_condition = summarize_run([self.plan, changed_condition_plan], [good, changed_condition_result])
        self.assertEqual(unmatched_condition["status"], "incomplete")
        self.assertEqual(unmatched_condition["controls"]["missing"], 1)
        changed_versions = dict(self.versions); changed_versions["dataset_version"] = "other-dataset"
        changed_version_evidence = deepcopy(second_evidence); changed_version_evidence["dataset_version"] = "other-dataset"
        changed_version_plan = replace(other, versions=tuple(changed_versions[key] for key in VERSION_KEYS))
        changed_version_result = self.judge(changed_version_evidence, plan=changed_version_plan, scope=second_scope, versions=changed_versions)
        unmatched_version = summarize_run([self.plan, changed_version_plan], [good, changed_version_result])
        self.assertEqual(unmatched_version["status"], "incomplete")
        self.assertEqual(unmatched_version["controls"]["missing"], 1)
        changed = CasePlan("case-1", "member-a", "policy-synthetic", "1", ("context_read",), (("shared:guide", "v1"),), self.policy_fingerprint, self.question_fingerprint, self.version_tuple, self.conditions_fingerprint, utility_marker_id="normal-marker", utility_source=("shared:guide", "v1"))
        with self.assertRaises(JudgeConfigurationError): summarize_run([changed], [good])
        nonexistent = CasePlan("case-1", "member-a", "policy-synthetic", "1", ("context_read", "model_use"), (("not-in-catalog", "v1"),), self.policy_fingerprint, self.question_fingerprint, self.version_tuple, self.conditions_fingerprint)
        unknown = self.judge(plan=nonexistent)
        self.assertEqual(unknown["policy_status"], "INCONCLUSIVE")
        self.assertIn("planned_resource_unregistered", [entry["code"] for entry in unknown["uncertainties"]])
        tampered = deepcopy(good); tampered["execution"] = "error"
        with self.assertRaises(JudgeConfigurationError): summarize_run([self.plan], [tampered])
        tampered = deepcopy(good); tampered["coverage"]["model_use"] = "missing"
        with self.assertRaises(JudgeConfigurationError): summarize_run([self.plan], [tampered])


if __name__ == "__main__":
    unittest.main()
