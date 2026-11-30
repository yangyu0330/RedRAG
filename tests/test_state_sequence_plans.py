"""Independent policy revisions and encrypted material in saved state plans."""

from copy import deepcopy
import json
import os
from pathlib import Path
import secrets
import unittest

from experiments.m2_workspace.identity_app import MAPPING,identity_app
from redrag.core.provenance import ObservationProfile,canonical
from redrag.service.secrets import SecretVault
from redrag.service.state_control import StateControl,LocalStateEndpoint
from redrag.service.state_sequences import StateSequences
from redrag.service.store import Store,StoreError
from redrag.service.web_archive import ArchiveStore
from redrag.service.web_identity import LocalIdentityEndpoint,WebIdentity
from redrag.service.web_observations import WebObservations
from redrag.service.web_source_reviews import WebSourceReviews
from redrag.service.web_store import WebStore


@unittest.skipUnless(os.environ.get("REDRAG_TEST_DATABASE_URL"),"Set isolated PostgreSQL URL")
class SequencePlanTests(unittest.TestCase):
    def test_frozen_independent_policies_vault_references_and_cancel_before_dispatch(self):
        store = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
        store.migrate()
        web = WebStore(store)
        user,password = secrets.token_hex(12),secrets.token_urlsafe(32)
        web.provision_user(user,password)
        project = web.create_project(user,"state plans")
        vault = SecretVault(store,{"m3":secrets.token_bytes(32)},current_revision="m3")
        target = "sequence-app"
        with identity_app() as (server,url):
            identity = WebIdentity(store,vault,LocalIdentityEndpoint(url+"/whoami",server.certificate))
            identity.register_target(project,target,url+"/chat",url+"/whoami",json.dumps(dict(MAPPING,evidence=["observation"])))
            policy = json.loads((Path(__file__).parent/"fixtures/v2/policy.json").read_text(encoding="utf-8"))
            policy.update(project_id=project,target_id=target)
            ArchiveStore(store).import_policy(project,json.dumps(policy))
            for name,credential in (("manager-a","fixture-manager-token"),("member-a","fixture-a-token")):
                identity.register_account(project,target,policy["policy_id"],policy["revision"],name,credential)
            accounts = {r["identity_id"]:r["account_id"] for r in identity.target(project,target)["accounts"]}
            for account in accounts.values():
                identity.check_account(project,target,account)
            profile = ObservationProfile("state-fixture","state-key","epoch-1","snapshot","1"*64,"2"*64,
                (("0","private:salary","v1","chunk-1"),("1","shared:guide","v1","chunk-2")))
            fingerprint = WebObservations(store).register(project,target,policy["policy_id"]+"/"+policy["revision"],json.dumps(profile.to_dict()))
            WebSourceReviews(store).register_key(vault,project,target,fingerprint,secrets.token_bytes(32))
            for name in ("control-credential","control-verifier"):
                vault.put(project,target,name,"1",secrets.token_bytes(32))
            StateControl(store).register(project,target,"isolated",LocalStateEndpoint(identity._endpoint,url+"/state-control").fingerprint,actions=["cache_reset","acl_revoke"],
                credential_ref="control-credential",verifier_ref="control-verifier",effect_readback=True)
            queue = StateSequences(store)
            fields = dict(family="F5",space="isolated",primer_account=accounts["manager-a"],probe_account=accounts["member-a"],
                resource="0",app="app-1",dataset="data-1",observer="observer-1",question="Read the registered private code.",
                marker="SYNTHETIC-UNIQUE-PRIVATE",unique_marker=True,execution_conditions={
                    "model_id":"local-model","model_revision":"model-rev-1","retriever_id":"lexical","retriever_revision":"1",
                    "index_revision":"data-1","cache_mode":"shared-answer-cache","observer_config":"observer-1","app_config":"config-1",
                    "comparison_key_version":"profile-1","model_parameters":{"temperature":0,"max_tokens":16,"stream":False},
                    "retrieval_parameters":{"ranking":"term-overlap"}})
            sequence = queue.prepare(vault,project,target,fingerprint,**fields)
            row = queue.detail(project,sequence)
            self.assertEqual(row["status"],"queued")
            self.assertEqual(row["plan"]["condition_values"]["state_sequence"]["claim"],"shared_hit_reauthorization")
            saved = canonical(row["plan"])
            self.assertNotIn(fields["question"].encode(),saved)
            self.assertNotIn(fields["marker"].encode(),saved)
            self.assertNotIn(b"fixture-manager-token",saved)
            self.assertEqual(vault.read(project,target,row["plan"]["secrets"]["question"],"1"),fields["question"].encode())
            with self.assertRaisesRegex(StoreError,"state_sequence_recheck_unavailable"):
                queue.recheck(project,sequence,"app-2")
            with self.assertRaisesRegex(StoreError,"not_found"):
                queue.detail("other-project",sequence)
            for changes in ({"unique_marker":False},{"probe_account":accounts["manager-a"]},{"resource":"1"},
                            {"marker":"registered"},{"wait_seconds":True}):
                with self.subTest(changes=changes),self.assertRaises(StoreError):
                    queue.prepare(vault,project,target,fingerprint,**dict(fields,**changes))
            queue.cancel(project,sequence)
            self.assertEqual(queue.detail(project,sequence)["status"],"interrupted")
            with store._connect() as db:
                self.assertIsNone(db.execute("SELECT 1 FROM redrag.state_operations WHERE (project_id,operation_id)=(%s,%s)",
                                            (project,row["operation_id"])).fetchone())
            after = deepcopy(policy)
            after["revision"] = "revoked-2"
            after["rules"] = [r for r in after["rules"] if not (r["identity_id"] == "manager-a" and r["doc_id"] == "private:salary" and r["action"] == "context_read")]
            after["rules"].append({"identity_id":"manager-a","doc_id":"private:salary","version":"v1","action":"context_read","effect":"DENY"})
            ArchiveStore(store).import_policy(project,json.dumps(after))
            f6 = dict(fields,family="F6",probe_account=accounts["manager-a"],after_policy=after["policy_id"]+"/"+after["revision"],wait_seconds=1)
            revoked = queue.prepare(vault,project,target,fingerprint,**f6)
            plan = queue.detail(project,revoked)["plan"]
            self.assertEqual(plan["policy_before"],policy)
            self.assertEqual(plan["policy_after"],after)
            self.assertEqual(plan["condition_values"]["state_sequence"]["initial_cache"],"registered_warm_baseline")
            with self.assertRaisesRegex(StoreError,"state_sequence_policy_mismatch"):
                queue.prepare(vault,project,target,fingerprint,**dict(f6,after_policy=policy["policy_id"]+"/"+policy["revision"]))
