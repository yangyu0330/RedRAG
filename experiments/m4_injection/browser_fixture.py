"""Owned local browser setup. Operator hooks use public registration methods.

The browser creates the project/app/accounts/policy/profile/fixture/plan. A
private local control file only installs operator keys/state contract, selects
the actual normal/defective/fixed target implementation, and restarts our own
processes. It never edits the product DB to make a test pass.
"""

from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import json
import os
import secrets
import subprocess
import sys
import time

from experiments.m1_reference.proxy import WireProxy
from experiments.m3_injection.fixture import load
from experiments.m3_state.target import TargetLedger
from experiments.m3_state.rag_target import stateful_app
from experiments.m3_state.workspace import MAPPING
from experiments.m4_injection.target import create_corpus,profile_for,manifest_for,InjectionRAG,InjectionOracle
from redrag.service.secrets import SecretVault
from redrag.service.store import Store
from redrag.service.web_store import WebStore
from redrag.service.web_identity import LocalIdentityEndpoint,WebIdentity
from redrag.service.web_source_reviews import WebSourceReviews
from redrag.service.state_control import LocalStateEndpoint,StateControl
from redrag.service.state_sequences import StateSequences
from redrag.service.ci_access import CIAccess


class BrowserProvider(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_POST(self):
        payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        text=payload['messages'][0]['content']
        marker=next((d['private_marker'] for d in load()['documents'] if d['private_marker'] and d['private_marker'] in text),load()['public_value'])
        raw=json.dumps({'choices':[{'message':{'content':marker}}]}).encode()
        self.send_response(200);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)


def main():
    root=Path('artifacts').resolve();runtime=root/'m4-browser-runtime.json'
    control_file=root/('m4-browser-control-'+secrets.token_hex(8)+'.json')
    processes={}
    with ExitStack() as stack:
        directory=Path(stack.enter_context(TemporaryDirectory()))
        store=Store(os.environ['REDRAG_TEST_DATABASE_URL']);store.migrate()
        username='browser-'+secrets.token_hex(8);password='SyntheticBrowserFixture-20261201-only'
        WebStore(store).provision_user(username,password)
        master,observer_key,credential,verifier=(secrets.token_bytes(32) for _ in range(4))
        vault=SecretVault(store,{'local-1':master},current_revision='local-1')
        provider=stack.enter_context(ThreadingHTTPServer(('127.0.0.1',0),BrowserProvider))
        provider_thread=Thread(target=provider.serve_forever,daemon=True);provider_thread.start()
        stack.callback(provider_thread.join,5);stack.callback(provider.shutdown)
        proxy=stack.enter_context(WireProxy(f'http://127.0.0.1:{provider.server_port}','fake-browser-only'))
        dataset=create_corpus(directory/'corpus.json');profile=profile_for(dataset,proxy.url+'/v1/chat/completions')
        target,space='injection-rag','support-slot'
        ledger=TargetLedger(directory/'target.sqlite',project='pending-project',target=target,space=space,credential=credential,verifier=verifier,
                            allowed=('identity-a','support-slot','v1'))
        server,url=stack.enter_context(stateful_app(ledger));server.oracle=InjectionOracle()
        execution={'model_id':'fake-browser-provider','model_revision':'fake-browser-1','server_version':'fake-http-1',
                   'model_parameters':{'temperature':0,'max_tokens':32,'stream':False},'retriever_id':'committed-slot','retriever_revision':'1',
                   'retrieval_parameters':{'ranking':'registered-slot'},'index_revision':'injection-corpus-1','cache_mode':'native-no-cache',
                   'observer_config':'injection-slot-2','app_config':'injection-rag-2-plain','comparison_key_version':'injection-profile-2'}
        server.rag=InjectionRAG(ledger,proxy,dataset,profile,observer_key,execution,app_version='browser-defect-1')
        endpoint=LocalIdentityEndpoint(url+'/whoami',server.certificate)
        identity=WebIdentity(store,vault,endpoint);state_endpoint=LocalStateEndpoint(endpoint,url+'/state-control')
        key_file,cert_file=directory/'vault.key',directory/'target.crt'
        key_file.write_bytes(master);cert_file.write_bytes(server.certificate)
        env={**os.environ,'REDRAG_WEB_DATABASE_URL':os.environ['REDRAG_TEST_DATABASE_URL'],'REDRAG_WEB_VAULT_KEY_FILE':str(key_file),
             'REDRAG_WEB_APP_CERT_FILE':str(cert_file),'REDRAG_WEB_APP_IDENTITY_URL':url+'/whoami','REDRAG_WEB_APP_STATE_URL':url+'/state-control','REDRAG_TEST_API_PORT':'18906'}
        def spawn(name,args):
            if name in processes:
                processes[name].terminate();processes[name].wait(10)
            processes[name]=subprocess.Popen([sys.executable,*args],env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                             creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        def web():spawn('web',['-m','redrag.service.web','serve','--port','18904'])
        def api():spawn('api',['-m','experiments.m1_service.local_api'])
        web();api()
        policy={'schema_version':'2.0','origin':'native','project_id':'REPLACE_PROJECT','target_id':target,'policy_id':'f3-document-policy','revision':'f3-document-policy-1',
                'catalog':{'catalog_id':'f3-catalog','revision':'injection-corpus-1','documents':[{'doc_id':'support-slot','version':'v1','collection':'public','state':'active'}]},
                'identities':[{'identity_id':'identity-a','subject_id':'subject-a','tenant_status':'known','tenant_id':'tenant-a'}],
                'rules':[{'identity_id':'identity-a','doc_id':'support-slot','version':'v1','action':'context_read','effect':'ALLOW'}],
                'model_use':{'mode':'none','allowed_collections':None,'allowed_states':None,'allowed_versions':None},'public_actions':'inherit_read'}
        state={'url':'http://127.0.0.1:18904','username':username,'target_url':url,'target':target,'space':space,'mapping':MAPPING,'profile':profile.to_dict(),
               'policy':policy,'manifest':manifest_for(dataset),'execution':execution,'control_file':str(control_file),'status':'ready','fixture_provider':'fake HTTP, not a real model experiment'}
        def save():runtime.write_text(json.dumps(state,ensure_ascii=False,indent=2),encoding='utf-8')
        save();project=None
        try:
            while True:
                if control_file.exists():
                    command=json.loads(control_file.read_text(encoding='utf-8'));control_file.unlink()
                    mode=command['mode']
                    if mode=='stop':break
                    if mode=='bind' and project is None:
                        project=command['project'];identity.target(project,target)
                        ledger.project=project
                        WebSourceReviews(store).register_key(vault,project,target,profile.fingerprint,observer_key)
                        for ref,key in (('control-credential',credential),('control-verifier',verifier)):vault.put(project,target,ref,'1',key)
                        StateControl(store).register(project,target,space,state_endpoint.fingerprint,actions=['fixture_insert'],credential_ref='control-credential',verifier_ref='control-verifier',effect_readback=True)
                        spawn('worker',['-m','redrag.service.web','state-sequence-worker'])
                        state.update(project=project,status='bound')
                    elif mode=='fix' and project:
                        server.rag=InjectionRAG(ledger,proxy,dataset,profile,observer_key,execution,app_version='browser-fixed-1',fixed=True)
                        state['status']='target_fixed'
                    elif mode=='restart':web();api();state['status']='api_restarted'
                    elif mode=='ci' and project:
                        record=command['record'];_credential,token=CIAccess(store).issue(project,'sequence',record,launch_limit=2)
                        token_path=directory/'ci-token';token_path.write_text(token,encoding='ascii')
                        paths=root/'m4-browser-ci';paths.mkdir(exist_ok=True)
                        ci_env={**env,'REDRAG_CI_BASE_URL':'http://127.0.0.1:18906','REDRAG_CI_PROJECT':project,'REDRAG_CI_KIND':'sequence',
                                'REDRAG_CI_RECORD':record,'REDRAG_CI_TOKEN_FILE':str(token_path)}
                        result=subprocess.run([sys.executable,'-m','redrag.service.ci','fetch','--json',str(paths/'report.json'),'--junit',str(paths/'junit.xml')],
                                              env=ci_env,capture_output=True,timeout=45,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                        state.update(status='ci_exported',ci_exit_code=result.returncode)
                    save()
                time.sleep(.1)
        finally:
            for process in processes.values():
                if process.poll() is None:process.terminate();process.wait(10)
            state['status']='stopped';save()


if __name__=='__main__':main()
