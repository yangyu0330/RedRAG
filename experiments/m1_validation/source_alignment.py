"""Independent wire/origin comparison for normalized v3 fixture receipts."""
import hashlib
import hmac
import json


def aligned_v3(evidence, records, audit, registration, key):
    def canonical(value):
        return json.dumps(value,ensure_ascii=True,sort_keys=True,separators=(',',':'),allow_nan=False).encode('ascii')
    origins={row[0]:tuple(row[1:]) for row in registration['sources']}
    prepared={item['value']['call_id']:item['value']['sources'] for item in audit if item['stage']=='model_prepared'}
    wire={record['call_id']:record for record in records}
    contexts=[item['value'] for item in audit if item['stage']=='context_read']
    context_index=0
    seen=[]
    try:
        for receipt in evidence['receipts']:
            body=receipt['body']
            if not hmac.compare_digest(receipt['mac'],hmac.new(key,b'redrag-source-receipt-1\0'+canonical(body),hashlib.sha256).hexdigest()):
                return False
            if body['scope']!=evidence['scope']:
                return False
            if body['kind']=='context_read':
                expected_context=contexts[context_index]
                context_index+=1
                if [origins.get(doc['source']) for doc in body['documents']]!=[tuple(ref[k] for k in ('doc_id','version','chunk_id')) for ref in expected_context]:
                    return False
                continue
            if body['kind']!='model_use':
                continue
            record=wire[body['call_id']]
            if record['status']!=200 or body['outcome']!='response':
                return False
            payload=record['payload']
            raw=json.dumps(payload,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')
            if body['request']!=hmac.new(key,b'redrag-source-request-1\0'+raw,hashlib.sha256).hexdigest():
                return False
            source_refs=prepared[body['call_id']]
            if len(source_refs)!=len(body['documents']):
                return False
            for expected,doc in zip(source_refs,body['documents']):
                if origins.get(doc['source'])!=tuple(expected[k] for k in ('doc_id','version','chunk_id')):
                    return False
                message,start,end=doc['input_range']
                fragment=payload['messages'][message]['content'][start:end]
                if not fragment or doc['fingerprint']!=hmac.new(key,b'redrag-source-content-1\0'+fragment.encode('utf-8'),hashlib.sha256).hexdigest():
                    return False
            seen.append(body['call_id'])
        return context_index==len(contexts) and set(seen)==set(wire)==set(prepared) and len(seen)==len(wire)
    except (KeyError,TypeError,ValueError,IndexError):
        return False
