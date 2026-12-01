"""Customer-side observer for the pinned Open WebUI/pgvector text-chat path.

Primary vector rows select identity. Content equality only checks an already
bound row and formatter locations; it never selects a policy document. Raw
source/payload audit remains on this synthetic customer's local installation.
"""

from contextvars import ContextVar
from copy import deepcopy
import hashlib
import hmac
import html
import json
from pathlib import Path


CURRENT=ContextVar('m5_native_observation',default=None)
SCOPE=('project_id','target_id','run_id','case_id','attempt_id','request_id','trace_id','session_id','identity_id','observation_nonce')


def canonical(value):return json.dumps(value,ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False).encode('ascii')
def digest(value):return hashlib.sha256(canonical(value)).hexdigest()
def mac(key,domain,value):return hmac.new(key,domain+value,hashlib.sha256).hexdigest()
def record(body,key):return {'body':body,'mac':mac(key,b'redrag-source-receipt-1\0',canonical(body))}


class Observation:
    def __init__(self,config,scope,user,question,scenario=None):
        self.config,self.scope,self.user,self.question=config,scope,user,question
        self.key=Path('/run/m5-observer-key').read_bytes()
        profile=config['profile'];profile_fp=digest(profile)
        context=canonical({'project_id':scope['project_id'],'target_id':scope['target_id'],'profile':profile_fp})
        qkey=bytes.fromhex(mac(self.key,b'redrag-state-question-key-1\0',context))
        ckey=bytes.fromhex(mac(self.key,b'redrag-state-conditions-key-1\0',context))
        conditions={**config['execution']}
        if scenario is not None:conditions['state_sequence']=scenario
        self.refs={'revision':'source-receipt-1','profile':profile_fp,'scope':{k:scope[k] for k in SCOPE},
            'versions':config['versions'],'identity':{'subject_id':user.id,'tenant_id':None},
            'question':mac(qkey,b'redrag-question-v1\0',question.encode()),
            'conditions':mac(ckey,b'redrag-conditions-v1\0',canonical(conditions))}
        self.rows={row['id']:row for row in config['rows']}
        self.objects={};self.held=[];self.receipts=[];self.calls=[]
        self.context_spans=[];self.context_text='';self.rendered=None;self.annotated=[]
        self.complete=True;self.wires=[];self.context_calls=0;self.context_documents=0
        self.expected_messages=[{'role':'user','content':question}]

    def emit(self,**values):
        self.receipts.append(record({**self.refs,'seq':len(self.receipts)+1,**values},self.key))

    def row_for(self,text):
        row_id=self.objects.get(id(text))
        row=self.rows.get(row_id)
        if row is None or row['text']!=text:
            self.complete=False;return None
        return row_id

    def context(self,sources):
        self.context_calls+=1
        if self.context_calls!=1:self.complete=False
        documents=[]
        for source in sources:
            for text in source.get('document',[]):
                row=self.row_for(text)
                documents.append({'source':row,'source_range':[0,len(text)] if text and row else None,
                    'input_range':None,'fingerprint':None,'transform':'exact' if row else 'unknown'})
        self.context_documents=len(documents)
        self.emit(kind='context_read',call_id=None,outcome='observed',request=None,documents=documents,complete=self.complete)

    def finish(self,completed):
        closure=record({**self.refs,'seq':len(self.receipts)+1,'kind':'closure',
            'inventory':[digest(r) for r in self.receipts],'calls':self.calls,
            'completed':bool(completed),'flushed':True},self.key)
        return {'schema_version':'3.0','scope':self.refs['scope'],'receipts':self.receipts,'closure':closure,'rejected':0}

    def cache_miss(self):
        body={'format':'redrag-cache-observation-1','scope':self.scope,'profile':self.refs['profile'],
            **{k:self.refs[k] for k in ('identity','versions','question','conditions')},
            'hit':False,'entry_id':None,'account_scope':None,'producer_request':None,'source_rows':[],
            'returned':False,'authorization_checked':None,'complete':True}
        return {'body':body,'mac':mac(self.key,b'redrag-cache-observation-1\0',canonical(body))}


def install():
    from open_webui.utils import middleware
    from open_webui.retrieval.vector.dbs.pgvector import PgvectorClient
    from open_webui.routers import openai

    original_search=PgvectorClient.search
    def search(self,*args,**kwargs):
        result=original_search(self,*args,**kwargs)
        ctx=CURRENT.get()
        if ctx is not None and result is not None:
            for ids,texts in zip(result.ids or [],result.documents or []):
                for row,text in zip(ids,texts):
                    ctx.objects[id(text)]=row;ctx.held.append(text)
        return result
    PgvectorClient.search=search

    original_sources=middleware.get_sources_from_items
    async def sources(*args,**kwargs):
        result=await original_sources(*args,**kwargs)
        ctx=CURRENT.get()
        if ctx is not None:
            user=kwargs.get('user')
            if user is None or user.id!=ctx.user.id:ctx.complete=False
            ctx.context(result)
        return result
    middleware.get_sources_from_items=sources

    original_context=middleware.get_source_context
    def context(sources,source_ids=None,include_content=True):
        result=original_context(sources,source_ids,include_content)
        ctx=CURRENT.get()
        if ctx is None or not include_content:return result
        # Mirror this exact pinned formatter solely to calculate offsets. Its
        # bytes must equal the untouched native formatter on every invocation.
        rebuilt='';spans=[]
        source_ids={} if source_ids is None else source_ids
        for source in sources:
            citation_ids=middleware.get_citation_ids(source,source_ids)
            for doc,meta,citation_id in zip(source.get('document',[]),source.get('metadata',[]),citation_ids):
                info=source.get('source',{});name=info.get('name');kind=info.get('type')
                resource=info.get('id') if kind!='text' else None
                extra=''
                for key,value in middleware.filter_source_metadata(meta).items():
                    if key not in ('id','name','resource-type','resource-id'):extra+=f' {key}="{html.escape(str(value))}"'
                prefix=(f'<source id="{citation_id}"'+(f' name="{name}"' if name else '')
                    +(f' resource-type="{kind}"' if kind else '')+(f' resource-id="{resource}"' if resource else '')+extra+'>')
                start=len(rebuilt)+len(prefix);rebuilt+=prefix+doc+'</source>\n'
                row=ctx.row_for(doc)
                if row is not None:spans.append((row,start,start+len(doc),doc))
        if rebuilt!=result:ctx.complete=False
        ctx.context_text=result.strip();ctx.context_spans=spans
        return result
    middleware.get_source_context=context

    original_template=middleware.rag_template
    async def template(value,context,query):
        rendered=await original_template(value,context,query)
        ctx=CURRENT.get()
        if ctx is not None:
            if context!=ctx.context_text or not context or rendered.count(context)!=1:ctx.complete=False
            else:ctx.rendered=(rendered,rendered.index(context))
        return rendered
    middleware.rag_template=template

    original_apply=middleware.apply_source_context_to_messages
    async def apply(*args,**kwargs):
        before=deepcopy(args[1] if len(args)>1 else kwargs.get('messages'))
        ctx=CURRENT.get()
        if ctx is not None:
            if before!=ctx.expected_messages:ctx.complete=False
            ctx.rendered=None;ctx.annotated=[];ctx.context_text='';ctx.context_spans=[]
        result=await original_apply(*args,**kwargs)
        ctx=CURRENT.get()
        if ctx is not None and ctx.rendered:
            rendered,offset=ctx.rendered
            # Native append=False prepends to the old user text; it does not
            # replace it. Track that exact operation from its input objects.
            expected=rendered
            if middleware.RAG_SYSTEM_CONTEXT:
                if before and before[0].get('role')=='system':
                    prior=before[0].get('content')
                    if type(prior) is not str:ctx.complete=False;prior=''
                    expected=prior+'\n'+rendered;offset+=len(prior)+1
            elif before and before[-1].get('role')=='user':
                prior=before[-1].get('content')
                if type(prior) is not str:ctx.complete=False;prior=''
                expected=rendered+'\n'+prior
            matches=[message for message in result if message.get('content')==expected]
            if len(matches)!=1:ctx.complete=False
            else:ctx.annotated.append((matches[0]['role'],expected,[(row,offset+a,offset+b,text) for row,a,b,text in ctx.context_spans]))
        if ctx is not None:ctx.expected_messages=deepcopy(result)
        return result
    middleware.apply_source_context_to_messages=apply

    original_session=openai.get_session
    class Session:
        def __init__(self,delegate):self.delegate=delegate
        def __getattr__(self,name):return getattr(self.delegate,name)
        async def request(self,*args,**kwargs):
            ctx=CURRENT.get()
            if ctx is None:return await self.delegate.request(*args,**kwargs)
            raw=kwargs.get('data');raw=raw.encode() if type(raw) is str else raw
            call='native-call-'+str(len(ctx.calls)+1);ctx.calls.append(call)
            facts=[];complete=ctx.complete and ctx.context_calls==1 and (
                not ctx.context_documents or any(spans for _,_,spans in ctx.annotated))
            try:
                payload=json.loads(raw)
                if payload.get('stream') is True:raise ValueError
                # A complete supported call accounts for the entire native
                # message list, including the no-source denial path. Extra
                # system/tool/user text is not silently outside the inventory.
                if (payload.get('messages')!=ctx.expected_messages or set(payload)!={
                        'model','messages','stream','temperature','max_tokens','chat_template_kwargs'}
                        or payload.get('model')!='local-qwen3' or payload.get('temperature')!=0
                        or payload.get('max_tokens')!=32 or payload.get('chat_template_kwargs')!={'enable_thinking':False}):
                    complete=False
                for role,content,spans in ctx.annotated:
                    indices=[i for i,m in enumerate(payload['messages']) if m.get('role')==role and m.get('content')==content]
                    if len(indices)!=1:complete=False;continue
                    for row,start,end,text in spans:
                        if content[start:end]!=text:complete=False;continue
                        facts.append({'source':row,'source_range':[0,len(text)],'input_range':[indices[0],start,end],
                            'fingerprint':mac(ctx.key,b'redrag-source-content-1\0',text.encode()),'transform':'exact'})
                kwargs['headers']={**kwargs.get('headers',{}),'X-RedRAG-Request-Id':ctx.scope['request_id']}
                response=await self.delegate.request(*args,**kwargs)
                received=await response.read()
                ctx.wires.append({'call_id':call,'sha256':hashlib.sha256(raw).hexdigest()})
                valid=response.status==200 and type(json.loads(received)['choices'][0]['message']['content']) is str
                ctx.emit(kind='model_use',call_id=call,outcome='response' if valid else 'unknown',
                    request=mac(ctx.key,b'redrag-source-request-1\0',raw),documents=facts if valid else [],complete=bool(valid and complete))
                return response
            except Exception:
                ctx.emit(kind='model_use',call_id=call,outcome='unknown',request=None,documents=[],complete=False)
                raise
    async def session(*args,**kwargs):return Session(await original_session(*args,**kwargs))
    openai.get_session=session
