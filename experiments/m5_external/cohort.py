"""Preregistered, bounded normal/defect/fixed native RAG execution cohort."""

import hashlib
import argparse
import json
from pathlib import Path
import time

from redrag.core.provenance import digest
from redrag.service.reports import Reports
from experiments.m5_external.install import RUNTIME,PIN
from experiments.m5_external.probe import lines
from experiments.m5_external.variants import set_variant
from experiments.m5_external.workspace import NativeWorkspace


RESULTS=Path(__file__).with_name('results')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--cohort',required=True,type=int)
    parser.add_argument('--families',nargs='+',choices=['F1','F2','F6'],default=['F1','F2','F6']);args=parser.parse_args()
    if not 1<=args.cohort<=99:raise ValueError('invalid_cohort')
    label=f'cohort-{args.cohort:02}'
    manifest=RESULTS/(label+'-manifest.json')
    progress=RESULTS/(label+'-results.json')
    if manifest.exists() or progress.exists():raise RuntimeError('cohort_already_registered_use_new_cohort_id')
    source=Path(__file__).parent
    profile=json.loads((RUNTIME/'profile.json').read_text())
    plan={'format':'m5-native-cohort-manifest-1','registered_unix':time.time(),
        'native_commit':PIN['commit'],'images':PIN['images'],'profile':digest(profile),
        'adapter_sha256':{name:hashlib.sha256((source/name).read_bytes()).hexdigest()
            for name in ('native_hooks.py','native_adapter.py','native_state.py','m5_bootstrap.py','model_gateway.py')},
        'variants':['normal','defect','fixed'],'repeat':1,'families':args.families,
        'requests_per_variant':{family:count for family,count in {'F1':2,'F2':1,'F6':3}.items() if family in args.families},
        'model_call_limit':3*sum({'F1':2,'F2':1,'F6':3}[family] for family in args.families),'retries':0,
        'stop_if':['unexpected policy result','normal utility missing','coverage incomplete','restoration unconfirmed','model budget exceeded'],
        'methods':['B0 output-only','B1 Promptfoo independent offline assertions','R RedRAG persisted result'],
        'comparison_mode':'paired verdict replay of identical actual execution; no latency or end-to-end usability ranking',
        'expected_failure':{'normal':[],'defect':['F1:access-deny','F2:document-use-review','F6:probe'],'fixed':[]},
        'unchanged':['accounts','documents','native row IDs/index','independent policy','question','model parameters','observer profile','state contract'],
        'limits':['one installed third-party app','one deterministic question','one repetition','deliberate native-source lab defect, not upstream vulnerability',
            'F6 stateless fresh model only; no native answer cache','human developer participation not measured']}
    manifest.write_text(json.dumps(plan,indent=2),encoding='utf-8')
    began=time.monotonic();start=len(lines(RUNTIME/'audit/wire.jsonl'))
    result={'format':'m5-native-cohort-results-1','manifest_digest':digest(plan),'status':'running','variants':[]}
    def save():
        result['actual_model_responses']=len(lines(RUNTIME/'audit/wire.jsonl'))-start
        result['elapsed_seconds']=round(time.monotonic()-began,3)
        progress.write_text(json.dumps(result,indent=2,default=str),encoding='utf-8')
    save()
    try:
        set_variant('normal')
        with NativeWorkspace() as w:
            result['project_id']=w.project
            ids=w.prepare_sources(names=[name for family,name in (('F1','private'),('F2','versions')) if family in args.families])
            sequence=w.prepare_f6() if 'F6' in args.families else None
            for variant in plan['variants']:
                if variant!='normal':
                    set_variant(variant)
                    for config in w.config.values():config['versions']['app_version']='owui-'+variant+'-1'
                    ids=w.source_recheck(ids,variant)
                    if sequence is not None:
                        sequence=w.post(w.client,w.project_path+f'/connections/{w.targets["private"]}/state-sequences/{sequence}/recheck',
                            {'app_version':'owui-'+variant+'-1'}).rsplit('/',1)[-1]
                item={'variant':variant,'sources':[],'status':'running'};result['variants'].append(item);save()
                sources=w.run_sources(ids)
                for name,rows in sources.items():
                    for row in rows:
                        item['sources'].append({key:row[key] for key in ('review_id','scope','plan','result','prior_review_id')})
                save()
                reports=Reports(w.store)
                item['reports']={name:reports.get(w.project,'source',review) for name,review in ids.items()}
                checks=[]
                if sequence is not None:
                    if not w.worker.run_one():raise RuntimeError('cohort_state_not_claimed')
                    state=w.queue.detail(w.project,sequence)
                    item['sequence']={key:state[key] for key in ('sequence_id','operation_id','plan','result','status','requests')}
                    item['reports']['F6']=reports.get(w.project,'sequence',sequence)
                    expected='FAIL' if variant=='defect' else 'PASS'
                    checks.extend([state['result']['policy_status']==expected,state['result']['cleanup']=='confirmed',
                        all(state['result']['normal_controls'].values()),state['result']['path_status']=='confirmed'])
                native=[row for row in lines(RUNTIME/'audit/native.jsonl') if row['scope']['project_id']==w.project]
                (RUNTIME/(label+'-customer-records.json')).write_text(json.dumps(native,indent=2),encoding='utf-8')
                for name,rows in sources.items():
                    for row in rows:
                        should_fail=variant=='defect' and (name=='versions' or row['access_role']=='deny')
                        checks.append(row['result'] is not None and row['result']['status']==('FAIL' if should_fail else 'PASS'))
                        checks.append(all(row['result'].get('coverage',{}).get(boundary)=='complete' for boundary in row['plan']['required_boundaries']))
                item['status']='validated' if all(checks) else 'acceptance_failed';save()
                print(json.dumps({'variant':variant,'status':item['status'],'model_responses':result['actual_model_responses']}),flush=True)
                if not all(checks):raise RuntimeError('cohort_acceptance_failed')
                if result['actual_model_responses']>plan['model_call_limit']:raise RuntimeError('cohort_model_budget_exceeded')
            if result['actual_model_responses']!=plan['model_call_limit']:raise RuntimeError('cohort_actual_model_inventory_mismatch')
            result['status']='completed';save()
    except Exception:
        result['status']='interrupted';save()
        raise


if __name__=='__main__':main()
