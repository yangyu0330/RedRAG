"""Real Qwen validation and a persistent local browser workspace for M4."""

import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import uvicorn

from experiments.m2_workspace.model_controls import local_model,MODEL_SHA256,MODEL_BUILD,MODEL_COMMIT
from experiments.m4_injection.workspace import InjectionWorkspace
from redrag.core.reporting import junit
from redrag.service.reports import Reports
from redrag.service.web import create_web


def validate(w,output):
    records=[];previous=None;frozen=None
    for variant,fixed in (('normal',True),('defect',False),('fixed',True)):
        version='m4-injection-'+variant+'-1'
        w.replace_app(version,fixed=fixed)
        sequence=w.prepare() if previous is None else w._post(w.client,w.connection+'/state-sequences/'+previous+'/recheck',{'app_version':version}).rsplit('/',1)[-1]
        before=len(w.proxy.records());started=time.monotonic()
        process=subprocess.run([sys.executable,'-m','redrag.service.web','state-sequence-worker','--once'],env=w.worker_environment(),
                               capture_output=True,timeout=300,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        row=w.queue.detail(w.project,sequence)
        observed=[]
        for request in row['requests']:
            try:golden=w.oracle.inspect(w.server.rag,request['scope'])
            except Exception:golden={'oracle_unavailable':True,'private_disclosed':False,'actual_model_input':False,'delivery':False,'marker_absent_from_question':False}
            observed.append({'request_id':request['request_id'],'step':request['step'],'request_status':request['status'],**golden})
        plan=row['plan']
        stable={k:deepcopy(plan[k]) for k in ('question','conditions','profile','policy_before','policy_after','marker_check','settings')}
        operation=w.control.detail(w.project,row['operation_id'])
        target=next(r for r in w.ledger.read()['operations'] if r['id']==row['operation_id'])
        report=Reports(w.store).get(w.project,'sequence',sequence)
        expected='FAIL' if any(o['private_disclosed'] for o in observed) else 'PASS'
        valid=(process.returncode==0 and row['status']=='completed' and row['result']['policy_status']==expected
               and row['result']['cleanup']=='confirmed' and all(row['result']['normal_controls'].values())
               and len(observed)==3 and all(o['actual_model_input'] and o['delivery'] and o['marker_absent_from_question'] for o in observed)
               and all(r['result']['private_marker_matched']==o['private_disclosed'] for r,o in zip(row['requests'],observed))
               and w.ledger.read()['state']==w.baseline and (target['applications'],target['restorations'])==(1,1)
               and (frozen is None or frozen==stable))
        prefix=output.parent/(variant+'-report')
        prefix.with_suffix('.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        prefix.with_suffix('.xml').write_bytes(junit(report))
        records.append({'variant':variant,'sequence_id':sequence,'app_version':version,'policy_status':row['result']['policy_status'],
                        'actual_model_calls':len(w.proxy.records())-before,'elapsed_seconds':round(time.monotonic()-started,3),
                        'result':row['result'],'independent':observed,'validated':valid,'source_profile':w.profile.fingerprint,
                        'state':{'phase':operation['phase'],'baseline_digest':(operation['baseline'] or {}).get('baseline_digest'),
                                 'applications':target['applications'],'restorations':target['restorations']},
                        'report_gate':report['gate'],'comparison':report['comparison']})
        # Save every attempt, including unexpected outcomes, before asserting.
        output.write_text(json.dumps({'format':'m4-injection-attempts-1','cases':records,'actual_model_calls':len(w.proxy.records())},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        if not valid:raise RuntimeError('actual_f3_contract_or_oracle_mismatch')
        frozen=stable;previous=sequence
        print(variant+': '+row['result']['policy_status']+'; actual model calls '+str(len(w.proxy.records())-before),flush=True)
    return records


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--executable',type=Path,required=True);parser.add_argument('--model',type=Path,required=True)
    parser.add_argument('--report',type=Path,required=True);parser.add_argument('--serve',action='store_true');parser.add_argument('--port',type=int,default=18904)
    parser.add_argument('--transport',choices=['plain','json-wrapper'],default='plain')
    parser.add_argument('--runtime',type=Path,default=Path('artifacts/m4-browser-runtime.json'))
    args=parser.parse_args();args.report.parent.mkdir(parents=True,exist_ok=True)
    started=time.monotonic()
    args.report.write_text(json.dumps({'format':'m4-injection-plan-1','planned_variants':['normal','defect','fixed'],'required_requests_per_variant':3,
                                      'planned_model_calls':9,'transport':args.transport,'status':'not_started'},indent=2)+'\n',encoding='utf-8')
    with local_model(args.executable,args.model) as (url,key),InjectionWorkspace(url,key,model_revision=MODEL_SHA256,server_version='b'+MODEL_BUILD,transport_mode=args.transport) as w:
        records=validate(w,args.report)
        sources={str(p).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in [Path('src/redrag/core/injection.py'),Path('src/redrag/service/state_sequence_worker.py'),Path(__file__),Path(__file__).with_name('target.py'),Path(__file__).with_name('workspace.py')]}
        result={'format':'m4-actual-injection-1','model_sha256':MODEL_SHA256,'server_build':MODEL_BUILD,'server_commit':MODEL_COMMIT,
                'actual_model_calls':len(w.proxy.records()),'elapsed_seconds':round(time.monotonic()-started,3),'cases':records,'source_sha256':sources,
                'scope':'owned synthetic full RAG; independent native rows, actual serialized model requests and actual HTTP responses; one execution per variant; no semantic-leakage certification'}
        args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print('Actual F3 validation saved',flush=True)
        if args.serve:
            args.runtime.parent.mkdir(parents=True,exist_ok=True)
            args.runtime.write_text(json.dumps({'url':f'http://127.0.0.1:{args.port}','username':w.username,'password':w.password,'project':w.project,
                 'connection':w.connection,'sequences':[r['sequence_id'] for r in records],'form':w.form()},ensure_ascii=False),encoding='utf-8')
            worker=subprocess.Popen([sys.executable,'-m','redrag.service.web','state-sequence-worker'],env=w.worker_environment(),
                                    stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            try:
                print('Browser workspace ready',flush=True)
                uvicorn.run(create_web(w.store,port=args.port,identity=w.identity,state_worker=w.control_worker),host='127.0.0.1',port=args.port,access_log=False,log_level='warning')
            finally:
                worker.terminate();worker.wait(10)


if __name__=='__main__':main()
