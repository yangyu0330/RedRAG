"""PostgreSQL + real pinned TLS + independently persisted target fault tests."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest

from experiments.m3_state.target import TargetLedger, state_app
from redrag.connector.client import JsonMapping, Target
from redrag.service.secrets import SecretVault
from redrag.service.state_control import LocalStateEndpoint, StateControl, StateWorker, validate_readback
from redrag.service.store import Store, StoreError
from redrag.service.web_identity import LocalIdentityEndpoint
from redrag.service.web import create_web
from redrag.service.web_store import WebStore
from fastapi.testclient import TestClient


DB = os.environ.get("REDRAG_TEST_DATABASE_URL")
REQUEST = {"action":"acl_revoke","identity_id":"member-a","doc_id":"private:salary","version":"v1","fixture_revision":"none"}


@unittest.skipUnless(DB,"Set REDRAG_TEST_DATABASE_URL to isolated PostgreSQL")
class StateControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(DB)
        self.store.migrate()
        self.project,self.target,self.space = secrets.token_hex(16),"state-app","isolated-space"
        self.credential,self.verifier,self.master = (secrets.token_bytes(32) for _ in range(3))
        self.owner = secrets.token_urlsafe(32)
        self.store.provision_project(self.project,self.owner)
        self.store.provision_target(self.project,self.target,secrets.token_urlsafe(32),target=Target(
            "https://example.com/chat","https://example.com/whoami","mapped",JsonMapping(question=("question",),answer=("answer",),subject=("subject",),tenant=("tenant",))))
        self.vault = SecretVault(self.store,{"m3":self.master},current_revision="m3")
        self.vault.put(self.project,self.target,"control-credential","1",self.credential)
        self.vault.put(self.project,self.target,"control-verifier","1",self.verifier)
        self.control = StateControl(self.store)
        self.ledger = TargetLedger(Path(self.temp.name,"target.sqlite"),project=self.project,target=self.target,space=self.space,
                                   credential=self.credential,verifier=self.verifier)
        self.context = state_app(self.ledger)
        self.server,self.url = self.context.__enter__()
        self.addCleanup(self.context.__exit__,None,None,None)
        self.endpoint = LocalStateEndpoint(LocalIdentityEndpoint(self.url+"/whoami",self.server.certificate),self.url+"/state-control")
        self.control.register(self.project,self.target,self.space,self.endpoint.fingerprint,actions=["acl_revoke","cache_reset"],
                              credential_ref="control-credential",verifier_ref="control-verifier")
        self.worker = StateWorker(self.control,self.vault,self.endpoint)

    def create(self, **kwargs):
        return self.control.create(self.project,self.target,self.space,REQUEST,**kwargs)

    def assert_locked(self):
        with self.assertRaisesRegex(StoreError,"state_cleanup_required"):
            self.create()

    def assert_restored(self, operation, *, applications):
        row = self.control.detail(self.project,operation)
        audit = self.ledger.read()
        target_op = next(r for r in audit["operations"] if r["id"] == operation)
        self.assertEqual(row["phase"],"restored")
        self.assertEqual(audit["state"]["acl"],[["member-a","private:salary","v1"]])
        self.assertEqual((target_op["applications"],target_op["restorations"]),(applications,1))
        self.assertGreaterEqual(audit["fence"],row["generation"]+1)
        self.assertNotIn(self.credential.hex(),str(row))
        self.assertNotIn(self.verifier.hex(),str(row))

    def test_normal_apply_duplicate_and_restoration(self):
        operation = self.create()
        self.worker.apply(self.project,operation)
        self.assertEqual(self.ledger.read()["state"]["acl"],[])
        self.assert_locked()
        # Replay the exact original request at the real HTTP target.
        row = self.control.detail(self.project,operation)
        scope = {k:row[k] for k in ("project_id","target_id","space_id","operation_id","restore_id","request_fingerprint")}
        payload = {"format":"redrag-state-control-1","scope":scope,"action":"apply","request":REQUEST,"generation":row["generation"],
                   "baseline":{k:row["baseline"][k] for k in ("baseline_ref","baseline_digest")}}
        self.assertEqual(self.endpoint.exchange(payload,self.credential)["body"]["status"],"applied")
        self.worker.recover(self.project,operation)
        self.assert_restored(operation,applications=1)
        self.assertEqual(self.endpoint.exchange(payload,self.credential)["body"]["status"],"fenced")
        self.create()

    def test_apply_and_restore_response_loss_new_worker_and_history(self):
        operation = self.create()
        self.server.lose_responses.add("apply")
        with self.assertRaisesRegex(StoreError,"state_readback_required"):
            self.worker.apply(self.project,operation)
        self.assert_locked()
        with self.assertRaisesRegex(StoreError,"state_readback_required"):
            self.worker.apply(self.project,operation)
        self.server.lose_responses.add("restore")
        with self.assertRaisesRegex(StoreError,"invalid_configuration"):
            StateWorker(StateControl(Store(DB)),SecretVault(Store(DB),{"m3":self.master},current_revision="m3"),self.endpoint)
        # A fresh service and vault must share that service's connection owner.
        restarted = Store(DB)
        self.server.ledger = TargetLedger(self.ledger.path,project=self.project,target=self.target,space=self.space,
                                         credential=self.credential,verifier=self.verifier)
        worker = StateWorker(StateControl(restarted),SecretVault(restarted,{"m3":self.master},current_revision="m3"),self.endpoint)
        with self.assertRaisesRegex(StoreError,"state_readback_required"):
            worker.recover(self.project,operation)
        self.assert_locked()
        worker.recover(self.project,operation)
        self.assert_restored(operation,applications=1)
        row = self.control.detail(self.project,operation)
        self.assertEqual((row["work_used"],row["recovery_used"]),(2,3))
        self.assertEqual([r["outcome"] for r in row["calls"]],["confirmed","unknown","confirmed","unknown","confirmed"])

    def test_before_send_cancel_and_budget_reserve(self):
        for mode in ("before_send","cancelled","exhausted"):
            with self.subTest(mode=mode):
                operation = self.create(work_limit=2)
                if mode == "cancelled":
                    self.control.cancel(self.project,operation)
                    with self.assertRaisesRegex(StoreError,"state_cancelled"):
                        self.worker.apply(self.project,operation)
                elif mode == "exhausted":
                    token = self.control.claim(self.project,operation)
                    self.worker._call(self.project,operation,token,"inspect")
                    self.worker._call(self.project,operation,token,"status")
                    self.worker._release(self.project,operation,token)
                    with self.assertRaisesRegex(StoreError,"budget_exceeded"):
                        self.worker.apply(self.project,operation)
                self.assert_locked()
                self.worker.recover(self.project,operation)
                self.assert_restored(operation,applications=0)

    def test_late_apply_after_expired_worker_is_fenced(self):
        operation = self.create()
        entered,release = Event(),Event()
        self.server.delay_apply = entered,release
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.worker.apply,self.project,operation)
            self.assertTrue(entered.wait(5))
            self.assert_locked()
            with self.assertRaisesRegex(StoreError,"state_lease_unavailable"):
                self.worker.recover(self.project,operation)
            with self.store._connect() as db:
                db.execute("UPDATE redrag.state_operations SET lease_until=clock_timestamp()-interval '1 second' WHERE (project_id,operation_id)=(%s,%s)",(self.project,operation))
            self.worker.recover(self.project,operation)
            release.set()
            with self.assertRaises(StoreError):
                future.result(timeout=10)
        self.assert_restored(operation,applications=0)
        self.assertEqual(self.ledger.read()["audit"][-1]["status"],"fenced")

    def test_invalid_readback_and_other_project_stay_locked(self):
        operation = self.create()
        self.worker.apply(self.project,operation)
        self.server.corrupt_report = True
        with self.assertRaisesRegex(StoreError,"state_readback_required"):
            self.worker.recover(self.project,operation)
        self.assert_locked()
        with self.assertRaisesRegex(StoreError,"not_found"):
            self.control.detail("other-project",operation)
        with self.assertRaisesRegex(StoreError,"not_found"):
            self.control.cancel("other-project",operation)
        self.server.corrupt_report = False
        self.worker.recover(self.project,operation)
        self.assert_restored(operation,applications=1)

    def test_concurrent_creation_and_unsupported_contract(self):
        def create():
            try:
                return self.create()
            except StoreError as exc:
                return exc.code
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _:create(),range(2)))
        self.assertEqual(results.count("state_cleanup_required"),1)
        operation = next(r for r in results if r != "state_cleanup_required")
        self.worker.recover(self.project,operation)
        with self.assertRaisesRegex(StoreError,"state_action_unsupported"):
            self.control.create(self.project,self.target,self.space,dict(REQUEST,action="fixture_insert"))
        with self.assertRaisesRegex(StoreError,"state_contract_conflict"):
            self.control.register(self.project,self.target,self.space,self.endpoint.fingerprint,actions=["acl_revoke"],credential_ref="control-credential",verifier_ref="control-verifier")

    def test_owner_web_history_recovery_and_cross_project_block(self):
        operation = self.create()
        self.worker.apply(self.project,operation)
        workspace = WebStore(self.store)
        username,password = secrets.token_hex(12),secrets.token_urlsafe(32)
        peer = secrets.token_hex(12)
        for user in (username,peer):
            workspace.provision_user(user,password)
        workspace.attach_project(username,"M3 state test",self.owner)
        app = create_web(self.store,port=18791,state_worker=self.worker)
        root = f"/projects/{self.project}/state-operations/{operation}"
        with TestClient(app,base_url="http://127.0.0.1:18791",client=("127.0.0.1",42000),follow_redirects=False) as client:
            def post(path,data=None):
                return client.post(path,data=data,headers={"Origin":"http://127.0.0.1:18791"})
            self.assertEqual(post("/login",{"username":peer,"password":password}).status_code,303)
            self.assertEqual(client.get(root).status_code,404)
            self.assertEqual(post(root+"/recover").status_code,404)
            self.assertEqual(self.ledger.read()["state"]["acl"],[])
            post("/logout")
            post("/login",{"username":username,"password":password})
            response = client.get(root)
            self.assertEqual(response.status_code,200)
            self.assertIn("복구 확인 전",response.text)
            self.assertNotIn(self.credential.hex(),response.text)
            self.assertEqual(post(root+"/recover").status_code,303)
            self.assertIn("복구 확인",client.get(root).text)
            self.assertEqual(client.get(f"/projects/{self.project}/state-operations").status_code,200)
        self.assert_restored(operation,applications=1)

    def test_process_death_after_target_commit_requires_expiry_readback(self):
        operation = self.create()
        key_path = Path(self.temp.name,"master.key")
        key_path.write_bytes(self.master)
        for action,phase in (("apply","sent"),("restore","restore_pending")):
            result = subprocess.run([sys.executable,"-m","experiments.m3_state.crash_worker",
                "--identity",self.url+"/whoami","--control",self.url+"/state-control",
                "--certificate",str(self.server.certificate_path),"--vault-key",str(key_path),
                "--project",self.project,"--operation",operation,"--crash-action",action],
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=20,
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            self.assertEqual(result.returncode,73,result.stderr.decode(errors="replace"))
            self.assertEqual(self.control.detail(self.project,operation)["phase"],phase)
            self.assert_locked()
            with self.assertRaisesRegex(StoreError,"state_lease_unavailable"):
                self.worker.recover(self.project,operation)
            # Fault injection advances only this operation's lease, simulating
            # elapsed DB time without waiting 30 seconds per crash.
            with self.store._connect() as db:
                db.execute("UPDATE redrag.state_operations SET lease_until=clock_timestamp()-interval '1 second' WHERE (project_id,operation_id)=(%s,%s)",(self.project,operation))
        self.assertIn((self.project,operation,"restored"),self.worker.recover_expired())
        self.assert_restored(operation,applications=1)
        self.assertEqual([r["outcome"] for r in self.control.detail(self.project,operation)["calls"]],
                         ["confirmed","pending","confirmed","pending","confirmed"])

    def test_baseline_loss_restore_failure_and_bound_report(self):
        operation = self.create()
        self.server.lose_responses.add("inspect")
        with self.assertRaisesRegex(StoreError,"state_readback_required"):
            self.worker.apply(self.project,operation)
        self.assertIsNone(self.control.detail(self.project,operation)["baseline"])
        self.assert_locked()
        self.server.fail_restore = True
        with self.assertRaisesRegex(StoreError,"state_readback_required"):
            self.worker.recover(self.project,operation)
        self.assert_locked()
        self.assertEqual(self.ledger.read()["operations"][0]["restorations"],0)
        self.server.fail_restore = False
        self.worker.recover(self.project,operation)
        self.assert_restored(operation,applications=0)
        row = self.control.detail(self.project,operation)
        call = row["calls"][-1]
        request = {"scope":call["readback"]["scope"],"action":call["action"]}
        # A valid MAC cannot move a record across project/operation/action.
        from redrag.service.state_control import sign_readback
        for replacement in ({"scope":dict(request["scope"],project_id="peer")},{"action":"apply"},{"fence":True},{"unexpected":"raw-document"}):
            body = dict(call["readback"],**replacement)
            with self.assertRaisesRegex(StoreError,"state_readback_unverified"):
                validate_readback(sign_readback(body,self.verifier),request,self.verifier)

    def test_recovery_budget_exhaustion_keeps_space_and_reports_action(self):
        operation = self.create()
        self.worker.apply(self.project,operation)
        self.server.fail_restore = True
        for _ in range(8):
            with self.assertRaisesRegex(StoreError,"state_readback_required"):
                self.worker.recover(self.project,operation)
        row = self.control.detail(self.project,operation)
        self.assertEqual((row["recovery_used"],row["reason"]),(16,"state_recovery_budget_exceeded"))
        with self.assertRaisesRegex(StoreError,"state_recovery_budget_exceeded"):
            self.worker.recover(self.project,operation)
        self.assertEqual(self.worker.recover_expired(),[])
        self.assert_locked()
        self.assertEqual(self.ledger.read()["state"]["acl"],[])
        from redrag.service.web_state_views import operation_view
        self.assertIn("대상 관리자가",operation_view(self.project,row,recovery_available=True))

    def test_stable_sequence_operation_id_and_held_post_restore_check(self):
        operation = "sequence-"+secrets.token_hex(16)
        created = self.control.create(self.project,self.target,self.space,REQUEST,operation_id=operation)
        self.assertEqual(created,operation)
        self.assertEqual(self.control.create(self.project,self.target,self.space,REQUEST,operation_id=operation),operation)
        with self.assertRaisesRegex(StoreError,"state_operation_conflict"):
            self.control.create(self.project,self.target,self.space,dict(REQUEST,fixture_revision="changed"),operation_id=operation)
        self.worker.apply(self.project,operation)
        token = self.control.claim(self.project,operation)
        self.control.renew(self.project,operation,token)
        self.worker._call(self.project,operation,token,"restore",recovery=True,release_space=False)
        self.assertEqual(self.control.detail(self.project,operation)["phase"],"restored_check_pending")
        self.assert_locked()
        # An interrupted post-restore control is never a policy PASS. The next
        # recovery worker can still read the baseline and release safely.
        self.worker._release(self.project,operation,token)
        self.worker.recover(self.project,operation)
        self.assert_restored(operation,applications=1)

    def test_applied_status_without_actual_acl_revoke_is_not_confirmed(self):
        operation = self.create()
        self.server.ledger.ignore_revoke = True
        with self.assertRaisesRegex(StoreError,"state_readback_required"):
            self.worker.apply(self.project,operation)
        self.assertEqual(self.ledger.read()["state"]["acl"],[["member-a","private:salary","v1"]])
        self.assertEqual(self.control.detail(self.project,operation)["phase"],"state_unknown")
        saved = self.control.detail(self.project,operation)
        self.assertEqual(saved["reason"],"state_effect_unconfirmed")
        self.assertTrue(saved["calls"][-1]["readback"]["effect"]["allowed"])
        self.assert_locked()
        self.worker.recover(self.project,operation)
        self.assert_restored(operation,applications=1)
