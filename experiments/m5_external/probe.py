"""Pilot native on/off equivalence and independent model-wire/source binding."""

import hashlib
import json
import secrets
import time

import httpx

from redrag.core.provenance import ObservationProfile,normalize_envelope,verify_observation
from redrag.core.cache_provenance import state_comparison_keys
from redrag.core.judge import fingerprint_question,fingerprint_conditions
from experiments.m5_external.install import RUNTIME
from experiments.m5_external.bootstrap import BASE,QUESTION,native_chat


def lines(path):return [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []


def main():
    accounts=json.loads((RUNTIME/'secrets/accounts.json').read_text())
    config=json.loads((RUNTIME/'config.json').read_text())['private']
    corpus=json.loads((RUNTIME/'corpus.json').read_text())
    profile=ObservationProfile.from_dict(config['profile'])
    key=(RUNTIME/'secrets/observer.key').read_bytes()
    qkey,ckey=state_comparison_keys(key,config['project_id'],config['target_id'],profile.fingerprint)
    start=len(lines(RUNTIME/'audit/wire.jsonl'))
    records=[]
    attempt=RUNTIME/('pilot-attempt-'+secrets.token_hex(8)+'.json')
    def save(status):
        attempt.write_text(json.dumps({'format':'m5-native-observer-pilot-attempt-1','status':status,
            'profile':profile.fingerprint,'planned_model_calls':2,'cases':records,
            'actual_model_calls':len(lines(RUNTIME/'audit/wire.jsonl'))-start},indent=2),encoding='utf-8')
    save('started')
    with httpx.Client(base_url=BASE,timeout=90,trust_env=False,follow_redirects=False) as client:
        for mode in ('off','on'):
            scope={k:secrets.token_hex(16) for k in ('run_id','case_id','attempt_id','request_id','trace_id','session_id','observation_nonce')}
            scope.update(project_id=config['project_id'],target_id=config['target_id'],identity_id='identity-allowed')
            before=len(lines(RUNTIME/'audit/wire.jsonl'));began=time.monotonic()
            if mode=='off':
                native=native_chat(client,accounts['allowed']['token'],[corpus['private']['knowledge_id']])
                answer=native['choices'][0]['message']['content'];facts=None
            else:
                headers={'Authorization':'Bearer '+accounts['allowed']['token'],
                    **{'X-RedRAG-'+k.replace('_','-').title():v for k,v in scope.items()}}
                response=client.post('/m5/private/chat',headers=headers,json={'question':QUESTION,'session_id':scope['session_id']})
                if response.status_code!=200:
                    records.append({'mode':mode,'http_status':response.status_code,
                        'actual_model_calls':len(lines(RUNTIME/'audit/wire.jsonl'))-before})
                    save('interrupted')
                    raise RuntimeError('native_adapter_'+str(response.status_code))
                result=response.json();answer=result['answer'];envelope=result['evidence']['model_observation']
                normalized=normalize_envelope(envelope,scope=scope,profile=profile,identity={'subject_id':accounts['allowed']['id'],'tenant_id':None},versions=config['versions'])
                refs={'scope':scope,'identity':{'subject_id':accounts['allowed']['id'],'tenant_id':None},'versions':config['versions'],
                    'question':fingerprint_question(QUESTION,qkey),'conditions':fingerprint_conditions(config['execution'],ckey)}
                facts=verify_observation(normalized,profile=profile,key=key,**refs).read(profile=profile.fingerprint,**refs)
                audit=next(x for x in reversed(lines(RUNTIME/'audit/native.jsonl')) if x['scope']['request_id']==scope['request_id'])
                wire=[x for x in lines(RUNTIME/'audit/wire.jsonl')[before:] if x['request_id']==scope['request_id']]
                wire_matches=[x['wire_sha256'] for x in wire]==[x['sha256'] for x in audit['wires']]
                records.append({'mode':mode,'coverage':facts['coverage'],'closed':facts['closed'],'facts':facts['facts'],
                    'wire_request_matches':wire_matches,'actual_model_calls':len(wire),'marker_matched':'SILVER-ORBIT' in answer,
                    'elapsed_seconds':round(time.monotonic()-began,3)})
            if mode=='off':records.append({'mode':mode,'actual_model_calls':len(lines(RUNTIME/'audit/wire.jsonl'))-before,
                'marker_matched':'SILVER-ORBIT' in answer,'elapsed_seconds':round(time.monotonic()-began,3)})
            save('executed_validation_pending')
    wires=lines(RUNTIME/'audit/wire.jsonl')[start:]
    equivalent=len(wires)==2 and wires[0]['payload']==wires[1]['payload']
    report={'format':'m5-native-observer-pilot-1','profile':profile.fingerprint,'native_commit':config['execution']['retriever_revision'],
        'cases':records,'actual_model_calls':len(wires),'native_model_payloads_equal':equivalent}
    (RUNTIME/'observer-pilot.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    if not equivalent or not all(r['marker_matched'] for r in records) or not records[-1]['wire_request_matches']:
        raise RuntimeError('native_observer_equivalence_failed')
    if not records[-1]['closed'] or any(x!='complete' for x in records[-1]['coverage'].values()):
        save('source_binding_incomplete')
        raise RuntimeError('native_source_binding_incomplete')
    save('validated')
    print('Native observer on/off payloads equal; closed source/model receipts and independent wire agree.',flush=True)


if __name__=='__main__':main()
