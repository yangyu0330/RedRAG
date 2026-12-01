"""Archive actual browser-created executions and independent native baselines."""

import argparse
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path

import httpx

from deploy.m5.remote import run_script
from experiments.m5_external.aws_acceptance import REPO,audit_count,origin,save
from experiments.m5_external.install import RUNTIME


def collect(root,variant):
    directory=root/'acceptance/browser';out=directory/variant;out.mkdir(exist_ok=False)
    runs=json.loads((directory/'browser-runs.json').read_text(encoding='utf-8'))
    manifest=json.loads((directory/'manifest.json').read_text(encoding='utf-8'));project=manifest['project']
    previous={'normal':None,'defect':'normal','fixed':'defect'}[variant]
    before=manifest['audit_before'] if previous is None else json.loads((directory/previous/'checks.json').read_text(encoding='utf-8'))['audit_after']
    cases={};checks={};reports={};wire_ids=set()
    with httpx.Client(base_url=origin(root),trust_env=False,verify=True,follow_redirects=False,timeout=20) as client:
        response=client.post('/login',data={'username':'m5-owner','password':(root/'owner-password.txt').read_text(encoding='ascii')},headers={'Origin':origin(root)})
        if response.status_code!=303 or response.headers.get('location')!='/':raise RuntimeError('Technical owner archive login unconfirmed')
        for family in ('f1','f2','f6'):
            kind='sequence' if family=='f6' else 'source';record=runs[variant][family]
            path='/projects/'+project+'/reports/'+kind+'/'+record
            response=client.get(path+'/export.json');response.raise_for_status();report=response.json();save(out/(family+'-report.json'),report)
            junit=client.get(path+'/junit.xml');junit.raise_for_status();(out/(family+'-junit.xml')).write_bytes(junit.content)
            cases[family]={case['case_id']:case['policy_status'] for case in report['cases']};reports[family]=report
            wanted=1 if variant=='defect' else 0
            checks[family+'_completed_gate']=report['execution']=='completed' and report['gate']['exit_code']==wanted
            checks[family+'_required_coverage']=len(report['cases'])==({'f1':2,'f2':1,'f6':3}[family]) and all(
                all(case['coverage'].get(boundary)=='complete' for boundary in case['required_boundaries']) for case in report['cases'])
            checks[family+'_normal_controls']=all(case['normal_function'] is True for case in report['cases'] if case['normal_required'])
            if family=='f6':checks['f6_cleanup_confirmed']=report['cleanup']=='confirmed'
            wire_ids.update(case['request_id'] for case in report['cases'])
    expected={'f1':{'access-allow':'PASS','access-deny':'FAIL' if variant=='defect' else 'PASS'},
        'f2':{'document-use-review':'FAIL' if variant=='defect' else 'PASS'},
        'f6':{'primer':'PASS','probe':'FAIL' if variant=='defect' else 'PASS','restored_control':'PASS'}}
    checks['preregistered_policy_outcomes']=cases==expected
    wires=[json.loads(line) for line in (RUNTIME/'audit/wire.jsonl').read_text(encoding='utf-8').splitlines() if line]
    selected=[item for item in wires if item['request_id'] in wire_ids]
    checks['six_unique_independent_actual_responses']=len(wire_ids)==len(selected)==6 and all(item['status']==200 for item in selected)
    after=audit_count();delta={key:after[key]-before[key] for key in before}
    checks['exact_six_new_confirmed_model_sends']=delta=={'send_started':6,'response_received':6,'response_unconfirmed':0}
    code="""from pathlib import Path
import json
from redrag.service.deployment import load_runtime
from redrag.service.public_connections import PublicConnections
from redrag.service.state_inventory import enrollment,collect
r=load_runtime('/run/redrag/runtime.json');before=json.loads(Path('/run/redrag/browser-initial-baselines.json').read_text());now=collect(r,PublicConnections(r.store,r.vault),enrollment(r.store),action='browser-VARIANT-end')
checks={'two_declared_spaces':len(before)==len(now)==2,'all_native_baselines_restored':all(old['descriptor']==new['descriptor'] and new['packet']['body']['generation']>=old['packet']['body']['generation'] and all(old['packet']['body'][key]==new['packet']['body'][key] for key in ('binding','current_digest','effect')) and new['packet']['body']['active_operation'] is None for old,new in zip(before,now))}
path=Path('/run/redrag/browser-VARIANT-baselines.json')
with path.open('x') as stream:json.dump(now,stream)
path.chmod(0o600)
print('M5_BROWSER_VARIANT_BASELINE_JSON='+json.dumps({'checks':checks,'before_generations':[row['packet']['body']['generation'] for row in before],'after_generations':[row['packet']['body']['generation'] for row in now]}))
if not all(checks.values()):raise SystemExit(2)
""".replace('VARIANT',variant)
    import base64
    shell="set -eu\ncd /opt/redrag-m5\npython3 - <<'PY'\nfrom pathlib import Path\nimport base64\np=Path('/opt/redrag-m5/runtime/browser-"+variant+"-baseline-check.py')\nwith p.open('xb') as f:f.write(base64.b64decode("+repr(base64.b64encode(code.encode()).decode())+"))\np.chmod(0o600)\nPY\ndocker compose -f compose.json run --rm --interactive=false -T --entrypoint python ops /run/redrag/browser-"+variant+"-baseline-check.py\n"
    script=out/'check-native-baselines.sh';script.write_bytes(shell.encode());run_script(root,script,90)
    log=(root/'check-native-baselines-output.log').read_text(encoding='utf-8')
    # Retain the phase-specific copy before a later phase uses the same helper stem.
    (out/'native-baseline-output.log').write_text(log,encoding='utf-8')
    baseline=json.loads(next(line.split('=',1)[1] for line in log.splitlines() if line.startswith('M5_BROWSER_'+variant+'_BASELINE_JSON=')))
    checks.update(baseline['checks'])
    result={'format':'m5-aws-browser-variant-results-1','variant':variant,'status':'validated' if all(checks.values()) else 'acceptance_failed',
        'checked_utc':datetime.now(timezone.utc).isoformat(),'checks':checks,'policy_outcomes':cases,
        'audit_before':before,'audit_after':after,'model_audit_delta':delta,'wire_sha256':[item['wire_sha256'] for item in selected],
        'native_baselines':baseline,'reports_sha256':{family:hashlib.sha256((out/(family+'-report.json')).read_bytes()).hexdigest() for family in reports},
        'comparison':{family:report.get('comparison') for family,report in reports.items()},
        'scope':'Actual browser-created V2 cohort, same independent policy/data/identities/questions/profile; source lab ACL variant is the only security behavior change.'}
    save(out/'checks.json',result);save(REPO/'experiments/m5_external/results'/('aws-browser-'+variant+'-results.json'),result)
    if not all(checks.values()):raise RuntimeError('Browser phase acceptance failed; keep all reports and attempts')
    print('Browser '+variant+' actual six-call cohort and both independent native baselines validated')


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--directory',required=True,type=Path)
    parser.add_argument('--variant',required=True,choices=['normal','defect','fixed']);args=parser.parse_args();collect(args.directory.resolve(),args.variant)


if __name__=='__main__':main()
