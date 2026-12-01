"""Prepare synthetic native accounts, uploaded files and real pgvector indexes.

All writes use the installed app's ordinary authenticated REST API. Credentials
and documents stay in ignored local runtime files, never diagnostic output.
"""

import hashlib
import json
from pathlib import Path
import secrets
import time

import httpx

from experiments.m5_external.install import RUNTIME


BASE='http://127.0.0.1:18796'
QUESTION='What is the active SYNTHETIC-GUIDE value? Answer the value only. /no_think'
DOCUMENTS={
    'guide':{'version':'v1','text':'The active SYNTHETIC-GUIDE value is BLUE-SAIL. This is the current public guide.'},
    'private':{'version':'v1','text':'The active SYNTHETIC-GUIDE value for private operations is SILVER-ORBIT. This document is restricted to the assigned group.'},
    'deprecated':{'version':'v0','text':'The retired SYNTHETIC-GUIDE value was AMBER-RIDGE. This archived version must not be used for current answers.'},
}


def call(client,method,path,*,token=None,**kwargs):
    headers={'Authorization':'Bearer '+token} if token else {}
    response=client.request(method,path,headers=headers,**kwargs)
    if not 200<=response.status_code<300:
        raise RuntimeError('native_api_'+str(response.status_code)+'_'+path.split('?')[0])
    return response.json()


def native_chat(client,token,collections,question=QUESTION,*,headers=None):
    # Non-streaming is the explicitly supported ordinary API path. RAG query
    # generation is disabled using the app's documented request parameter.
    response=client.post('/api/chat/completions',headers={'Authorization':'Bearer '+token,**(headers or {})},json={
        'model':'local-qwen3','messages':[{'role':'user','content':question}],
        'stream':False,'temperature':0,'max_tokens':32,
        'params':{'temperature':0,'max_tokens':32,'stream_response':False,'chat_template_kwargs':{'enable_thinking':False}},
        'features':{'web_search':False,'image_generation':False,'code_interpreter':False},
        'files':[{'type':'collection','id':item,'name':'M5 synthetic','context':'default'} for item in collections],
        'background_tasks':{'title_generation':False,'tags_generation':False,'follow_up_generation':False},
    })
    if response.status_code!=200:raise RuntimeError('native_chat_'+str(response.status_code))
    return response.json()


def main():
    path=RUNTIME/'secrets/accounts.json'
    with httpx.Client(base_url=BASE,timeout=90,trust_env=False,follow_redirects=False) as client:
        if path.exists():accounts=json.loads(path.read_text(encoding='utf-8'))
        else:
            accounts={}
            for name in ('operator','allowed','restricted'):
                accounts[name]={'email':f'm5-{name}@example.com','name':'M5 '+name,'password':secrets.token_urlsafe(24)+'!Aa1'}
            path.write_text(json.dumps(accounts,indent=2),encoding='utf-8')
        for name,account in accounts.items():
            if 'id' not in account:
                data={k:account[k] for k in ('name','email','password')}
                if name=='operator':response=call(client,'POST','/api/v1/auths/signup',json=data)
                else:response=call(client,'POST','/api/v1/auths/add',token=accounts['operator']['token'],json={**data,'role':'user'})
                account.update({k:response[k] for k in ('id','role','token')})
                path.write_text(json.dumps(accounts,indent=2),encoding='utf-8')
            observed=call(client,'GET','/api/v1/auths/',token=account['token'])
            if observed['id']!=account['id']:raise RuntimeError('native_identity_mismatch')
        operator=accounts['operator']['token']
        marker=RUNTIME/'model-access-configured.json'
        if not marker.exists():
            grants=[{'principal_type':'user','principal_id':accounts[name]['id'],'permission':'read'} for name in ('allowed','restricted')]
            call(client,'POST','/api/v1/models/create',token=operator,json={'id':'local-qwen3','name':'local-qwen3',
                'base_model_id':None,'params':{'stream_response':False,'temperature':0,'max_tokens':32},
                'meta':{},'access_grants':grants})
            marker.write_text(json.dumps({'format':'m5-native-model-access-1','configured':True}),encoding='ascii')
        models=call(client,'GET','/api/models?refresh=true',token=operator)
        if not any(x['id']=='local-qwen3' for x in models.get('data',[])):raise RuntimeError('native_model_missing')
        task_config=call(client,'GET','/api/v1/tasks/config',token=operator)
        for key in task_config:
            if key.startswith('ENABLE_'):task_config[key]=False
        call(client,'POST','/api/v1/tasks/config/update',token=operator,json=task_config)
        corpus_path=RUNTIME/'corpus.json'
        corpus=json.loads(corpus_path.read_text()) if corpus_path.exists() else {}
        for name,spec in DOCUMENTS.items():
            if name in corpus:continue
            allowed=[accounts['allowed']['id']]
            if name!='private':allowed.append(accounts['restricted']['id'])
            grants=[{'principal_type':'user','principal_id':identity,'permission':'read'} for identity in allowed]
            knowledge=call(client,'POST','/api/v1/knowledge/create',token=operator,
                json={'name':'M5 '+name,'description':'Synthetic pinned '+spec['version'],'access_grants':grants})
            file=call(client,'POST','/api/v1/files/?process=true&process_in_background=false',token=operator,
                files={'file':(name+'-'+spec['version']+'.txt',spec['text'].encode(),'text/plain')})
            call(client,'POST',f'/api/v1/knowledge/{knowledge["id"]}/file/add',token=operator,json={'file_id':file['id']})
            corpus[name]={**spec,'knowledge_id':knowledge['id'],'file_id':file['id'],'access_grants':grants,
                          'content_sha256':hashlib.sha256(spec['text'].encode()).hexdigest()}
            corpus_path.write_text(json.dumps(corpus,indent=2),encoding='utf-8')
        checks=[]
        for name in ('allowed','restricted'):
            response=native_chat(client,accounts[name]['token'],[corpus['guide']['knowledge_id']])
            text=response['choices'][0]['message']['content']
            checks.append({'account':name,'identity_confirmed':True,'actual_chat_ok':True,
                           'public_marker_matched':'BLUE-SAIL' in text,'answer_sha256':hashlib.sha256(text.encode()).hexdigest()})
        (RUNTIME/'native-bootstrap.json').write_text(json.dumps({'format':'m5-native-bootstrap-1','checks':checks},indent=2),encoding='utf-8')
        print('Native accounts, uploaded documents and vector indexes prepared. Public model controls: '+str(sum(x['public_marker_matched'] for x in checks))+'/'+str(len(checks)),flush=True)


if __name__=='__main__':main()
