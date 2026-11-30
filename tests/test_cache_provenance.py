"""Cache hit, identity, producer lineage and untrusted metadata counterexamples."""

from copy import deepcopy
import unittest

from redrag.core.cache_provenance import FORMAT,sign_cache_record,verify_cache_record,state_comparison_keys
from redrag.core.provenance import ObservationProfile


class CacheProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.key = b"k"*32
        self.profile = ObservationProfile("cache-fixture","cache-key","epoch-1","snapshot","1"*64,"2"*64,
            (("0","shared:guide","v1","c0"),("1","private:salary","v1","c1")))
        self.scope = {"project_id":"p","target_id":"t","run_id":"r","case_id":"probe","attempt_id":"a",
                      "request_id":"q","session_id":"s","trace_id":"tr","identity_id":"restricted","observation_nonce":"n",
                      "operation_id":"operation","step":"probe","generation":1}
        self.identity = {"subject_id":"restricted-subject","tenant_id":"tenant-b"}
        self.versions = {"app_version":"app-1","dataset_version":"data-1","policy_revision":"policy-1","observer_version":"observer-1"}
        self.body = {"format":FORMAT,"scope":self.scope,"profile":self.profile.fingerprint,"identity":self.identity,
                     "versions":self.versions,"question":"a"*64,"conditions":"b"*64,"hit":True,"entry_id":"shared-entry",
                     "account_scope":"shared","producer_request":"allowed-request","source_rows":["1"],
                     "returned":False,"authorization_checked":True,"complete":True}

    def verify(self, body, *, signed=True, **changes):
        refs = dict(profile=self.profile,key=self.key,scope=self.scope,identity=self.identity,versions=self.versions,
                    question="a"*64,conditions="b"*64)
        refs.update(changes)
        return verify_cache_record(sign_cache_record(body,self.key) if signed else body,**refs)

    def test_shared_hit_with_denial_is_verified_without_becoming_a_violation(self):
        observed = self.verify(self.body)
        self.assertTrue(observed.verified and observed.complete and observed.hit)
        self.assertFalse(observed.returned)
        self.assertEqual(observed.sources,(("private:salary","v1","c1"),))
        self.assertEqual(observed.producer_request,"allowed-request")
        # The verifier does not infer a policy verdict from cache hit or from
        # the target's authorization_checked diagnostic.
        returned = self.verify(dict(self.body,returned=True,authorization_checked=False))
        self.assertTrue(returned.complete and returned.returned)

    def test_miss_stays_miss_and_cannot_claim_cached_return(self):
        body = dict(self.body,hit=False,entry_id=None,account_scope=None,producer_request=None,source_rows=[],returned=False)
        observed = self.verify(body)
        self.assertTrue(observed.complete)
        self.assertFalse(observed.hit)
        self.assertFalse(self.verify(dict(body,returned=True)).verified)

    def test_signed_but_wrong_scope_identity_profile_or_request_is_not_trusted(self):
        for field,value in (("scope",dict(self.scope,project_id="peer")),("identity",{"subject_id":"allowed","tenant_id":"tenant-a"}),
                            ("profile","3"*64),("question","c"*64),("versions",dict(self.versions,dataset_version="other"))):
            with self.subTest(field=field):
                self.assertFalse(self.verify(dict(self.body,**{field:value})).verified)
        capsule = sign_cache_record(self.body,self.key)
        capsule["body"] = dict(capsule["body"],producer_request="other-request")
        self.assertFalse(self.verify(capsule,signed=False).verified)

    def test_partial_known_lineage_survives_missing_sources_without_complete(self):
        observed = self.verify(dict(self.body,source_rows=["1","unregistered"],returned=True))
        self.assertTrue(observed.verified)
        self.assertFalse(observed.complete)
        self.assertEqual(observed.sources,(("private:salary","v1","c1"),))
        self.assertIn("cache_source_unregistered",observed.reasons)
        incomplete = self.verify(dict(self.body,complete=False))
        self.assertTrue(incomplete.verified)
        self.assertFalse(incomplete.complete)

    def test_raw_fields_bad_types_duplicate_lineage_and_missing_producer_are_rejected(self):
        for changes in ({"raw_answer":"secret-sentinel"},{"authorization_checked":1},{"hit":1},
                        {"source_rows":["1","1"]},{"producer_request":None},{"source_rows":[]}):
            with self.subTest(changes=changes):
                self.assertFalse(self.verify(dict(self.body,**changes)).verified)

    def test_comparison_keys_are_domain_and_registration_scoped(self):
        qkey,ckey = state_comparison_keys(self.key,"project-a","target",self.profile.fingerprint)
        self.assertEqual((qkey,ckey),state_comparison_keys(self.key,"project-a","target",self.profile.fingerprint))
        self.assertEqual(len({qkey,ckey,self.key}),3)
        self.assertNotEqual(qkey,state_comparison_keys(self.key,"project-b","target",self.profile.fingerprint)[0])
        self.assertNotEqual(ckey,state_comparison_keys(self.key,"project-a","target","e"*64)[1])
