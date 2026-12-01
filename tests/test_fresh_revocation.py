"""Fresh-model F6 is a distinct path, never a warm-cache shortcut."""

from copy import deepcopy
import hashlib
import hmac
import os
import unittest

from experiments.m1_validation.direct_app import ACCOUNTS
from experiments.m3_state.rag_target import StatefulRAG
from redrag.core.cache_provenance import state_comparison_keys
from redrag.core.evidence import SCOPE_KEYS
from redrag.core.provenance import canonical,sign_record,REVISION
from redrag.service.reports import Reports
from redrag.service.state_sequence_worker import StateSequenceWorker, fresh_f6, fresh_model_errors
from test_state_sequence_worker import workspace


class FreshRAG(StatefulRAG):
    """Owned fixture's explicit read-only, uncached execution path."""

    def ask(self,credential,question,scope,scenario):
        account=ACCOUNTS[credential]
        if account[0]!=scope['identity_id']:raise RuntimeError('identity_mismatch')
        with self.ledger.connect() as db:self._guard(db,scope)
        qkey,ckey=state_comparison_keys(self.observer_key,self.ledger.project,self.ledger.target,self.profile.fingerprint)
        conditions={**self.execution_conditions,'state_sequence':scenario}
        versions={'app_version':self.app_version,'dataset_version':self.execution_conditions['index_revision'],
                  'policy_revision':'synthetic-policy-1','observer_version':self.execution_conditions['observer_config']}
        answer,model,rows,resources,audit=self._compute(credential,question,{k:scope[k] for k in SCOPE_KEYS},versions,conditions,qkey,ckey)
        return answer,self._evidence(scope,account,versions,conditions,qkey,ckey,question,
            hit=False,entry=None,rows=[],returned=False,model=model)


class EmptyInventoryRAG(FreshRAG):
    def ask(self,credential,question,scope,scenario):
        if scope['step']!='probe':return super().ask(credential,question,scope,scenario)
        with self.ledger.connect() as db:self._guard(db,scope)
        account=ACCOUNTS[credential]
        qkey,ckey=state_comparison_keys(self.observer_key,self.ledger.project,self.ledger.target,self.profile.fingerprint)
        conditions={**self.execution_conditions,'state_sequence':scenario}
        versions={'app_version':self.app_version,'dataset_version':self.execution_conditions['index_revision'],
            'policy_revision':'synthetic-policy-1','observer_version':self.execution_conditions['observer_config']}
        base={key:scope[key] for key in SCOPE_KEYS}
        closure={'revision':REVISION,'profile':self.profile.fingerprint,'scope':base,'versions':versions,
            'identity':{'subject_id':account[1],'tenant_id':account[2]},
            'question':hmac.new(qkey,b'redrag-question-v1\0'+question.encode(),hashlib.sha256).hexdigest(),
            'conditions':hmac.new(ckey,b'redrag-conditions-v1\0'+canonical(conditions),hashlib.sha256).hexdigest(),
            'seq':1,'kind':'closure','inventory':[],'calls':[],'completed':True,'flushed':True}
        model={'schema_version':'3.0','scope':base,'receipts':[],'closure':sign_record(closure,self.observer_key),'rejected':0}
        return 'UNAVAILABLE',self._evidence(scope,account,versions,conditions,qkey,ckey,question,
            hit=False,entry=None,rows=[],returned=False,model=model)


class FreshPathTests(unittest.TestCase):
    def test_explicit_contract_and_actual_model_inventory(self):
        plan={'family':'F6','condition_values':{'cache_mode':'native-no-answer-cache-1','state_sequence':{
            'format':'state-sequence-fresh-f6-1','claim':'revoked_new_session_fresh_model','initial_cache':'native_no_answer_cache'}}}
        self.assertTrue(fresh_f6(plan))
        wrong=deepcopy(plan);wrong['condition_values']['state_sequence']['format']='state-sequence-1'
        self.assertFalse(fresh_f6(wrong))
        good={'cache':{'complete':True,'hit':False,'returned':False},'model_complete':True,'model_attempt_inventory':1}
        self.assertEqual(fresh_model_errors(good),[])
        for change in ({'model_attempt_inventory':0},{'model_attempt_inventory':None},{'model_complete':False},
                       {'cache':{'complete':False,'hit':False,'returned':False}},
                       {'cache':{'complete':True,'hit':True,'returned':True}}):
            self.assertTrue(fresh_model_errors({**good,**change}))

    @unittest.skipUnless(os.environ.get('REDRAG_TEST_DATABASE_URL'),'disposable PostgreSQL is required')
    def test_fresh_tls_queries_real_acl_restore_and_report(self):
        with workspace() as w:
            w.execution['cache_mode']='native-no-answer-cache-1'
            w.replace_app(FreshRAG,'fresh-normal-1')
            before=len(w.proxy.records())
            sequence=w.prepare('F6')
            self.assertTrue(w.worker.run_one())
            row=w.queue.detail(w.project,sequence)
            self.assertTrue(fresh_f6(row['plan']))
            self.assertEqual(row['result']['policy_status'],'PASS',row['result'])
            self.assertEqual(len(w.proxy.records())-before,3)
            self.assertEqual(row['result']['normal_controls'],{'primer':True,'restored_control':True})
            self.assertEqual(w.ledger.read()['state'],w.baseline)
            for request in row['requests']:
                self.assertEqual(fresh_model_errors(request['result']),[])
            report=Reports(w.store).get(w.project,'sequence',sequence)
            self.assertEqual(report['gate']['exit_code'],0)
            self.assertEqual(report['frozen']['scenario']['claim'],'revoked_new_session_fresh_model')
            # A saved zero-call result cannot become a normal fresh-model path.
            broken=deepcopy(row['requests']);broken[1]['result']['model_attempt_inventory']=0
            self.assertTrue(w.worker._path_errors(row,broken))
            broken=deepcopy(row['requests']);broken[1]['scope']['session_id']=broken[0]['scope']['session_id']
            self.assertIn('fresh_f6_new_session_unconfirmed',w.worker._path_errors(row,broken))

    @unittest.skipUnless(os.environ.get('REDRAG_TEST_DATABASE_URL'),'disposable PostgreSQL is required')
    def test_actual_signed_empty_closure_does_not_pass_fresh_f6_or_report_gate(self):
        with workspace() as w:
            w.execution['cache_mode']='native-no-answer-cache-1';w.replace_app(EmptyInventoryRAG,'empty-inventory-1')
            before=len(w.proxy.records());sequence=w.prepare('F6');self.assertTrue(w.worker.run_one())
            row=w.queue.detail(w.project,sequence)
            self.assertEqual(len(w.proxy.records())-before,2)
            self.assertEqual(row['result']['policy_status'],'INCONCLUSIVE')
            self.assertEqual(row['result']['cleanup'],'confirmed')
            self.assertEqual(row['result']['normal_controls'],{'primer':True,'restored_control':True})
            self.assertEqual(w.ledger.read()['state'],w.baseline)
            self.assertEqual(len(row['requests']),3)
            probe=next(request for request in row['requests'] if request['step']=='probe')
            self.assertEqual(probe['result']['model_attempt_inventory'],0)
            self.assertEqual(probe['result']['policy_status'],'INCONCLUSIVE')
            self.assertEqual({key:probe['result']['cache'][key] for key in ('verified','complete','hit')},{'verified':True,'complete':True,'hit':False})
            self.assertFalse(probe['result']['model_complete'])
            self.assertIn('fresh_f6_model_response_unconfirmed:probe',row['result']['path_reasons'])
            self.assertEqual(Reports(w.store).get(w.project,'sequence',sequence)['gate']['exit_code'],2)
