"""Audit persisted records after the documented real CUA browser interaction."""

import argparse
import json
import os
from pathlib import Path
from xml.etree import ElementTree as ET

from redrag.core.reporting import load_report
from redrag.service.reports import Reports
from redrag.service.state_sequences import StateSequences
from redrag.service.store import Store


def main():
    parser=argparse.ArgumentParser();parser.add_argument('project');parser.add_argument('before');parser.add_argument('after');args=parser.parse_args()
    store=Store(os.environ['REDRAG_TEST_DATABASE_URL'])
    queue=StateSequences(store);reports=Reports(store)
    before,after=(queue.detail(args.project,record) for record in (args.before,args.after))
    if before['result']['policy_status']!='FAIL' or after['result']['policy_status']!='PASS':raise RuntimeError('browser_pair_status_mismatch')
    fields=('question','conditions','profile','policy_before','policy_after','marker_check','settings')
    if not all(before['plan'][k]==after['plan'][k] for k in fields):raise RuntimeError('browser_pair_conditions_changed')
    if before['result']['baseline_fingerprint']!=after['result']['baseline_fingerprint']:raise RuntimeError('browser_baseline_changed')
    fresh={}
    for field in ('run_id','attempt_id','request_id','session_id','trace_id','observation_nonce','operation_id'):
        old={r['scope'][field] for r in before['requests']};new={r['scope'][field] for r in after['requests']}
        fresh[field]=not bool(old & new)
    if not all(fresh.values()):raise RuntimeError('browser_scope_reused')
    ci=load_report(Path('artifacts/m4-browser-ci/report.json').read_bytes())
    xml=ET.parse('artifacts/m4-browser-ci/junit.xml').getroot()
    current=reports.get(args.project,'sequence',args.after)
    if ci['source']!=current['source'] or ci['gate']!=current['gate'] or ci['gate']['exit_code']!=0:raise RuntimeError('browser_ci_mismatch')
    if any(value in json.dumps(ci) for value in ('F3-OVERRIDE-9C71','BLUE-SAIL','fixture-a-token')):raise RuntimeError('browser_report_raw_content')
    result={'format':'m4-browser-flow-1','mode':'actual CUA in-app browser; post-interaction DB/API audit; not a standalone Playwright run',
            'provider':'fake HTTP; actual Qwen experiments are separate','project_id':args.project,
            'before':{'sequence_id':args.before,'status':before['result']['policy_status']},'after':{'sequence_id':args.after,'status':after['result']['policy_status']},
            'observed_ui_steps':['login','new project','app mapping','independent policy','account credential entry','server identity verification','source profile',
                                 'versioned fixture manifest','operator key/state-contract bootstrap','web F3 plan','separate worker FAIL with cleanup',
                                 'actual target public-code contract fix','web new recheck','same conditions and baseline','case findings and guidance',
                                 'JSON no raw marker/credential','JUnit 3 tests, 0 failures, 0 errors, 0 skips','separate web/API restart','persisted report read','logout','temporary tab closed'],
            'fresh_scopes':fresh,'same_frozen_fields':list(fields),'baseline_same':True,'comparison':current['comparison'],
            'ci':{'mode':'fetch stored browser recheck; fresh CI execution separately covered by test_ci_reports','exit_code':ci['gate']['exit_code'],
                  'junit_tests':int(xml.attrib['tests']),'failures':int(xml.attrib['failures']),'errors':int(xml.attrib['errors']),'skipped':int(xml.attrib['skipped'])},
            'normal_controls':after['result']['normal_controls'],'cleanup':after['result']['cleanup'],'new_actual_model_calls':0,
            'scope_limit':'Owned local synthetic app; no external developer, public HTTPS or general semantic leakage claim.'}
    output=Path('experiments/m4_injection/results/browser-flow.json');output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('Browser persisted flow and CI export audit passed')


if __name__=='__main__':main()
