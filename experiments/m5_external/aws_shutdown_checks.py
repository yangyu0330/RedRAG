"""Bounded pre-dispatch cancel and final native readback before trial cleanup."""

import argparse
from datetime import datetime,timezone
import json
from pathlib import Path

import httpx

from deploy.m5.remote import run_script
from experiments.m5_external.aws_acceptance import REPO,audit_count,origin,save
from experiments.m5_external.aws_final_restore import remote


def run(root):
    d=root/'acceptance/shutdown';d.mkdir(exist_ok=False);before=audit_count()
    save(d/'manifest.json',{'format':'m5-shutdown-zero-model-plan-1','registered_utc':datetime.now(timezone.utc).isoformat(),
        'new_model_send_budget':0,'scope':'Stop only the trial worker; cancel one new queued recheck before dispatch; retain gate2; read both native spaces; drain and stop original writers.'})
    code="""from pathlib import Path
import json,subprocess
from redrag.service.deployment import load_runtime
from redrag.service.public_connections import PublicConnections
from redrag.service.state_inventory import collect,enrollment
r=load_runtime('/run/redrag/runtime.json')
with r.store._connect() as db:
 if db.execute("SELECT count(*) AS n FROM redrag.state_sequences WHERE status IN ('queued','running','cleanup_required')").fetchone()['n']:raise RuntimeError('Unresolved sequence before shutdown')
v=collect(r,PublicConnections(r.store,r.vault),enrollment(r.store),action='shutdown-freeze')
assert len(v)==2 and all(x['packet']['body']['active_operation'] is None for x in v)
p=Path('/run/redrag/shutdown-native-baselines.json')
with p.open('x') as f:json.dump(v,f)
p.chmod(0o600)
subprocess.run(['docker','stop','-t','30','redrag-m5-worker'],check=True,capture_output=True,timeout=40)
assert json.loads(subprocess.check_output(['docker','inspect','redrag-m5-worker']))[0]['State']['Running'] is False
print('M5_FINAL_JSON='+json.dumps({'worker_stopped':True,'native_spaces':2,'generations':[x['packet']['body']['generation'] for x in v]}))
"""
    log=remote(root,'shutdown-freeze',code);frozen=json.loads(next(x.split('=',1)[1] for x in log.splitlines() if x.startswith('M5_FINAL_JSON=')))
    browser=json.loads((root/'acceptance/browser/manifest.json').read_text(encoding='utf-8'))
    template=json.loads((root/'acceptance/browser/browser-runs.json').read_text(encoding='utf-8'))['fixed']['f6'];project=browser['project']
    with httpx.Client(base_url=origin(root),trust_env=False,verify=True,follow_redirects=False,timeout=20,
            headers={'Origin':origin(root),'Content-Type':'application/x-www-form-urlencoded'}) as c:
        response=c.post('/login',data={'username':'m5-owner','password':(root/'owner-password.txt').read_text(encoding='ascii')})
        if response.status_code!=303:raise RuntimeError('Shutdown owner login failed')
        base='/projects/'+project+'/connections/browser-private/state-sequences/'
        response=c.post(base+template+'/recheck',data={'app_version':'owui-fixed-1'})
        if response.status_code!=303:raise RuntimeError('Cancellation fixture not queued')
        current=response.headers['location'].rsplit('/',1)[-1]
        save(d/'cancel-plan.json',{'sequence':current,'worker_stopped':True,'new_model_send_budget':0})
        response=c.post(base+current+'/cancel',data={})
        checks={'cancel_accepted':response.status_code==303}
        prefix='/projects/'+project+'/reports/sequence/'+current
        response=c.get(prefix+'/export.json');response.raise_for_status();report=response.json();save(d/'cancel-report.json',report)
        junit=c.get(prefix+'/junit.xml');(d/'cancel-junit.xml').write_bytes(junit.content)
        checks.update(cancelled_before_dispatch=report['execution']=='interrupted' and all(case['request_id'] is None for case in report['cases']),
            cancel_not_false_pass=report['gate']['exit_code']==2,junit_export=junit.status_code==200)
    code="""from pathlib import Path
import json
from redrag.service.deployment import load_runtime
from redrag.service.public_connections import PublicConnections
from redrag.service.state_inventory import collect,enrollment
r=load_runtime('/run/redrag/runtime.json');old=json.loads(Path('/run/redrag/shutdown-native-baselines.json').read_text());now=collect(r,PublicConnections(r.store,r.vault),enrollment(r.store),action='shutdown-final-readback')
checks={'both_native_spaces_idle_unchanged':len(old)==len(now)==2 and all(a['descriptor']==b['descriptor'] and all(a['packet']['body'][k]==b['packet']['body'][k] for k in ('binding','generation','current_digest','effect')) and b['packet']['body']['active_operation'] is None for a,b in zip(old,now))}
with r.store._connect() as db:checks['no_unresolved_state_operations']=db.execute("SELECT count(*) AS n FROM redrag.state_operations WHERE phase<>'restored'").fetchone()['n']==0
print('M5_FINAL_JSON='+json.dumps({'checks':checks,'generations':[v['packet']['body']['generation'] for v in now]}))
if not all(checks.values()):raise SystemExit(2)
"""
    log=remote(root,'shutdown-readback',code);native=json.loads(next(x.split('=',1)[1] for x in log.splitlines() if x.startswith('M5_FINAL_JSON=')));checks.update(native['checks'])
    checks['no_model_calls']=audit_count()==before
    if not all(checks.values()):raise RuntimeError('Shutdown cancellation/readback failed; preserve services for diagnosis')
    script=d/'stop-original-writers.sh';script.write_bytes(b'set -eu\ncd /opt/redrag-m5\ndocker compose -f compose.json run --rm --interactive=false -T ops drain\ndocker compose -f compose.json stop -t 30 web ci worker\npython3 - <<\'PY\'\nimport json,subprocess\ns={n:json.loads(subprocess.check_output(["docker","inspect","redrag-m5-"+n]))[0]["State"]["Running"] for n in ("web","ci","worker")}\nassert not any(s.values())\nprint("M5_WRITERS_STOPPED_JSON="+json.dumps({n:True for n in s}))\nPY\n')
    run_script(root,script,120)
    log=(root/'stop-original-writers-output.log').read_text(encoding='utf-8');stopped=json.loads(next(x.split('=',1)[1] for x in log.splitlines() if x.startswith('M5_WRITERS_STOPPED_JSON=')))
    checks['all_original_writers_stopped']=all(stopped.values()) and len(stopped)==3
    result={'format':'m5-aws-precleanup-shutdown-1','status':'validated' if all(checks.values()) else 'acceptance_failed','checks':checks,
        'checked_utc':datetime.now(timezone.utc).isoformat(),'native_generations':native['generations'],'new_model_sends':0,
        'cancel_scope':'Actual HTTPS queued cancellation before dispatch; applied-operation crash/recovery is covered separately.',
        'backup_cutoff':'The final restored backup preserves the20 materialized reports at its cutoff. This later zero-call cancellation JSON/JUnit is retained separately off-host.'}
    save(d/'checks.json',result);save(REPO/'experiments/m5_external/results/aws-shutdown-checks.json',result)
    if result['status']!='validated':raise RuntimeError('Writer stop unconfirmed')
    print('Actual queued cancellation gate2, both idle native spaces and original writer shutdown verified; models0')


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--directory',required=True,type=Path)
    run(parser.parse_args().directory.resolve())


if __name__=='__main__':main()
