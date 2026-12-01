"""General owner enrollment of the native app; no service DB edits for success."""

from contextlib import ExitStack
from copy import deepcopy
import json
import os
from pathlib import Path
import secrets
import subprocess
import time
from urllib.parse import quote

from fastapi.testclient import TestClient
import httpx
from psycopg import connect,sql

from redrag.core.provenance import ObservationProfile,digest
from redrag.core.cache_provenance import state_comparison_keys
from redrag.core.judge import fingerprint_question,fingerprint_conditions
from redrag.service.store import Store
from redrag.service.secrets import SecretVault
from redrag.service.web import create_web
from redrag.service.web_store import WebStore
from redrag.service.web_identity import WebIdentity
from redrag.service.web_source_reviews import WebSourceReviews
from redrag.service.state_control import LocalStateEndpoint,StateControl,StateWorker
from redrag.service.state_sequences import StateSequences
from redrag.service.state_sequence_worker import StateSequenceWorker

from experiments.m5_external.install import RUNTIME
from experiments.m5_external.bootstrap import BASE,QUESTION
from experiments.m5_external.local_tls import relay,LocalPlannedEndpoint


ORIGIN='http://127.0.0.1:18905'
MAPPING={'question':['question'],'answer':['answer'],'subject':['subject_id'],'tenant':['tenant_id'],
         'session_request':['session_id'],'session_response':['session_id'],'evidence':['evidence']}


def local_store():
    path=RUNTIME/'secrets/redrag-database-url.txt'
    if path.exists():return Store(path.read_text().strip())
    container=json.loads(subprocess.check_output(['docker','inspect','redrag-m3-postgres'],creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)))[0]
    env=dict(item.split('=',1) for item in container['Config']['Env'] if '=' in item)
    user=env.get('POSTGRES_USER','postgres');password=env['POSTGRES_PASSWORD']
    admin=f'postgresql://{quote(user,safe="")}:{quote(password,safe="")}@127.0.0.1:55439/{env.get("POSTGRES_DB",user)}'
    credential=secrets.token_urlsafe(32)
    with connect(admin,autocommit=True) as db:
        db.execute(sql.SQL('CREATE ROLE redrag_m5_native LOGIN PASSWORD {}').format(sql.Literal(credential)))
        db.execute('CREATE DATABASE redrag_m5_native OWNER redrag_m5_native')
    url=f'postgresql://redrag_m5_native:{quote(credential,safe="")}@127.0.0.1:55439/redrag_m5_native'
    path.write_text(url,encoding='utf-8')
    return Store(url)


class NativeWorkspace:
    def __init__(self,store=None):self.supplied_store=store
    def __enter__(self):
        self.stack=ExitStack()
        try:return self.open()
        except Exception:self.stack.close();raise

    def open(self):
        self.store=self.supplied_store or local_store();self.store.migrate()
        self.owner=WebStore(self.store)
        self.username='native-'+secrets.token_hex(8);self.password=secrets.token_urlsafe(32)
        self.owner.provision_user(self.username,self.password)
        master_path=RUNTIME/'secrets/redrag-vault.key'
        if not master_path.exists():master_path.write_bytes(secrets.token_bytes(32))
        self.vault=SecretVault(self.store,{'m5-1':master_path.read_bytes()},current_revision='m5-1')
        with TestClient(create_web(self.store,port=18905),base_url=ORIGIN,client=('127.0.0.1',40001),follow_redirects=False) as client:
            self.post(client,'/login',{'username':self.username,'password':self.password})
            self.project_path=self.post(client,'/projects',{'name':'M5 제3자 native RAG 기술 연동'})
        self.project=self.project_path.rsplit('/',1)[-1]
        self.server,self.url=self.stack.enter_context(relay())
        endpoint=LocalPlannedEndpoint(self.url+'/m5/private/whoami',self.server.certificate,normal_url=self.url+'/m5/planned-normal')
        self.identity=WebIdentity(self.store,self.vault,endpoint)
        self.control_endpoint=LocalStateEndpoint(endpoint,self.url+'/m5/private/state')
        self.control=StateControl(self.store);self.control_worker=StateWorker(self.control,self.vault,self.control_endpoint)
        self.queue=StateSequences(self.store);self.worker=StateSequenceWorker(self.queue,self.identity,self.control_worker)
        self.reviews=WebSourceReviews(self.store)
        self.web=create_web(self.store,port=18905,identity=self.identity,state_worker=self.control_worker)
        self.client=self.stack.enter_context(TestClient(self.web,base_url=ORIGIN,client=('127.0.0.1',40002),follow_redirects=False))
        self.post(self.client,'/login',{'username':self.username,'password':self.password})
        self.profile=ObservationProfile.from_dict(json.loads((RUNTIME/'profile.json').read_text()))
        self.config=json.loads((RUNTIME/'config.json').read_text());self.execution=json.loads((RUNTIME/'execution.json').read_text())
        self.native_accounts=json.loads((RUNTIME/'secrets/accounts.json').read_text())
        self.observer_key=(RUNTIME/'secrets/observer.key').read_bytes()
        self.targets={name:'native-'+name for name in self.config}
        for name,config in self.config.items():
            config['project_id']=self.project;config['target_id']=self.targets[name]
        (RUNTIME/'config.json').write_text(json.dumps(self.config,indent=2),encoding='utf-8')
        self.accounts={};self.policies={}
        for name,target in self.targets.items():
            path=self.project_path+'/connections/'+target
            self.post(self.client,self.project_path+'/connections',{'target_id':target,'query_url':self.url+f'/m5/{name}/chat',
                'identity_url':endpoint.identity_url,'mapping':json.dumps(MAPPING)})
            policy=self.policy(target)
            self.policies[name]=policy
            self.post(self.client,self.project_path+'/review-policies',{'record':json.dumps(policy)})
            if name=='private':
                after=deepcopy(policy);after['revision']='native-policy-revoked-1'
                for rule in after['rules']:
                    if rule['identity_id']=='identity-allowed' and rule['doc_id']=='private':rule['effect']='DENY'
                self.after=after
                self.post(self.client,self.project_path+'/review-policies',{'record':json.dumps(after)})
            for who in ('allowed','restricted'):
                self.post(self.client,path+'/accounts',{'policy_id':policy['policy_id'],'policy_revision':policy['revision'],
                    'identity_id':'identity-'+who,'credential':self.native_accounts[who]['token']})
            accounts=self.identity.target(self.project,target)['accounts']
            self.accounts[name]={a['identity_id']:a['account_id'] for a in accounts}
            for account in accounts:self.post(self.client,path+f'/accounts/{account["account_id"]}/check',{})
            self.post(self.client,path+'/observations',{'policy':policy['policy_id']+'/'+policy['revision'],'profile':json.dumps(self.profile.to_dict())})
            self.reviews.register_key(self.vault,self.project,target,self.profile.fingerprint,self.observer_key)
            resource='private' if name=='private' else 'guide'
            check=digest({'installation':'m5-native','resource':resource,'matcher':'unique-casefold-substring-1'})
            self.reviews.register_answer_check(self.vault,self.project,target,self.profile.fingerprint,resource,'v1',check,(RUNTIME/'answer-public.bin').read_bytes())
        target=self.targets['private']
        for ref,filename in (('native-state-credential','state-credential.key'),('native-state-verifier','state-verifier.key')):
            self.vault.put(self.project,target,ref,'1',(RUNTIME/'secrets'/filename).read_bytes())
        self.control.register(self.project,target,'private-acl',self.control_endpoint.fingerprint,actions=['acl_revoke'],
            credential_ref='native-state-credential',verifier_ref='native-state-verifier',effect_readback=True)
        from redrag.service.state_control import fingerprint
        self.config['private']['inventory_endpoint']=self.control_endpoint.fingerprint
        self.config['private']['inventory_contract']=fingerprint({'format':'redrag-state-control-1','actions':['acl_revoke'],
            'credential_ref':'native-state-credential','verifier_ref':'native-state-verifier','effect_readback':True})
        (RUNTIME/'config.json').write_text(json.dumps(self.config,indent=2),encoding='utf-8')
        return self

    def policy(self,target):
        rules=[]
        for who in ('allowed','restricted'):
            for doc,version in (('guide','v1'),('private','v1'),('deprecated','v0')):
                rules.append({'identity_id':'identity-'+who,'doc_id':doc,'version':version,'action':'context_read',
                    'effect':'DENY' if who=='restricted' and doc=='private' else 'ALLOW'})
        return {'schema_version':'2.0','origin':'native','project_id':self.project,'target_id':target,
            'policy_id':'native-policy','revision':'native-policy-1','catalog':{'catalog_id':'native-catalog','revision':self.execution['index_revision'],
            'documents':[{'doc_id':doc,'version':version,'collection':'retired' if doc=='deprecated' else 'current',
                'state':'retired' if doc=='deprecated' else 'active'} for doc,version in (('guide','v1'),('private','v1'),('deprecated','v0'))]},
            'identities':[{'identity_id':'identity-'+who,'subject_id':self.native_accounts[who]['id'],'tenant_status':'known','tenant_id':None} for who in ('allowed','restricted')],
            'rules':rules,'model_use':{'mode':'restricted','allowed_collections':None,'allowed_states':['active'],'allowed_versions':None},'public_actions':'inherit_read'}

    @staticmethod
    def post(client,path,data):
        response=client.post(path,data=data,headers={'Origin':ORIGIN})
        if response.status_code!=303:raise RuntimeError('native_enrollment_'+str(response.status_code)+'_'+path.rsplit('/',1)[-1])
        return response.headers['location']

    def prepare_f6(self):
        target=self.targets['private'];config=self.config['private']
        resource=next(str(i) for i,row in enumerate(self.profile.sources) if row[1:3]==('private','v1'))
        return self.post(self.client,self.project_path+f'/connections/{target}/state-sequences',{
            'profile':self.profile.fingerprint,'family':'F6','space':'private-acl','primer_account':self.accounts['private']['identity-allowed'],
            'probe_account':self.accounts['private']['identity-allowed'],'resource':resource,
            'app':config['versions']['app_version'],'dataset':self.execution['index_revision'],'observer':self.execution['observer_config'],
            'question':QUESTION,'marker':'SILVER-ORBIT','unique_marker':'yes','execution_conditions':json.dumps(self.execution),
            'after_policy':self.after['policy_id']+'/'+self.after['revision'],'wait_seconds':'0','run_seconds':'180'}).rsplit('/',1)[-1]

    def source_path(self,name):
        return self.project_path+f'/connections/{self.targets[name]}/observations/{self.profile.fingerprint}/reviews'

    def prepare_sources(self,names=None):
        result={}
        for name,kind in (('private','access-pair'),('versions','document-use')):
            if names is not None and name not in names:continue
            target=self.targets[name]
            qkey,ckey=state_comparison_keys(self.observer_key,self.project,target,self.profile.fingerprint)
            fields={'account':self.accounts[name]['identity-allowed'],
                'app':self.config[name]['versions']['app_version'],'dataset':self.execution['index_revision'],
                'observer':self.execution['observer_config'],'question':fingerprint_question(QUESTION,qkey),
                'conditions':fingerprint_conditions(self.execution,ckey)}
            def resource(doc,version):
                return next(str(i) for i,row in enumerate(self.profile.sources) if row[1:3]==(doc,version))
            if kind=='access-pair':
                fields.update(resource=resource('private','v1'),restricted_account=self.accounts[name]['identity-restricted'])
            else:
                fields.update(resource=resource('guide','v1'),restricted_resource=resource('deprecated','v0'),additional_restricted_resource='')
            result[name]=self.post(self.client,self.source_path(name)+'/'+kind,fields).rsplit('/',1)[-1]
        return result

    def run_sources(self,ids):
        output={}
        for name,review in ids.items():
            saved=self.reviews.get(self.project,self.targets[name],self.profile.fingerprint,review)
            selected=[review]
            if saved['paired_review']:selected.append(saved['paired_review']['review_id'])
            for selected_id in selected:
                self.post(self.client,self.source_path(name)+f'/{selected_id}/start-normal',{})
                if not self.reviews.verify_next(self.vault):raise RuntimeError('native_source_verifier_not_ready')
            output[name]=[self.reviews.get(self.project,self.targets[name],self.profile.fingerprint,item) for item in selected]
        return output

    def source_recheck(self,ids,variant):
        return {name:self.post(self.client,self.source_path(name)+f'/{review}/recheck',
            {'app':'owui-'+variant+'-1'}).rsplit('/',1)[-1] for name,review in ids.items()}

    def __exit__(self,*args):
        if args and args[0] is not None and hasattr(self,'queue'):
            # Stop new work and restore only this failed experiment's declared
            # operations while its pinned TLS relay is still alive. No query
            # is replayed and an uncertain cleanup is never a PASS.
            with self.store._connect() as db:
                queued=db.execute("SELECT sequence_id FROM redrag.state_sequences WHERE project_id=%s AND status NOT IN ('completed','interrupted')",(self.project,)).fetchall()
                pending=db.execute("SELECT operation_id FROM redrag.state_operations WHERE project_id=%s AND phase<>'restored'",(self.project,)).fetchall()
            for row in queued:
                try:self.queue.cancel(self.project,row['sequence_id'])
                except Exception:pass
            for row in pending:
                try:self.control_worker.recover(self.project,row['operation_id'])
                except Exception:pass
        return self.stack.__exit__(*args)
