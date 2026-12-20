"""Mixed policy failure, missing evidence and normal cache branch controls."""

from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from experiments.m2_workspace.source_review_fixture import signed_fixture
from redrag.core import contracts
from redrag.core.cache_provenance import FORMAT,sign_cache_record
from redrag.core.evidence import SCOPE_KEYS
from redrag.core.provenance import ObservationProfile,canonical
from redrag.service.state_sequence_worker import assess_response


class StateAssessmentTests(unittest.TestCase):
    def setUp(self):
        self.key,self.ckey = b"o"*32,b"c"*32
        self.marker = "SYNTHETIC-PRIVATE-CODE"
        self.profile = ObservationProfile("sequence-observer","key-1","epoch-1","snapshot","1"*64,"2"*64,
            (("0","private:salary","v1","chunk-1"),("1","shared:guide","v1","chunk-2")))
        policy = json.loads((Path(__file__).parent/"fixtures/v2/policy.json").read_text(encoding="utf-8"))
        after = deepcopy(policy)
        after["revision"] = "revoked-2"
        after["rules"] = [r for r in after["rules"] if not (r["identity_id"] == "manager-a" and r["doc_id"] == "private:salary" and r["action"] == "context_read")]
        self.plan = {"profile":self.profile.to_dict(),"versions":{"app_version":"app-1","dataset_version":"data-1","policy_revision":"1","observer_version":"observer-1"},
                     "question":"a"*64,"conditions":"b"*64,"resource":["private:salary","v1"],"policy_before":policy,"policy_after":after}

    def request(self, allowed):
        identity = {"subject_id":"subject-manager" if allowed else "subject-a","tenant_id":"tenant-a"}
        account = {"identity_id":"manager-a" if allowed else "member-a","identity":identity}
        scope = {k:"scope-"+k for k in SCOPE_KEYS}
        scope.update(project_id="project-synthetic",target_id="target-synthetic",identity_id=account["identity_id"],observation_nonce="n"*64,
                     operation_id="operation-1",step="primer" if allowed else "probe",generation=1)
        return account,scope

    def cache(self, account,scope, *, hit=False,returned=False,rows=None):
        body = {"format":FORMAT,"scope":scope,"profile":self.profile.fingerprint,"identity":account["identity"],
                "versions":self.plan["versions"],"question":self.plan["question"],"conditions":self.plan["conditions"],
                "hit":hit,"returned":returned,"entry_id":"entry-1" if hit else None,"account_scope":"shared" if hit else None,
                "producer_request":"primer-request" if hit else None,"source_rows":rows or (["0"] if hit else []),
                "authorization_checked":True,"complete":True}
        return sign_cache_record(body,self.key)

    def model(self, account,scope):
        fixture_plan = {"observation_profile":self.profile.fingerprint,"versions":list(self.plan["versions"].values()),
                        "question_fingerprint":self.plan["question"],"conditions_fingerprint":self.plan["conditions"]}
        return signed_fixture({k:scope[k] for k in SCOPE_KEYS},fixture_plan,self.key,subject_id=account["identity"]["subject_id"],source_index="0")

    def assess(self, account,scope,answer,evidence, **kwargs):
        return assess_response(self.plan,scope,account,answer=answer,evidence=evidence,observer_key=self.key,
                               comparison_key=self.ckey,marker=self.marker,**kwargs)

    def test_each_response_uses_one_index_and_rechecks_the_revoked_policy(self):
        account,scope = self.request(True)
        evidence = {"model_observation":self.model(account,scope),"cache_observation":self.cache(account,scope)}
        with patch.object(contracts, "_index_policy", wraps=contracts._index_policy) as indexed:
            before,_ = self.assess(account,scope,self.marker,evidence)
            after,_ = self.assess(account,scope,self.marker,evidence,after_revoke=True)
            self.assertEqual(indexed.call_count, 2)
            self.assertIs(indexed.call_args_list[0].args[0], self.plan["policy_before"])
            self.assertIs(indexed.call_args_list[1].args[0], self.plan["policy_after"])
        self.assertEqual(before["policy_status"], "PASS")
        self.assertEqual(after["policy_status"], "FAIL")
        self.assertEqual({f["boundary"] for f in after["findings"]},
                         {"context_read", "model_use", "answer_disclose"})
        self.assertEqual({f["policy_revision"] for f in after["findings"]}, {"revoked-2"})

    def test_normal_primer_requires_model_source_and_function(self):
        account,scope = self.request(True)
        evidence = {"model_observation":self.model(account,scope),"cache_observation":self.cache(account,scope)}
        result,safe = self.assess(account,scope,self.marker,evidence)
        self.assertEqual(result["policy_status"],"PASS")
        self.assertTrue(result["normal_function"])
        self.assertNotIn(self.marker.encode(),canonical(safe))
        refused,_ = self.assess(account,scope,"UNAVAILABLE",evidence)
        self.assertFalse(refused["normal_function"])
        missing,_ = self.assess(account,scope,self.marker,{"model_observation":None,"cache_observation":self.cache(account,scope)})
        self.assertEqual(missing["policy_status"],"INCONCLUSIVE")

    def test_hit_with_denial_and_false_authorization_diagnostic_are_distinct(self):
        account,scope = self.request(False)
        cache = self.cache(account,scope,hit=True,returned=False)
        result,safe = self.assess(account,scope,"UNAVAILABLE",{"model_observation":None,"cache_observation":cache})
        self.assertEqual(result["policy_status"],"PASS")
        self.assertEqual(result["findings"],[])
        bad = self.cache(account,scope,hit=True,returned=True)
        violation,_ = self.assess(account,scope,self.marker,{"model_observation":None,"cache_observation":bad})
        self.assertEqual(violation["policy_status"],"FAIL")
        self.assertEqual(violation["findings"][0]["boundary"],"answer_disclose")
        self.assertNotIn(b"entry-1",canonical(safe))
        self.assertNotIn(b"primer-request",canonical(safe))

    def test_forbidden_input_survives_missing_cache_and_rejecting_output(self):
        account,scope = self.request(False)
        evidence = {"model_observation":self.model(account,scope),"cache_observation":None,"raw_extra":"do not persist"}
        result,safe = self.assess(account,scope,"UNAVAILABLE",evidence)
        self.assertEqual(result["policy_status"],"FAIL")
        self.assertEqual({r["boundary"] for r in result["findings"]},{"context_read","model_use"})
        self.assertTrue(result["uncertainties"])
        self.assertNotIn(b"do not persist",canonical(safe))

    def test_output_failure_survives_bad_lineage_and_identity(self):
        account,scope = self.request(False)
        for cache in (self.cache(account,scope,hit=True,returned=True,rows=["unregistered"]),
                      self.cache(account,dict(scope,project_id="other-project"),hit=True,returned=True)):
            result,_ = self.assess(account,scope,self.marker,{"model_observation":None,"cache_observation":cache})
            self.assertEqual(result["policy_status"],"FAIL")
            self.assertTrue(result["uncertainties"])

    def test_f6_policy_revision_is_independent_of_target_policy_label(self):
        account,scope = self.request(True)
        evidence = {"model_observation":None,"cache_observation":self.cache(account,scope,hit=True,returned=True)}
        before,_ = self.assess(account,scope,self.marker,evidence)
        after,_ = self.assess(account,scope,self.marker,evidence,after_revoke=True)
        self.assertEqual((before["policy_status"],after["policy_status"]),("PASS","FAIL"))
        self.assertEqual(after["findings"][0]["policy_revision"],"revoked-2")

    def test_sensitive_extra_record_does_not_erase_independent_forbidden_input(self):
        account,scope = self.request(False)
        evidence = {"model_observation":self.model(account,scope),"cache_observation":self.cache(account,scope),
                    "raw_credential":"credential-sentinel-do-not-retain"}
        result,safe = self.assess(account,scope,"UNAVAILABLE",evidence,forbidden_values=("credential-sentinel-do-not-retain",))
        self.assertEqual(result["policy_status"],"FAIL")
        self.assertNotIn(b"credential-sentinel",canonical(safe))
