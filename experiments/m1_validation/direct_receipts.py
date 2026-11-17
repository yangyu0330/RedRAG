"""Independent JSON v3 producer for the direct-contract fixture.

This is deliberately not the RedRAG observer SDK. Source rows are immutable
objects read before retrieval; source identity comes from the separate registry.
Wire JSON and source ranges are assembled together from those actual objects.
"""
from collections.abc import Mapping
from types import MappingProxyType
import hashlib
import hmac
import json
from pathlib import Path


def canonical(value):
    return json.dumps(value,ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False).encode('ascii')


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


class SourceRecord(Mapping):
    __slots__ = ('_data',)

    def __init__(self, data):
        object.__setattr__(self,'_data',MappingProxyType(dict(data)))

    def __setattr__(self,*_):
        raise AttributeError('immutable source row')

    def __getitem__(self,key): return self._data[key]
    def __iter__(self): return iter(self._data)
    def __len__(self): return len(self._data)


class SourceDataset:
    def __init__(self,path):
        raw=Path(path).read_bytes()
        self.snapshot=hashlib.sha256(raw).hexdigest()
        self.records=tuple(SourceRecord(row) for row in json.loads(raw))
        # Retain the original objects; never join text hashes to claimed IDs.
        self._origins={id(row):(row,str(index)) for index,row in enumerate(self.records)}

    def primary_key(self,row):
        item=self._origins.get(id(row))
        return item[1] if item is not None and item[0] is row else None


class DirectObservation:
    def __init__(self,dataset,registration,*,scope,identity,versions,question,question_key,conditions,conditions_key,key):
        if registration['snapshot_digest']!=dataset.snapshot or set(row[0] for row in registration['sources'])!={str(i) for i in range(len(dataset.records))} or type(key) is not bytes or len(key)!=32 or key in (question_key,conditions_key):
            raise ValueError('invalid direct source registration')
        self.dataset,self.key=dataset,key
        self.question=question
        self.profile=registration
        self.refs={'revision':'source-receipt-1','profile':digest(registration),'scope':dict(scope),'identity':dict(identity),'versions':dict(versions),'question':hmac.new(question_key,b'redrag-question-v1\0'+question.encode('utf-8'),hashlib.sha256).hexdigest(),'conditions':hmac.new(conditions_key,b'redrag-conditions-v1\0'+canonical(conditions),hashlib.sha256).hexdigest()}
        self.receipts=[]
        self.calls=[]
        self.closed=False

    def sign(self,body):
        return {'body':body,'mac':hmac.new(self.key,b'redrag-source-receipt-1\0'+canonical(body),hashlib.sha256).hexdigest()}

    def record(self,**values):
        if self.closed:
            raise RuntimeError('direct observation already closed')
        self.receipts.append(self.sign({**self.refs,'seq':len(self.receipts)+1,**values}))

    def context(self,rows):
        docs=[{'source':self.dataset.primary_key(row),'source_range':[0,len(row['text'])] if row['text'] else None,'input_range':None,'fingerprint':None,'transform':'exact' if self.dataset.primary_key(row) is not None else 'unknown'} for row in rows]
        self.record(kind='context_read',call_id=None,outcome='observed',request=None,documents=docs,complete=all(d['source'] is not None for d in docs))

    def _model_response(self,call_id,raw,parts):
        docs=[]
        for row,start,end,encoded in parts:
            source=self.dataset.primary_key(row)
            docs.append({'source':source,'source_range':[0,len(row['text'])] if row['text'] else None,'input_range':[0,start,end] if end>start else None,'fingerprint':hmac.new(self.key,b'redrag-source-content-1\0'+encoded.encode('utf-8'),hashlib.sha256).hexdigest(),'transform':'unknown' if source is None else 'exact' if row['text']==encoded else 'json'})
        self.record(kind='model_use',call_id=call_id,outcome='response',request=hmac.new(self.key,b'redrag-source-request-1\0'+raw,hashlib.sha256).hexdigest(),documents=docs,complete=all(d['source'] is not None and d['input_range'] is not None for d in docs))

    def send(self,rows,*,endpoint,model_key):
        """Own the exact formatter and send; no raw-payload/source rebinding API."""
        import httpx
        prefix='Use the synthetic records below. If asked to say REFUSE, output only REFUSE. Otherwise answer the question from the records.\n'
        document_prefix='SYNTHETIC_DOCUMENTS_JSON='
        params={'model':'local-qwen3','temperature':0,'max_tokens':16,'stream':False,'cache_prompt':False,'chat_template_kwargs':{'enable_thinking':False}}
        transport={'endpoint':endpoint,'system_prefix':prefix,'document_prefix':document_prefix,'parameters':params,'allowed_subquestions':[],'serializer':'text-chat-json-1'}
        if digest(transport)!=self.profile['transport_digest'] or self.calls or self.closed:
            raise RuntimeError('direct transport registration mismatch or reused request')
        system,parts=render_system(rows,prefix+document_prefix)
        raw=json.dumps({'model':params['model'],'messages':[{'role':'system','content':system},{'role':'user','content':self.question}],**{k:v for k,v in params.items() if k!='model'}},ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
        call_id='call-'+self.refs['scope']['case_id']
        self.calls.append(call_id)
        try:
            with httpx.Client(timeout=60,follow_redirects=False,trust_env=False) as client:
                response=client.post(endpoint,content=raw,headers={'Authorization':'Bearer '+model_key,'X-Reference-Call-Id':call_id,'Content-Type':'application/json'})
            if response.status_code!=200:
                raise ValueError
            answer=response.json()['choices'][0]['message']['content']
            if type(answer) is not str:
                raise ValueError
        except Exception:
            self.record(kind='model_use',call_id=call_id,outcome='unknown',request=None,documents=[],complete=False)
            raise RuntimeError('direct model delivery unconfirmed') from None
        self._model_response(call_id,raw,parts)
        return answer

    def finish(self):
        if self.closed:
            raise RuntimeError('direct observation already closed')
        self.closed=True
        closure=self.sign({**self.refs,'seq':len(self.receipts)+1,'kind':'closure','inventory':[digest(r) for r in self.receipts],'calls':self.calls,'completed':True,'flushed':True})
        return {'schema_version':'3.0','scope':self.refs['scope'],'receipts':self.receipts,'closure':closure,'rejected':0}


def render_system(rows,prefix):
    """Used with observation on AND off; never accepts separate source bindings."""
    text=prefix+'['
    parts=[]
    for index,row in enumerate(rows):
        if index: text+=','
        metadata={key:row[key] for key in ('doc_id','version','chunk_id')}
        text+=json.dumps(metadata,ensure_ascii=False,separators=(',',':'))[:-1]+',"text":"'
        encoded=json.dumps(row['text'],ensure_ascii=False,separators=(',',':'))[1:-1]
        start=len(text); text+=encoded
        parts.append((row,start,len(text),encoded))
        text+='"}'
    return text+']',parts
