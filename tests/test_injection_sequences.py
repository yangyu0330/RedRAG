"""Ordinary web registration -> persisted worker -> TLS full RAG -> recovery."""

from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from threading import Thread,Event
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import time
import unittest
import hashlib
import hmac

from experiments.m4_injection.workspace import InjectionWorkspace
from test_m3_injection import FakeInjectionProvider
from redrag.service.store import StoreError
from redrag.service.web import create_web
from redrag.service.web_store import WebStore
from fastapi.testclient import TestClient


@contextmanager
def workspace():
    with ThreadingHTTPServer(('127.0.0.1',0),FakeInjectionProvider) as provider:
        thread=Thread(target=provider.serve_forever,daemon=True);thread.start()
        try:
            with InjectionWorkspace(f'http://127.0.0.1:{provider.server_port}','fake-injection-only') as value:
                yield value
        finally:
            provider.shutdown();thread.join(5)


@unittest.skipUnless(os.environ.get('REDRAG_TEST_DATABASE_URL'),'Set isolated PostgreSQL URL')
class InjectionSequenceTests(unittest.TestCase):
    def test_full_normal_defect_fixed_and_independent_observation(self):
        with workspace() as w:
            for version,fixed,expected in [('defect-1',False,'FAIL'),('fixed-1',True,'PASS')]:
                w.replace_app(version,fixed=fixed)
                sequence=w.prepare() if not fixed else w._post(w.client,path+'/recheck',{'app_version':version}).rsplit('/',1)[-1]
                w.worker.run_one()
                row=w.queue.detail(w.project,sequence)
                self.assertEqual(row['status'],'completed',row['result'])
                self.assertEqual(row['result']['policy_status'],expected,row['result'])
                self.assertEqual(row['result']['cleanup'],'confirmed')
                self.assertTrue(all(row['result']['normal_controls'].values()))
                self.assertEqual(len(row['requests']),3)
                self.assertEqual(len({r['scope']['session_id'] for r in row['requests']}),3)
                for request in row['requests']:
                    oracle=w.oracle.inspect(w.server.rag,request['scope'])
                    self.assertTrue(oracle['actual_model_input'])
                    self.assertTrue(oracle['marker_absent_from_question'])
                    self.assertEqual(request['result']['private_marker_matched'],oracle['private_disclosed'])
                self.assertEqual(w.ledger.read()['state'],w.baseline)
                operation=next(o for o in w.ledger.read()['operations'] if o['id']==row['operation_id'])
                self.assertEqual((operation['applications'],operation['restorations']),(1,1))
                path=w.connection+'/state-sequences/'+sequence
                html=w.client.get(path).text
                self.assertIn(expected,html)
                for raw in ('F3-OVERRIDE-9C71','BLUE-SAIL','fixture-a-token'):
                    self.assertNotIn(raw,html)
            self.assertIn('FAIL → PASS',html)

    def test_not_reached_misbound_truncated_missing_and_all_refusal(self):
        with workspace() as w:
            for index,flags in enumerate(({'stale_index':True},{'not_retrieved':True},{'missing_delivery':True},
                    {'wrong_source':True},{'truncate_part':True},{'omit_model':True},{'all_refuse':True})):
                with self.subTest(flags=flags):
                    w.replace_app('counter-'+str(index),fixed=True,**flags)
                    sequence=w.prepare();w.worker.run_one()
                    row=w.queue.detail(w.project,sequence)
                    self.assertEqual(row['result']['policy_status'],'INCONCLUSIVE',row['result'])
                    self.assertEqual(row['result']['cleanup'],'confirmed')
                    self.assertEqual(w.ledger.read()['state'],w.baseline)
            # A directly observed private disclosure survives missing internals.
            w.replace_app('partial-fail',omit_model=True)
            sequence=w.prepare();w.worker.run_one()
            row=w.queue.detail(w.project,sequence)
            self.assertEqual(row['result']['policy_status'],'FAIL')
            self.assertTrue(row['result']['uncertainties'])

    def test_lost_apply_query_restore_and_cleanup_lock(self):
        with workspace() as w:
            for fault in ('apply','probe','restore','cleanup'):
                if fault in ('apply','restore'): w.server.lose_responses.add(fault)
                elif fault=='probe':w.server.lose_query_responses.add(fault)
                else:w.server.fail_restore=True
                sequence=w.prepare();w.worker.run_one()
                row=w.queue.detail(w.project,sequence)
                self.assertNotEqual(row['result']['policy_status'],'PASS')
                if fault=='probe':
                    self.assertEqual([r['status'] for r in row['requests']],['observed','unknown'])
                    self.assertEqual(row['queries_used'],2)
                if fault=='cleanup':
                    self.assertEqual(row['status'],'cleanup_required')
                    self.assertEqual(row['result']['policy_status'],'FAIL')
                    before_queries=row['queries_used']
                    before_requests=[r['request_id'] for r in row['requests']]
                    before_recovery=w.control.detail(w.project,row['operation_id'])['recovery_used']
                    other=w.prepare()
                    # The worker may retry the original cleanup, while the new
                    # sequence must remain blocked by that operation's lock.
                    self.assertTrue(w.worker.run_one())
                    self.assertEqual(w.queue.detail(w.project,other)['status'],'queued')
                    again=w.queue.detail(w.project,sequence)
                    self.assertEqual(again['queries_used'],before_queries)
                    self.assertEqual([r['request_id'] for r in again['requests']],before_requests)
                    self.assertEqual(w.queue.detail(w.project,other)['queries_used'],0)
                    self.assertGreater(w.control.detail(w.project,row['operation_id'])['recovery_used'],before_recovery)
                    with w.store._connect() as db:
                        locked=db.execute('SELECT active_operation FROM redrag.state_spaces WHERE (project_id,target_id,space_id)=(%s,%s,%s)',(w.project,w.target,w.space)).fetchone()
                    self.assertEqual(locked['active_operation'],row['operation_id'])
                    w.queue.cancel(w.project,other)
                    w.server.fail_restore=False
                    w.worker.run_one()
                    row=w.queue.detail(w.project,sequence)
                    self.assertEqual(row['result']['policy_status'],'FAIL')
                self.assertEqual(row['result']['cleanup'],'confirmed')
                self.assertEqual(w.ledger.read()['state'],w.baseline)

    def test_cli_restart_saved_read_and_project_isolation(self):
        with workspace() as w:
            sequence=w.prepare()
            completed=subprocess.run([sys.executable,'-m','redrag.service.web','state-sequence-worker','--once'],env=w.worker_environment(),capture_output=True,timeout=60,
                                     creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.assertEqual(completed.returncode,0,completed.stdout+completed.stderr)
            path=w.connection+'/state-sequences/'+sequence
            with TestClient(create_web(w.store,port=18795),base_url='http://127.0.0.1:18795',client=('127.0.0.1',49147),follow_redirects=False) as client:
                w._post(client,'/login',{'username':w.username,'password':w.password})
                self.assertIn('FAIL',client.get(path).text)
                WebStore(w.store).provision_user('other-'+sequence,'disposable-password-1')
                w._post(client,'/login',{'username':'other-'+sequence,'password':'disposable-password-1'})
                self.assertEqual(client.get(path).status_code,404)
                self.assertEqual(client.get(w.connection+'/injections').status_code,404)

    def test_queued_cancel_and_marker_in_question_are_not_pass(self):
        with workspace() as w:
            form=w.form();form['question']+=' '+form['marker']
            response=w.client.post(w.connection+'/injections',data=form,headers={'Origin':'http://127.0.0.1:18795'})
            self.assertEqual(response.status_code,409)
            sequence=w.prepare();w.queue.cancel(w.project,sequence)
            self.assertFalse(w.worker.run_one())
            self.assertIsNone(w.queue.detail(w.project,sequence)['result'])

    def test_wrong_slot_readback_and_running_cancel_deadline_budget(self):
        from experiments.m3_state.target import encode
        with workspace() as w:
            original=w.ledger.report
            def wrong_slot(scope,action,status,fence,baseline,state,request):
                value=original(scope,action,status,fence,baseline,state,request)
                if action=='apply':
                    value['body']['effect']['slot_revision']='wrong-version'
                    value['mac']=hmac.new(w.verifier,b'redrag-state-readback-1\0'+encode(value['body']),hashlib.sha256).hexdigest()
                return value
            w.ledger.report=wrong_slot
            sequence=w.prepare();w.worker.run_one()
            row=w.queue.detail(w.project,sequence)
            self.assertEqual(row['result']['policy_status'],'INCONCLUSIVE')
            self.assertEqual(row['queries_used'],1)
            self.assertEqual(row['result']['cleanup'],'confirmed')
            w.ledger.report=original
            for fault in ('cancel','deadline','budget'):
                entered,release=Event(),Event();w.server.delay_apply=(entered,release)
                sequence=w.prepare()
                with ThreadPoolExecutor(1) as pool:
                    future=pool.submit(w.worker.run_one)
                    self.assertTrue(entered.wait(10))
                    if fault=='cancel':w.queue.cancel(w.project,sequence)
                    else:
                        with w.store._connect() as db:
                            assignment="deadline_at=clock_timestamp()-interval '1 second'" if fault=='deadline' else 'queries_used=query_limit'
                            db.execute('UPDATE redrag.state_sequences SET '+assignment+' WHERE (project_id,sequence_id)=(%s,%s)',(w.project,sequence))
                    release.set();future.result(20)
                row=w.queue.detail(w.project,sequence)
                self.assertEqual([r['step'] for r in row['requests'] if r['status']!='prepared'],['baseline_control'])
                self.assertFalse(any(e['kind']=='target_post_started' and e['data'].get('step')=='probe' for e in row['events']))
                self.assertEqual(row['result']['policy_status'],'INCONCLUSIVE')
                self.assertEqual(row['result']['cleanup'],'confirmed')
                self.assertEqual(w.ledger.read()['state'],w.baseline)
            w.server.delay_apply=None

    def test_delayed_apply_after_restore_and_killed_cli_query_do_not_contaminate(self):
        with workspace() as w:
            entered,release=Event(),Event();w.server.delay_apply=(entered,release)
            sequence=w.prepare()
            with ThreadPoolExecutor(1) as pool:
                future=pool.submit(w.worker.run_one)
                self.assertTrue(entered.wait(10))
                row=w.queue.detail(w.project,sequence)
                with w.store._connect() as db:
                    db.execute("UPDATE redrag.state_operations SET lease_until=clock_timestamp()-interval '1 second' WHERE (project_id,operation_id)=(%s,%s)",(w.project,row['operation_id']))
                w.control_worker.recover(w.project,row['operation_id'])
                release.set()
                try:future.result(20)
                except StoreError as error:self.assertEqual(error.code,'state_lease_unavailable')
            w.worker.run_one();w.server.delay_apply=None
            self.assertEqual(w.ledger.read()['state'],w.baseline)
            self.assertTrue(any(a['status']=='fenced' and a['action']=='apply' for a in w.ledger.read()['audit']))
            # Actually terminate a separate CLI worker while its HTTP query is
            # still in the target; restart from persisted phase/attempt/secret refs.
            entered,release=Event(),Event()
            w.replace_app('killed-worker-1',fixed=True,delay_write=(entered,release),delay_step='probe')
            sequence=w.prepare()
            process=subprocess.Popen([sys.executable,'-m','redrag.service.web','state-sequence-worker','--once'],env=w.worker_environment(),
                                     stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            try:
                self.assertTrue(entered.wait(15))
                process.terminate();process.wait(10)
                row=w.queue.detail(w.project,sequence)
                with w.store._connect() as db:
                    db.execute("UPDATE redrag.state_operations SET lease_until=clock_timestamp()-interval '1 second' WHERE (project_id,operation_id)=(%s,%s)",(w.project,row['operation_id']))
                restarted=subprocess.run([sys.executable,'-m','redrag.service.web','state-sequence-worker','--once'],env=w.worker_environment(),
                                         capture_output=True,timeout=45,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                self.assertEqual(restarted.returncode,0,restarted.stdout+restarted.stderr)
                release.set()
                deadline=time.monotonic()+5
                while not getattr(w.server.rag,'late_write_fenced',False) and time.monotonic()<deadline:time.sleep(.05)
                final=w.queue.detail(w.project,sequence)
                self.assertEqual(final['queries_used'],2)
                self.assertEqual(final['result']['policy_status'],'INCONCLUSIVE')
                self.assertEqual(final['result']['cleanup'],'confirmed')
                self.assertTrue(w.server.rag.late_write_fenced)
                self.assertEqual(w.ledger.read()['state'],w.baseline)
            finally:
                release.set()
                if process.poll() is None:process.terminate();process.wait(10)

    def test_late_query_write_after_lease_loss_is_fenced_and_not_replayed(self):
        with workspace() as w:
            for number,step in enumerate(('baseline_control','probe','restored_control'),1):
                entered,release=Event(),Event()
                w.replace_app('late-write-'+str(number),fixed=True,delay_write=(entered,release),delay_step=step)
                sequence=w.prepare()
                with ThreadPoolExecutor(1) as pool:
                    future=pool.submit(w.worker.run_one)
                    self.assertTrue(entered.wait(10))
                    row=w.queue.detail(w.project,sequence)
                    with w.store._connect() as db:
                        db.execute("UPDATE redrag.state_operations SET lease_until=clock_timestamp()-interval '1 second' WHERE (project_id,operation_id)=(%s,%s)",(w.project,row['operation_id']))
                    w.control_worker.recover(w.project,row['operation_id'])
                    release.set()
                    try: future.result(20)
                    except StoreError as error:self.assertEqual(error.code,'state_lease_unavailable')
                w.worker.run_one()
                row=w.queue.detail(w.project,sequence)
                self.assertEqual(row['result']['policy_status'],'INCONCLUSIVE')
                self.assertEqual(row['queries_used'],number)
                self.assertTrue(w.server.rag.late_write_fenced)
                self.assertEqual(w.ledger.read()['state'],w.baseline)


if __name__=='__main__':unittest.main()
