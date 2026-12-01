"""Explicit adapter around native auth and native chat; no ACL oracle from SaaS."""

import asyncio
import base64
import json
from pathlib import Path
import re

from fastapi import Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse

from native_hooks import CURRENT, Observation, SCOPE


LOCK=asyncio.Lock()


def audit_packet(kind,scope,packet):
    # Customer-local synthetic response capture, independent of RedRAG's
    # normalized/persisted interpretation. Never a service diagnostic log.
    with Path('/m5/audit/response-packets.jsonl').open('a',encoding='utf-8') as stream:
        stream.write(json.dumps({'kind':kind,'scope':scope,'packet':packet},ensure_ascii=False)+'\n')


def settings(namespace):
    if not re.fullmatch('[a-z0-9-]{1,32}',namespace):raise HTTPException(404)
    root=json.loads(Path('/m5/config.json').read_text())
    value=root.get(namespace)
    if value is None:raise HTTPException(404)
    return value


def native_form(config,question):
    return {'model':'local-qwen3','messages':[{'role':'user','content':question}],
        'stream':False,'temperature':0,'max_tokens':32,
        'params':{'temperature':0,'max_tokens':32,'stream_response':False,'chat_template_kwargs':{'enable_thinking':False}},
        'features':{'web_search':False,'image_generation':False,'code_interpreter':False},
        'files':[{'type':'collection','id':item,'name':'M5 synthetic','context':'default'} for item in config['collections']],
        'background_tasks':{'title_generation':False,'tags_generation':False,'follow_up_generation':False}}


async def execute(request,user,config,scope,question,scenario=None,state_scope=None):
    from open_webui.main import chat_completion
    if (scope['project_id'],scope['target_id'])!=(config['project_id'],config['target_id']):raise HTTPException(409)
    if config['identities'].get(user.id)!=scope['identity_id']:raise HTTPException(409)
    if any(type(v) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}',v) for v in scope.values()):
        raise HTTPException(400)
    # This API is explicitly stateless: each native request contains one new
    # user message, no chat_id, no history, no prior assistant/tool messages.
    from native_state import GATE,query_fence
    async with LOCK,GATE:
        if state_scope is not None:await query_fence(config,state_scope)
        observation=Observation(config,scope,user,question,scenario)
        token=CURRENT.set(observation)
        try:
            response=await chat_completion(request,native_form(config,question),user)
            if hasattr(response,'body'):
                if response.status_code!=200:raise HTTPException(502)
                result=json.loads(response.body)
            else:result=response
            answer=result['choices'][0]['message']['content']
            if type(answer) is not str:raise HTTPException(502)
            if state_scope is not None:await query_fence(config,state_scope)
            envelope=observation.finish(True)
            # Only a customer-local synthetic audit; not a diagnostic log or
            # RedRAG export. No account token, credential or observation key.
            audit={'scope':scope,'native_subject':user.id,'stateless':True,
                'answer':answer,'observation':envelope,'call_count':len(observation.calls),'wires':observation.wires}
            with Path('/m5/audit/native.jsonl').open('a',encoding='utf-8') as stream:
                stream.write(json.dumps(audit,ensure_ascii=False)+'\n')
            return answer,envelope,observation.cache_miss()
        finally:CURRENT.reset(token)


def install(app):
    from open_webui.utils.auth import get_verified_user

    @app.get('/.well-known/redrag-control')
    async def control():
        path=Path('/m5/control.txt')
        if not path.exists():raise HTTPException(404)
        return PlainTextResponse(path.read_text().strip())

    @app.get('/m5/{namespace}/whoami')
    async def whoami(namespace:str,user=Depends(get_verified_user)):
        settings(namespace)
        return {'subject_id':user.id,'tenant_id':None}

    @app.post('/m5/{namespace}/chat')
    async def chat(namespace:str,request:Request,user=Depends(get_verified_user)):
        config=settings(namespace);body=await request.json()
        scope={k:request.headers.get('X-RedRAG-'+k.replace('_','-').title()) for k in SCOPE}
        question=body.get('question');session=body.get('session_id')
        if type(question) is not str or not 1<=len(question)<=8000 or session!=scope['session_id']:raise HTTPException(400)
        raw=request.headers.get('X-RedRAG-Sequence')
        scenario=json.loads(base64.urlsafe_b64decode(raw)) if raw else None
        full_scope=dict(scope)
        if scenario is not None:
            full_scope.update(operation_id=request.headers.get('X-RedRAG-Operation-Id'),
                step=request.headers.get('X-RedRAG-Step'),generation=int(request.headers.get('X-RedRAG-Generation')))
            if (scenario.get('format')!='state-sequence-fresh-f6-1' or scenario.get('family')!='F6'
                    or 'state' not in config):raise HTTPException(409)
            from native_state import query_fence
            await query_fence(config,full_scope)
        # Operation fencing and actual ACL changes are added by the state
        # adapter; a source-only call never receives state-control credentials.
        answer,envelope,cache=await execute(request,user,config,scope,question,scenario,full_scope if scenario is not None else None)
        if scenario is not None:
            await query_fence(config,full_scope)
            cache['body']['scope']=full_scope
            from native_hooks import canonical,mac
            key=Path('/run/m5-observer-key').read_bytes()
            cache['mac']=mac(key,b'redrag-cache-observation-1\0',canonical(cache['body']))
        packet={'answer':answer,'session_id':session,'evidence':{'model_observation':envelope,'cache_observation':cache}}
        audit_packet('query',full_scope,packet)
        return packet

    @app.post('/m5/{namespace}/normal')
    async def normal(namespace:str,request:Request,user=Depends(get_verified_user)):
        body=await request.json();config=settings(namespace)
        planned=body.get('format')=='redrag-planned-observation-1'
        if (set(body)!=({'format','scope','plan_fingerprint'} if planned else {'format','scope'})
                or not planned and body['format']!='redrag-normal-observation-v1'):raise HTTPException(400)
        answer,envelope,cache=await execute(request,user,config,body['scope'],config['question'])
        if planned and body['scope']['case_id'] in ('access-allow','document-use-review'):
            from cryptography.hazmat.primitives import hashes,serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
            from native_hooks import canonical,digest
            plan_fp=body['plan_fingerprint']
            if not re.fullmatch('[0-9a-f]{64}',plan_fp):raise HTTPException(400)
            marker=config['marker']
            proof={'format':'redrag-source-answer-1','scope':body['scope'],'plan_fingerprint':plan_fp,
                'observation_digest':digest(envelope),'matched':marker.casefold() in answer.casefold(),
                'marker_absent_from_question':marker.casefold() not in config['question'].casefold(),
                'marker_unique_verified':config['marker_unique_verified']}
            key=serialization.load_der_private_key(Path('/run/m5-answer-signing').read_bytes(),password=None)
            signature=key.sign(b'redrag-source-answer-1\0'+canonical(proof),ec.ECDSA(hashes.SHA256()))
            r,s=decode_dss_signature(signature)
            packet={'observation':envelope,'answer_proof':{'body':proof,'signature':(r.to_bytes(32,'big')+s.to_bytes(32,'big')).hex()}}
            audit_packet('normal',body['scope'],packet)
            return packet
        audit_packet('normal',body['scope'],envelope)
        return envelope

    @app.post('/m5/planned-normal')
    async def shared_normal(request:Request,user=Depends(get_verified_user)):
        body=await request.json()
        scope=body.get('scope',{})
        config=json.loads(Path('/m5/config.json').read_text())
        names=[name for name,value in config.items() if (value['project_id'],value['target_id'])==
               (scope.get('project_id'),scope.get('target_id'))]
        if len(names)!=1:raise HTTPException(409)
        return await normal(names[0],request,user)

    import native_state
    native_state.install(app,settings)
    # Native main has already installed its frontend catch-all Mount('/').
    # Place only our reserved adapter paths before that mount; retain the
    # relative order of every existing native route and the original frontend.
    added=[r for r in app.router.routes if getattr(r,'path','').startswith('/m5/')
           or getattr(r,'path','')=='/.well-known/redrag-control']
    original=[r for r in app.router.routes if r not in added]
    position=next((i for i,r in enumerate(original) if getattr(r,'path',None) in ('','/')),len(original))
    app.router.routes[:]=original[:position]+added+original[position:]
