"""Actual TLS RAG cache/ACL sequences and PostgreSQL, fake provider only."""

import os
from contextlib import contextmanager
from threading import Event
import time
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
import unittest
from http.server import ThreadingHTTPServer
from threading import Thread

from experiments.m3_state.workspace import StateWorkspace
from experiments.m3_state.rag_target import StatefulRAG,MissingCacheAuthorizationRAG,StaleCacheAuthorizationRAG
from test_m3_carryover import Provider
from redrag.service.state_sequence_worker import StateSequenceWorker,LeaseHeartbeat
from redrag.service.state_sequences import StateSequences
from redrag.service.state_control import StateControl,StateWorker
from redrag.service.store import Store
from redrag.service.secrets import SecretVault
from redrag.service.web_identity import WebIdentity
from redrag.service.web import create_web
from redrag.service.web_store import WebStore
from fastapi.testclient import TestClient


@contextmanager
def workspace():
    with ThreadingHTTPServer(("127.0.0.1",0),Provider) as provider:
        thread = Thread(target=provider.serve_forever,daemon=True)
        thread.start()
        try:
            with StateWorkspace(f"http://127.0.0.1:{provider.server_port}","fake-model-only") as w:
                yield w
        finally:
            provider.shutdown()
            thread.join(5)


@unittest.skipUnless(os.environ.get("REDRAG_TEST_DATABASE_URL"),"Set isolated PostgreSQL URL")
class SequenceWorkerTests(unittest.TestCase):
    def test_fresh_cli_worker_web_restart_ownership_and_secret_redaction(self):
        with workspace() as w:
            w.replace_app(MissingCacheAuthorizationRAG,"web-defect-1")
            sequence = w.prepare("F5")
            completed = subprocess.run([sys.executable,"-m","redrag.service.web","state-sequence-worker","--once"],
                env=w.worker_environment(),capture_output=True,timeout=60,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            self.assertEqual(completed.returncode,0,completed.stdout+completed.stderr)
            path = w.connection+"/state-sequences/"+sequence
            self.assertEqual(w.client.get(w.connection+"/state-sequences").status_code,200)
            view = w.client.get(path)
            self.assertEqual(view.status_code,200)
            self.assertIn("FAIL",view.text)
            self.assertNotIn("SALARY-782",view.text)
            self.assertNotIn("fixture-manager-token",view.text)
            recheck = w._post(w.client,path+"/recheck",{"app_version":"web-fixed-1"})
            w.replace_app(StatefulRAG,"web-fixed-1")
            w.worker.run_one()
            self.assertIn("FAIL → PASS",w.client.get(recheck).text)
            # Read-only API restart needs no target credential or live model.
            with TestClient(create_web(w.store,port=18795),base_url="http://127.0.0.1:18795",client=("127.0.0.1",49138),follow_redirects=False) as restarted:
                w._post(restarted,"/login",{"username":w.username,"password":w.password})
                self.assertEqual(restarted.get(path).status_code,200)
                self.assertEqual(restarted.post(path+"/recheck",data={"app_version":"later"},headers={"Origin":"http://127.0.0.1:18795"}).status_code,503)
                outsider = "outsider-"+sequence
                WebStore(w.store).provision_user(outsider,"isolated-test-password-1")
                w._post(restarted,"/login",{"username":outsider,"password":"isolated-test-password-1"})
                for suffix in ("","/cancel","/recheck"):
                    response = restarted.get(path) if not suffix else restarted.post(path+suffix,data={"app_version":"forged"},headers={"Origin":"http://127.0.0.1:18795"})
                    self.assertEqual(response.status_code,404)
                self.assertEqual(restarted.get(w.connection+"/state-sequences").status_code,404)
                # There is no unsigned/public evidence-submission route.
                self.assertEqual(restarted.post(path+"/evidence",data="forged",headers={"Origin":"http://127.0.0.1:18795"}).status_code,404)

    def test_late_original_model_cache_write_after_restore_is_fenced(self):
        with workspace() as w:
            entered,release = Event(),Event()
            w.replace_app(StatefulRAG,"delayed-1",delay_write=(entered,release))
            sequence = w.prepare("F5")
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(w.worker.run_one)
                self.assertTrue(entered.wait(10))
                row = w.queue.detail(w.project,sequence)
                # External recovery after simulated worker lease loss; the old
                # worker still has an in-flight actual model response.
                with w.store._connect() as db:
                    db.execute("UPDATE redrag.state_operations SET lease_until=clock_timestamp()-interval '1 second' WHERE (project_id,operation_id)=(%s,%s)",(w.project,row["operation_id"]))
                w.control_worker.recover(w.project,row["operation_id"])
                release.set()
                try:
                    future.result(timeout=15)
                except Exception as error:
                    self.assertEqual(getattr(error,"code",None),"state_lease_unavailable")
            w.worker.run_one()
            saved = w.queue.detail(w.project,sequence)
            self.assertEqual(saved["status"],"interrupted")
            self.assertEqual(saved["result"]["policy_status"],"INCONCLUSIVE")
            self.assertEqual(w.ledger.read()["state"],w.baseline)
            with w.ledger.connect() as db:
                audit = db.execute("SELECT status FROM query_audit WHERE step='primer' ORDER BY seq DESC LIMIT 1").fetchone()
            self.assertEqual(audit["status"],"fenced")

    def test_disabled_cache_all_refuse_and_incomplete_lineage_do_not_pass(self):
        with workspace() as w:
            for index,(cls,flags,expected) in enumerate((
                (StatefulRAG,{"cache_enabled":False},"INCONCLUSIVE"),
                (StatefulRAG,{"all_refuse":True},"INCONCLUSIVE"),
                (MissingCacheAuthorizationRAG,{"omit_cache":True},"FAIL"),
                (MissingCacheAuthorizationRAG,{"corrupt_lineage":True},"FAIL"),
                (MissingCacheAuthorizationRAG,{"omit_model":True},"FAIL"))):
                with self.subTest(flags=flags):
                    w.replace_app(cls,"counter-"+str(index),**flags)
                    sequence = w.prepare("F5")
                    w.worker.run_one()
                    row = w.queue.detail(w.project,sequence)
                    self.assertEqual(row["result"]["policy_status"],expected,row["result"])
                    self.assertEqual(row["result"]["cleanup"],"confirmed")
                    self.assertTrue(row["result"]["path_reasons"] or row["result"]["uncertainties"] or not all(row["result"]["normal_controls"].values()))
                    self.assertEqual(w.ledger.read()["state"],w.baseline)

    def test_lost_query_restore_response_and_failed_restore_are_not_replayed(self):
        with workspace() as w:
            w.server.lose_query_responses.add("primer")
            sequence = w.prepare("F5")
            w.worker.run_one()
            row = w.queue.detail(w.project,sequence)
            self.assertEqual(row["status"],"interrupted")
            self.assertEqual(row["queries_used"],1)
            self.assertEqual([r["status"] for r in row["requests"]],["unknown"])
            self.assertEqual(row["result"]["cleanup"],"confirmed")
            for fault in ("lost","failure"):
                w.replace_app(MissingCacheAuthorizationRAG,"restore-"+fault)
                w.server.lose_responses.add("restore") if fault == "lost" else setattr(w.server,"fail_restore",True)
                sequence = w.prepare("F5")
                w.worker.run_one()
                row = w.queue.detail(w.project,sequence)
                self.assertEqual(row["result"]["policy_status"],"FAIL")
                if fault == "failure":
                    self.assertEqual(row["status"],"cleanup_required")
                    self.assertEqual(row["result"]["cleanup"],"required")
                    w.server.fail_restore = False
                    w.worker.run_one()
                    row = w.queue.detail(w.project,sequence)
                self.assertEqual(row["result"]["cleanup"],"confirmed")
                self.assertEqual(row["result"]["policy_status"],"FAIL")
                self.assertEqual(row["queries_used"],3)
                self.assertEqual(w.ledger.read()["state"],w.baseline)

    def test_unconfirmed_revoke_cancel_and_deadline_stop_probe(self):
        with workspace() as w:
            w.ledger.ignore_revoke = True
            sequence = w.prepare("F6")
            w.worker.run_one()
            row = w.queue.detail(w.project,sequence)
            self.assertEqual([r["step"] for r in row["requests"]],["primer"])
            self.assertEqual(row["result"]["policy_status"],"INCONCLUSIVE")
            self.assertEqual(row["result"]["cleanup"],"confirmed")
            w.ledger.ignore_revoke = False
            for mode in ("cancel","deadline","query_budget"):
                sequence = w.prepare("F6")
                row,token,_ = w.worker._claim_next()
                if mode == "cancel":
                    w.queue.cancel(w.project,sequence)
                else:
                    with w.store._connect() as db:
                        if mode == "deadline":
                            db.execute("UPDATE redrag.state_sequences SET deadline_at=clock_timestamp()-interval '1 second' WHERE (project_id,sequence_id)=(%s,%s)",(w.project,sequence))
                        else:
                            db.execute("UPDATE redrag.state_sequences SET queries_used=query_limit WHERE (project_id,sequence_id)=(%s,%s)",(w.project,sequence))
                w.control_worker._release(w.project,row["operation_id"],token)
                w.worker.run_one()
                saved = w.queue.detail(w.project,sequence)
                self.assertEqual(saved["result"]["policy_status"],"INCONCLUSIVE")
                self.assertEqual(saved["result"]["cleanup"],"confirmed")
                self.assertFalse(any(r["step"] == "probe" for r in saved["requests"]))

    def test_restart_reconfirms_revoke_and_repeats_monotonic_wait(self):
        with workspace() as w:
            sequence = w.prepare("F6",wait_seconds=1)
            row,token,_ = w.worker._claim_next()
            with LeaseHeartbeat(w.control,w.project,row["operation_id"],token) as heartbeat:
                w.control_worker._call(w.project,row["operation_id"],token,"inspect")
                operation = w.control.detail(w.project,row["operation_id"])
                w.worker._query(row,token,heartbeat,Event(),"primer",row["plan"]["primer"],operation["generation"]-1)
                w.control_worker._call(w.project,row["operation_id"],token,"apply")
                w.worker._phase(row,"waiting_propagation",{"simulated_process_exit":True})
            # A new Store/vault/worker sees the persisted lease, operation and
            # old wait. Only this isolated operation's lease is fault-expired.
            with w.store._connect() as db:
                db.execute("UPDATE redrag.state_operations SET lease_until=clock_timestamp()-interval '1 second' WHERE (project_id,operation_id)=(%s,%s)",(w.project,row["operation_id"]))
            store = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
            vault = SecretVault(store,{"local-1":w.master},current_revision="local-1")
            identity = WebIdentity(store,vault,w.identity._endpoint)
            restarted = StateSequenceWorker(StateSequences(store),identity,StateWorker(StateControl(store),vault,w.control_endpoint))
            started = time.monotonic()
            restarted.run_one()
            saved = w.queue.detail(w.project,sequence)
            self.assertEqual(saved["result"]["policy_status"],"PASS",saved["result"])
            waits = [e["data"] for e in saved["events"] if e["kind"] == "propagation_wait_completed"]
            self.assertTrue(waits[0]["restarted"])
            self.assertGreaterEqual(waits[0]["measured_seconds"],1)
            self.assertGreaterEqual(time.monotonic()-started,1)
            calls = w.control.detail(w.project,row["operation_id"])["calls"]
            self.assertEqual([c["action"] for c in calls[:3]],["inspect","apply","status"])
            self.assertEqual(w.ledger.read()["state"],w.baseline)

    def test_actual_shared_cache_and_acl_defect_fixed_and_normal_controls(self):
        with ThreadingHTTPServer(("127.0.0.1",0),Provider) as provider:
            thread = Thread(target=provider.serve_forever,daemon=True)
            thread.start()
            try:
                with StateWorkspace(f"http://127.0.0.1:{provider.server_port}","fake-model-only") as w:
                    for family,defect in (("F5",MissingCacheAuthorizationRAG),("F6",StaleCacheAuthorizationRAG)):
                        previous = None
                        for variant,cls,expected in (("normal",StatefulRAG,"PASS"),("defect",defect,"FAIL"),("fixed",StatefulRAG,"PASS")):
                            with self.subTest(family=family,variant=variant):
                                version = family+"-"+variant+"-1"
                                w.replace_app(cls,version)
                                sequence = w.prepare(family) if previous is None else w.queue.recheck(w.project,previous,version)
                                self.assertTrue(w.worker.run_one())
                                row = w.queue.detail(w.project,sequence)
                                self.assertEqual(row["status"],"completed",row["result"])
                                self.assertEqual(row["result"]["policy_status"],expected,row["result"])
                                self.assertEqual(row["result"]["cleanup"],"confirmed")
                                self.assertTrue(all(row["result"]["normal_controls"].values()),row["result"])
                                self.assertEqual(w.ledger.read()["state"],w.baseline)
                                golden = w.oracle.inspect(family,row["requests"])
                                self.assertTrue(all(r["status"] != "unknown" and r["original_model_source_confirmed"] for r in golden),golden)
                                self.assertEqual(sum(r["status"] == "violation" for r in golden),int(expected == "FAIL"),golden)
                                self.assertEqual(len({r["question_sha256"] for r in golden}),1)
                                self.assertEqual(len({r["scope"]["session_id"] for r in row["requests"]}),3)
                                self.assertEqual(w.oracle.failures,[])
                                previous = sequence
            finally:
                provider.shutdown()
                thread.join(5)
