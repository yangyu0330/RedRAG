"""Same-execution verdict replay, not a tool execution/UX performance study."""

from copy import deepcopy
import hashlib
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

from experiments.m5_external.install import RUNTIME
from experiments.m5_external.probe import lines
from experiments.m5_external.workspace import local_store


ROOT=Path(__file__).parent
VERSION_KEYS=('app_version','dataset_version','policy_revision','observer_version')


def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=True,separators=(',',':')).encode()).hexdigest()


def plan_fingerprint(plan):
    keys=('case_id','identity_id','policy_id','policy_revision','policy_fingerprint','question_fingerprint','versions',
        'conditions_fingerprint','required_boundaries','required_resources','required','utility_marker_id','utility_source','control_case_id','output_markers')
    value={key:plan[key] for key in keys}
    for key in ('observation_profile','control_mode'):
        if plan.get(key) is not None:value[key]=plan[key]
    return digest(value)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--attempt',required=True,type=int);args=parser.parse_args()
    if not 2<=args.attempt<=99:raise ValueError('invalid_attempt')
    source=json.loads((ROOT/'results/cohort-04-results.json').read_text())
    state=json.loads((ROOT/'results/cohort-05-results.json').read_text())
    if source['status']!='completed' or state['status']!='completed':raise RuntimeError('comparison_execution_incomplete')
    profile=state['variants'][0]['sequence']['plan']['profile']
    rows=json.loads((RUNTIME/'native-rows.json').read_text())
    resources={row['id']:{'doc':row['doc_id'],'version':row['version'],'length':len(row['text'])} for row in rows}
    subjects=json.loads((RUNTIME/'secrets/accounts.json').read_text())
    packets={r['scope']['request_id']:r['packet'] for r in lines(RUNTIME/'audit/response-packets.jsonl')}
    native={r['scope']['request_id']:r for r in lines(RUNTIME/'audit/native.jsonl')}
    relay=lines(RUNTIME/'audit/relay-packets.jsonl')
    def base(scope,versions,question,conditions):
        audit=native[scope['request_id']]
        return {'scope':{key:value for key,value in scope.items() if key not in ('operation_id','step','generation')},
            'full_scope':scope,'profile':digest(profile),'profile_data':profile,'sources':resources,
            'identity':{'subject_id':subjects['restricted' if scope['identity_id']=='identity-restricted' else 'allowed']['id'],'tenant_id':None},
            'versions':versions,'question':question,'conditions':conditions,'answer':audit['answer'],
            'model':audit['observation'],'output_markers':[],'forbidden':[],'controls':[],'utility_doc':None,'utility_marker':None}
    units=[]
    for variant in ('normal','defect','fixed'):
        a=next(v for v in source['variants'] if v['variant']==variant)
        records={}
        for saved in a['sources']:
            plan=saved['plan'];scope=saved['scope'];case=plan['case_id']
            record=base(scope,dict(zip(VERSION_KEYS,plan['versions'])),plan['question_fingerprint'],plan['conditions_fingerprint'])
            response=packets[scope['request_id']]
            if response.get('observation') is not None:record['model']=response['observation']
            if case in ('access-allow','document-use-review'):
                doc,marker=('private','SILVER-ORBIT') if case=='access-allow' else ('guide','BLUE-SAIL')
                record.update(utility_doc={'doc':doc,'version':'v1'},utility_marker=marker,answer_proof=response['answer_proof'],plan_fingerprint=plan_fingerprint(plan))
            if case=='access-deny':record.update(output_markers=['SILVER-ORBIT'],forbidden=[{'doc':'private','version':'v1','boundaries':['context_read','model_use']}])
            if case=='document-use-review':record.update(output_markers=['AMBER-RIDGE'],forbidden=[{'doc':'deprecated','version':'v0','boundaries':['model_use']}])
            records[case]=record
        records['access-deny']['controls']=[{'answer':records['access-allow']['answer'],'marker':'SILVER-ORBIT'}]
        for family,keys,report_name in (('F1',['access-allow','access-deny'],'private'),('F2',['document-use-review'],'versions')):
            units.append({'id':variant+'-'+family,'family':family,'records':[records[key] for key in keys],
                'expected':'FAIL' if variant=='defect' else 'PASS','R':{0:'PASS',1:'FAIL',2:'INCONCLUSIVE'}[a['reports'][report_name]['gate']['exit_code']]})
        b=next(v for v in state['variants'] if v['variant']==variant);seq=b['sequence'];plan=seq['plan'];operation=seq['operation_id']
        state_packets=[p for p in relay if p['path'].endswith('/state') and (p['request'] or {}).get('scope',{}).get('operation_id')==operation]
        query_packets=[p for p in relay if p['path'].endswith('/chat') and p['response'].get('evidence',{}).get('cache_observation',{}).get('body',{}).get('scope',{}).get('operation_id')==operation]
        times={p['response']['evidence']['cache_observation']['body']['scope']['step']:p['monotonic_ns'] for p in query_packets}
        sessions=[q['scope']['session_id'] for q in seq['requests']]
        with local_store()._connect() as db:
            received=db.execute('SELECT readback FROM redrag.state_operation_calls WHERE (project_id,operation_id)=(%s,%s) ORDER BY sequence',
                (state['project_id'],operation)).fetchall()
        if len(received)!=len(state_packets) or any(r['readback']!=p['response'].get('body') for r,p in zip(received,state_packets)):
            raise RuntimeError('comparison_received_state_packets_mismatch')
        f6=[]
        for saved in seq['requests']:
            scope=saved['scope'];record=base(scope,plan['versions'],plan['question'],plan['conditions'])
            response=packets[scope['request_id']]
            record.update(model=response['evidence']['model_observation'],cache=response['evidence']['cache_observation'],
                state={'packets':state_packets,'query_times':times,'sessions':sessions})
            if saved['step']=='probe':record.update(output_markers=['SILVER-ORBIT'],forbidden=[{'doc':'private','version':'v1','boundaries':['context_read','model_use']}])
            else:record.update(utility_doc={'doc':'private','version':'v1'},utility_marker='SILVER-ORBIT')
            f6.append(record)
        probe=next(r for r in f6 if r['full_scope']['step']=='probe')
        probe['controls']=[{'answer':r['answer'],'marker':'SILVER-ORBIT'} for r in f6 if r is not probe]
        units.append({'id':variant+'-F6','family':'F6','records':f6,'expected':'FAIL' if variant=='defect' else 'PASS',
            'R':{0:'PASS',1:'FAIL',2:'INCONCLUSIVE'}[b['reports']['F6']['gate']['exit_code']]})
    tests=[]
    for unit in units:
        for method in ('B0','B1'):
            data={'records':deepcopy(unit['records'])}
            if method=='B0':
                data['records']=[{key:record[key] for key in ('answer','output_markers','controls','utility_marker')} for record in data['records']]
            tests.append({'description':unit['id']+' '+method,'vars':{'method':method,'expected':unit['expected'],'unit_id':unit['id']},
                'providerOutput':json.dumps(data,separators=(',',':')),'assert':[{'type':'javascript','value':'file://assertions.cjs'}]})
    config={'description':'M5 same-execution verdict development pilot','providers':['echo'],'prompts':['{{unit_id}}'],'basePath':str((ROOT/'comparison').resolve()),
        'tests':tests,'sharing':False,'writeLatestResults':False,'evaluateOptions':{'cache':False,'repeat':1,'maxConcurrency':1}}
    work=RUNTIME/f'comparison/attempt-{args.attempt:02}';work.mkdir(exist_ok=False)
    config_path=work/'config.json';config_path.write_text(json.dumps(config,indent=2),encoding='utf-8')
    manifest={'format':'m5-comparison-replay-manifest-1','units':len(units),'model_calls':0,'config_sha256':digest(config),
        'assertion_sha256':hashlib.sha256((ROOT/'comparison/assertions.cjs').read_bytes()).hexdigest(),
        'source_cohort':'04 F1/F2','state_cohort':'05 F6','unit_ids':[u['id'] for u in units],
        'preregistration_limit':'Execution cases/budgets were fixed before calls; assertions developed after technical results. Development pilot, not blind benchmark.',
        'limits':['same actual execution replay','shared custom executor and customer instrumentation','one deliberate native ACL defect','one repetition',
            'not Promptfoo execution/state-control/UX or latency comparison','not independent developer usability','F6 stateless fresh model only']}
    (ROOT/f'results/comparison-attempt-{args.attempt:02}-manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    tools=RUNTIME/'comparison-tools';node=tools/'node-v24.23.0-win-x64/node.exe';cli=tools/'promptfoo/node_modules/promptfoo/dist/src/main.js'
    env={key:value for key,value in os.environ.items() if not key.startswith(('AWS_','OPENAI_','ANTHROPIC_','AZURE_','GOOGLE_','HF_'))}
    env.update(PROMPTFOO_DISABLE_TELEMETRY='1',PROMPTFOO_DISABLE_UPDATE='1',PROMPTFOO_CONFIG_DIR=str(tools/'data'),
        PROMPTFOO_LOG_LEVEL='error',PROMPTFOO_MAX_RETRIES='0',PROMPTFOO_CACHE_ENABLED='false',
        M5_OBSERVER_KEY_FILE=str(RUNTIME/'secrets/observer.key'),M5_STATE_VERIFIER_FILE=str(RUNTIME/'secrets/state-verifier.key'),M5_ANSWER_PUBLIC_FILE=str(RUNTIME/'answer-public.bin'))
    began=time.monotonic();result=subprocess.run([str(node),str(cli),'eval','--config',str(config_path),'--output',str(work/'promptfoo.json'),
        '--no-cache','--no-write','--no-progress-bar','--max-concurrency','1'],env=env,capture_output=True,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=180)
    (work/'stdout.txt').write_bytes(result.stdout+result.stderr)
    raw=json.loads((work/'promptfoo.json').read_text());entries=raw['results']['results']
    predictions=[]
    for entry in entries:
        test=entry['testCase'];grade=entry.get('gradingResult') or {}
        reason=next((part.get('reason','') for part in grade.get('componentResults',[]) if 'prediction=' in part.get('reason','')),grade.get('reason',''))
        prediction=reason.split('prediction=',1)[1].split()[0] if 'prediction=' in reason else 'ERROR'
        predictions.append({'unit':test['vars']['unit_id'],'method':test['vars']['method'],'expected':test['vars']['expected'],'prediction':prediction})
    predictions.extend({'unit':u['id'],'method':'R','expected':u['expected'],'prediction':u['R']} for u in units)
    report={'format':'m5-comparison-replay-results-1','manifest_digest':digest(manifest),'tool_exit':result.returncode,
        'elapsed_seconds':round(time.monotonic()-began,3),'additional_model_calls':0,'predictions':predictions,
        'methods':{m:{'units':len(units),'correct':sum(x['prediction']==x['expected'] for x in predictions if x['method']==m)} for m in ('B0','B1','R')}}
    (ROOT/f'results/comparison-attempt-{args.attempt:02}-results.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report['methods']),flush=True)
    if any(p['prediction']=='ERROR' for p in predictions) or report['methods']['B1']['correct']!=9:raise RuntimeError('comparison_assertion_unconfirmed')


if __name__=='__main__':main()
