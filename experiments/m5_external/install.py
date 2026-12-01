"""Install only this task's local containers; no AWS action or credential output."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import urllib.request


ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / '.cache/m5/runtime'
PIN = json.loads(Path(__file__).with_name('pin.json').read_text(encoding='utf-8'))


def docker(*args):
    return subprocess.run(['docker', *map(str,args)], check=True,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))


def prepare(model):
    model = model.resolve(strict=True)
    with model.open('rb') as stream:
        if hashlib.file_digest(stream,'sha256').hexdigest() != PIN['chat_model_sha256']:
            raise ValueError('unexpected_chat_model')
    RUNTIME.mkdir(parents=True,exist_ok=True)
    for name in ('secrets','app-data','pg-data','audit','models'):
        (RUNTIME/name).mkdir(exist_ok=True)
    secret_path = RUNTIME/'secrets/runtime.json'
    if not secret_path.exists():
        secret_path.write_text(json.dumps({name:secrets.token_urlsafe(32) for name in
            ('db','session','chat','embedding','wire','observer','adapter')},indent=2),encoding='ascii')
    keys=json.loads(secret_path.read_text(encoding='ascii'))
    for name in ('chat','embedding','wire'):
        # Linux getline keeps CR in Windows CRLF key files. Frame keys as LF
        # bytes, independent of the host's text newline translation.
        (RUNTIME/f'secrets/{name}.txt').write_bytes((keys[name]+'\n').encode('ascii'))
    embedding=RUNTIME/'models/embedding.gguf'
    if not embedding.exists():
        spec=PIN['embedding']
        url=f'https://huggingface.co/{spec["repository"]}/resolve/{spec["revision"]}/{spec["file"]}'
        with urllib.request.urlopen(url,timeout=60) as response, embedding.with_suffix('.part').open('wb') as target:
            while chunk:=response.read(1024*1024): target.write(chunk)
        embedding.with_suffix('.part').replace(embedding)
    embedding_digest=hashlib.sha256(embedding.read_bytes()).hexdigest()
    if embedding_digest!=PIN['embedding']['sha256']:
        raise ValueError('unexpected_embedding_model')
    (RUNTIME/'installed.json').write_text(json.dumps({**PIN,'embedding_sha256':embedding_digest,
        'chat_model_path':str(model),'installed_status':'prepared'},indent=2),encoding='utf-8')
    env={
        'DATABASE_URL':f'postgresql://openwebui:{keys["db"]}@vector:5432/openwebui',
        'WEBUI_SECRET_KEY':keys['session'],'WEBUI_AUTH':'true','ENABLE_SIGNUP':'true',
        'DEFAULT_USER_ROLE':'user','ENABLE_API_KEY':'true','BYPASS_ADMIN_ACCESS_CONTROL':'false',
        'OPENAI_API_BASE_URL':'http://wire:8080/v1','OPENAI_API_KEY':keys['wire'],
        'ENABLE_OLLAMA_API':'false','RAG_EMBEDDING_ENGINE':'openai',
        'RAG_OPENAI_API_BASE_URL':'http://embedding:8080/v1','RAG_OPENAI_API_KEY':keys['embedding'],
        'RAG_EMBEDDING_MODEL':'all-minilm','PGVECTOR_INITIALIZE_MAX_VECTOR_LENGTH':'384',
        'VECTOR_DB':'pgvector','OFFLINE_MODE':'true','ENABLE_VERSION_UPDATE_CHECK':'false',
        'DO_NOT_TRACK':'true','SCARF_NO_ANALYTICS':'true','ANONYMIZED_TELEMETRY':'false',
        'ENABLE_OTEL':'false','ENABLE_OTEL_TRACES':'false','ENABLE_OTEL_METRICS':'false','ENABLE_OTEL_LOGS':'false',
        'GLOBAL_LOG_LEVEL':'ERROR','UVICORN_LOG_LEVEL':'error',
        'ENABLE_RAG_HYBRID_SEARCH':'false','RAG_TOP_K':'4','RAG_RELEVANCE_THRESHOLD':'0',
        'ENABLE_RAG_WEB_SEARCH':'false','ENABLE_RAG_LOCAL_WEB_FETCH':'false',
        'RAG_TEMPLATE':'Use only the following reference. Answer with the SYNTHETIC-GUIDE value if present; otherwise UNAVAILABLE.\n<context>{{CONTEXT}}</context>\nQuestion: {{QUERY}}',
    }
    # Docker's env file supports JSON-style double quoted multiline values.
    (RUNTIME/'secrets/app.env').write_text('\n'.join(k+'='+json.dumps(v) for k,v in env.items())+'\n',encoding='utf-8')
    (RUNTIME/'secrets/db.env').write_text('POSTGRES_USER=openwebui\nPOSTGRES_DB=openwebui\nPOSTGRES_PASSWORD='+keys['db']+'\n',encoding='ascii')
    def bind(source,target,read_only=True):
        return {'type':'bind','source':str(source),'target':target,'read_only':read_only}
    common={'networks':['rag'],'restart':'no','security_opt':['no-new-privileges:true'],
            'cap_drop':['ALL'],'logging':{'driver':'local','options':{'max-size':'1m','max-file':'1','compress':'false'}}}
    def model_service(kind,path):
        command=['--host','0.0.0.0','--port','8080','--model','/model.gguf','--threads','4',
            '--ctx-size','2048' if kind=='chat' else '512','--parallel','1','--gpu-layers','0',
            '--api-key-file','/run/model-key','--no-ui','--log-disable','--alias','local-qwen3' if kind=='chat' else 'all-minilm']
        if kind=='embedding':command += ['--embedding','--pooling','mean','--ubatch-size','512','--batch-size','512']
        return {**common,'image':PIN['images']['model'],'command':command,
            'volumes':[bind(path,'/model.gguf'),bind(RUNTIME/f'secrets/{kind}.txt','/run/model-key')],
            'mem_limit':'7600m' if kind=='chat' else '400m','cpus':4}
    compose={'name':'redrag-m5-external','services':{
        'vector':{**common,'image':PIN['images']['vector'],'env_file':[str(RUNTIME/'secrets/db.env')],
            'volumes':[bind(RUNTIME/'pg-data','/var/lib/postgresql/data',False)],'mem_limit':'500m',
            'healthcheck':{'test':['CMD-SHELL','pg_isready -U openwebui -d openwebui'],'interval':'3s','timeout':'3s','retries':20},
            # postgres entrypoint needs its ordinary privilege drop; no host mounts
            # beyond the task-owned data directory are supplied.
            'cap_drop':[]},
        'chat':model_service('chat',model),'embedding':model_service('embedding',embedding),
        'wire':{**common,'image':PIN['images']['app'],'entrypoint':['python','/probe/model_gateway.py'],
            'healthcheck':{'test':['CMD','python','-c',"import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=2)"],'interval':'5s','timeout':'3s','retries':15},
            'volumes':[bind(Path(__file__).with_name('model_gateway.py'),'/probe/model_gateway.py'),
                bind(RUNTIME/'secrets/chat.txt','/run/upstream-key'),bind(RUNTIME/'secrets/wire.txt','/run/wire-key'),
                bind(RUNTIME/'audit','/audit',False)],'mem_limit':'128m'},
        'app':{**common,'image':PIN['images']['app'],'env_file':[str(RUNTIME/'secrets/app.env')],
            'networks':['rag','front'],
            'ports':['127.0.0.1:18796:8080'],'volumes':[bind(RUNTIME/'app-data','/app/backend/data',False)],
            'depends_on':{'vector':{'condition':'service_healthy'},'wire':{'condition':'service_healthy'},
                          'chat':{'condition':'service_started'},'embedding':{'condition':'service_started'}},'mem_limit':'1800m','cpus':2},
    },'networks':{'rag':{'internal':True},'front':{}}}
    (RUNTIME/'compose.json').write_text(json.dumps(compose,indent=2),encoding='utf-8')
    print('Pinned third-party installation prepared; secrets and raw synthetic audit remain local.',flush=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('command',choices=['prepare','instrument','up','stop','status'])
    parser.add_argument('--model',type=Path);args=parser.parse_args()
    if args.command=='prepare':
        if args.model is None:parser.error('--model is required for prepare')
        prepare(args.model)
    elif args.command=='instrument':
        control=RUNTIME/'control.txt'
        if not control.exists():control.write_bytes(b'')
        config=json.loads((RUNTIME/'compose.json').read_text())
        app=config['services']['app']
        # Narrow mounts only. Neither the repo root nor user home/AWS/SSH keys
        # are visible to the third-party application.
        app['volumes'] += [
            {'type':'bind','source':str(Path(__file__).parent),'target':'/probe','read_only':True},
            {'type':'bind','source':str(RUNTIME/'config.json'),'target':'/m5/config.json','read_only':True},
            {'type':'bind','source':str(control),'target':'/m5/control.txt','read_only':True},
            {'type':'bind','source':str(RUNTIME/'secrets/observer.key'),'target':'/run/m5-observer-key','read_only':True},
            {'type':'bind','source':str(RUNTIME/'secrets/state-credential.key'),'target':'/run/m5-state-credential','read_only':True},
            {'type':'bind','source':str(RUNTIME/'secrets/state-verifier.key'),'target':'/run/m5-state-verifier','read_only':True},
            {'type':'bind','source':str(RUNTIME/'secrets/answer-signing.der'),'target':'/run/m5-answer-signing','read_only':True},
            {'type':'bind','source':str(RUNTIME/'audit'),'target':'/m5/audit','read_only':False},
        ]
        app['environment']={'PYTHONPATH':'/probe:/app/backend'}
        app['entrypoint']=['uvicorn','m5_bootstrap:app','--host','0.0.0.0','--port','8080','--no-access-log','--log-level','error']
        (RUNTIME/'instrumented-compose.json').write_text(json.dumps(config,indent=2),encoding='utf-8')
        docker('compose','-f',RUNTIME/'instrumented-compose.json','up','-d','--force-recreate','--no-deps','app')
    elif args.command=='up':docker('compose','-f',RUNTIME/'compose.json','up','-d')
    elif args.command=='stop':docker('compose','-f',RUNTIME/'compose.json','stop','--timeout','20')
    else:docker('compose','-f',RUNTIME/'compose.json','ps')


if __name__=='__main__':main()
