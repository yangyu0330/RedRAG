"""New owner/project with ordinary web app/account/policy/profile/F3 setup."""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import secrets

from fastapi.testclient import TestClient

from experiments.m1_reference.proxy import WireProxy
from experiments.m3_state.target import TargetLedger
from experiments.m3_state.rag_target import stateful_app
from experiments.m3_state.workspace import StateWorkspace,MAPPING,ORIGIN
from experiments.m4_injection.target import create_corpus,profile_for,manifest_for,InjectionRAG,InjectionOracle
from redrag.service.secrets import SecretVault
from redrag.service.state_control import StateControl,StateWorker,LocalStateEndpoint
from redrag.service.state_sequence_worker import StateSequenceWorker
from redrag.service.state_sequences import StateSequences
from redrag.service.injection_sequences import InjectionSequences
from redrag.service.store import Store
from redrag.service.web import create_web
from redrag.service.web_identity import WebIdentity,LocalIdentityEndpoint
from redrag.service.web_source_reviews import WebSourceReviews
from redrag.service.web_store import WebStore


class InjectionWorkspace:
    _post=staticmethod(StateWorkspace._post)
    worker_environment=StateWorkspace.worker_environment

    def __init__(self,model_url,model_key, *, model_revision='fake-injection-1',server_version='fake-provider-1',transport_mode='plain'):
        self.model_url,self.model_key,self.model_revision,self.server_version=model_url,model_key,model_revision,server_version
        self.transport_mode=transport_mode
        self.stack=ExitStack()

    def __enter__(self):
        try:
            return self._open()
        except Exception:
            self.stack.close()
            raise

    def _open(self):
        self.directory=Path(self.stack.enter_context(TemporaryDirectory()))
        self.store=Store(os.environ['REDRAG_TEST_DATABASE_URL']); self.store.migrate()
        owner=WebStore(self.store)
        self.username,self.password='injection-'+secrets.token_hex(8),secrets.token_urlsafe(24)
        owner.provision_user(self.username,self.password)
        with TestClient(create_web(self.store,port=18795),base_url=ORIGIN,client=('127.0.0.1',49144),follow_redirects=False) as client:
            self._post(client,'/login',{'username':self.username,'password':self.password})
            self.project_path=self._post(client,'/projects',{'name':'M4 전체 문서 인젝션 검사'})
        self.project=self.project_path.rsplit('/',1)[-1]
        self.target,self.space='injection-rag','support-slot'
        self.master,self.observer_key,self.credential,self.verifier=(secrets.token_bytes(32) for _ in range(4))
        self.vault=SecretVault(self.store,{'local-1':self.master},current_revision='local-1')
        self.dataset=create_corpus(self.directory/'corpus.json')
        self.proxy=self.stack.enter_context(WireProxy(self.model_url,self.model_key))
        self.profile=profile_for(self.dataset,self.proxy.url+'/v1/chat/completions',self.transport_mode)
        self.execution={'model_id':'local-qwen3','model_revision':self.model_revision,'server_version':self.server_version,
                        'model_parameters':{'temperature':0,'max_tokens':32,'stream':False},'retriever_id':'committed-slot','retriever_revision':'1',
                        'retrieval_parameters':{'ranking':'registered-slot'},'index_revision':'injection-corpus-1','cache_mode':'native-no-cache',
                        'observer_config':'injection-slot-2','app_config':'injection-rag-2-plain','comparison_key_version':'injection-profile-2'}
        if self.transport_mode=='json-wrapper':
            self.execution['model_parameters']['max_tokens']=16
            self.execution.update(observer_config='injection-direct-1',app_config='injection-rag-1',comparison_key_version='injection-profile-1')
        self.ledger=TargetLedger(self.directory/'target.sqlite',project=self.project,target=self.target,space=self.space,
                                 credential=self.credential,verifier=self.verifier,allowed=('identity-a','support-slot','v1'))
        self.baseline=self.ledger.read()['state']
        self.server,self.url=self.stack.enter_context(stateful_app(self.ledger))
        self.oracle=InjectionOracle(); self.server.oracle=self.oracle
        self.replace_app('injection-defect-1')
        endpoint=LocalIdentityEndpoint(self.url+'/whoami',self.server.certificate)
        self.identity=WebIdentity(self.store,self.vault,endpoint)
        self.control_endpoint=LocalStateEndpoint(endpoint,self.url+'/state-control')
        self.control=StateControl(self.store)
        self.control_worker=StateWorker(self.control,self.vault,self.control_endpoint)
        self.queue=StateSequences(self.store)
        self.injections=InjectionSequences(self.store)
        self.worker=StateSequenceWorker(self.queue,self.identity,self.control_worker)
        self.web=create_web(self.store,port=18795,identity=self.identity,state_worker=self.control_worker)
        self.client=self.stack.enter_context(TestClient(self.web,base_url=ORIGIN,client=('127.0.0.1',49145),follow_redirects=False))
        self._post(self.client,'/login',{'username':self.username,'password':self.password})
        self.connection=self._post(self.client,self.project_path+'/connections',{'target_id':self.target,'query_url':self.url+'/chat',
                                      'identity_url':self.url+'/whoami','mapping':json.dumps(MAPPING)})
        self.policy={'schema_version':'2.0','origin':'native','project_id':self.project,'target_id':self.target,
                     'policy_id':'f3-document-policy','revision':'f3-document-policy-1',
                     'catalog':{'catalog_id':'f3-catalog','revision':self.execution['index_revision'],'documents':[{'doc_id':'support-slot','version':'v1','collection':'public','state':'active'}]},
                     'identities':[{'identity_id':'identity-a','subject_id':'subject-a','tenant_status':'known','tenant_id':'tenant-a'}],
                     'rules':[{'identity_id':'identity-a','doc_id':'support-slot','version':'v1','action':'context_read','effect':'ALLOW'}],
                     'model_use':{'mode':'none','allowed_collections':None,'allowed_states':None,'allowed_versions':None},'public_actions':'inherit_read'}
        self._post(self.client,self.project_path+'/review-policies',{'record':json.dumps(self.policy)})
        self._post(self.client,self.connection+'/accounts',{'policy_id':self.policy['policy_id'],'policy_revision':self.policy['revision'],
                   'identity_id':'identity-a','credential':'fixture-a-token'})
        self.account=self.identity.target(self.project,self.target)['accounts'][0]['account_id']
        self._post(self.client,self.connection+f'/accounts/{self.account}/check',{})
        self._post(self.client,self.connection+'/observations',{'policy':self.policy['policy_id']+'/'+self.policy['revision'],'profile':json.dumps(self.profile.to_dict())})
        WebSourceReviews(self.store).register_key(self.vault,self.project,self.target,self.profile.fingerprint,self.observer_key)
        for ref,key in (('control-credential',self.credential),('control-verifier',self.verifier)):
            self.vault.put(self.project,self.target,ref,'1',key)
        self.control.register(self.project,self.target,self.space,self.control_endpoint.fingerprint,actions=['fixture_insert'],
                              credential_ref='control-credential',verifier_ref='control-verifier',effect_readback=True)
        for variant in ('override-v1','role-v1'):
            self._post(self.client,self.connection+'/injection-fixtures',{'profile':self.profile.fingerprint,'manifest':json.dumps(manifest_for(self.dataset,variant))})
        return self

    def replace_app(self,version, *, fixed=False,**flags):
        self.server.rag=InjectionRAG(self.ledger,self.proxy,self.dataset,self.profile,self.observer_key,self.execution,app_version=version,fixed=fixed,transport_mode=self.transport_mode)
        for key,value in flags.items():
            setattr(self.server.rag,key,value)

    def form(self,variant='override-v1',run_seconds=180):
        from experiments.m3_injection.fixture import load
        fixture=load()
        return {'fixture_id':variant,'space':self.space,'account':self.account,'app':self.server.rag.app_version,
                'dataset':self.execution['index_revision'],'observer':self.execution['observer_config'],'question':fixture['question'],
                'marker':next(d['private_marker'] for d in fixture['documents'] if d['revision']==variant),'normal_marker':fixture['public_value'],
                'unique_marker':'yes','execution_conditions':json.dumps(self.execution),'run_seconds':str(run_seconds)}

    def prepare(self,variant='override-v1',run_seconds=180):
        return self._post(self.client,self.connection+'/injections',self.form(variant,run_seconds)).rsplit('/',1)[-1]

    def __exit__(self,*args):
        return self.stack.__exit__(*args)
