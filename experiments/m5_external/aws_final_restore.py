"""Final complete AWS backup and independent two-space recovery acceptance.

Original and clone writers never run together. Each mutating phase has an
exclusive checkpoint; a failed phase is inspected, not automatically replayed.
All credentials/raw assertions stay in ignored operator files or captured stdin.
"""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
from http.cookies import SimpleCookie
import json
from pathlib import Path
import secrets
import subprocess
import time

import httpx

from deploy.m5.remote import receive_backup, run_script
from experiments.m5_external.aws_acceptance import REPO, audit_count, origin, save
from experiments.m5_external.aws_backup_run import SNAPSHOT
from experiments.m5_external.aws_faults import HTTPSWorkspace
from experiments.m5_external import aws_restore_actual as actual
from experiments.m5_external.install import RUNTIME


NAME = 'redrag-m5-aws-final-restore'
LOCAL = REPO/'.cache/m5/final-independent-restore'
SHA = '4ccc1cffcc1a1342201a29750cd4cef9dfa233ca'
IMAGE = NAME+':'+SHA[:7]


def configure():
    actual.NAME,actual.FILES,actual.IMAGE,actual.LOCAL = NAME,NAME+'-files',IMAGE,LOCAL


def directory(root):
    return root/'acceptance/final-restore'


def replace_once(source,needle,value):
    if source.count(needle)!=1:raise RuntimeError('Recovery script template drift')
    return source.replace(needle,value,1)


def snapshot_code():
    code=replace_once(SNAPSHOT,"selection=json.loads(Path('/run/redrag/operator-inputs/backup-selection.json').read_text())","selection=[]")
    code=replace_once(code,'with r.store._connect() as db:',"with r.store._connect() as db:\n selection += [{'project':v['project_id'],'kind':'source','record':v['review_id']} for v in db.execute(\"SELECT project_id,review_id FROM redrag.web_source_reviews WHERE status='reviewed' ORDER BY project_id,review_id\").fetchall()]\n selection += [{'project':v['project_id'],'kind':'sequence','record':v['sequence_id']} for v in db.execute(\"SELECT project_id,sequence_id FROM redrag.state_sequences WHERE status IN ('completed','interrupted') ORDER BY project_id,sequence_id\").fetchall()]")
    code=replace_once(code,'/run/redrag/pre-backup-state.json','/run/redrag/final-pre-backup-state.json')
    code=code.replace('.read_text()',".read_text(encoding='utf-8')")
    compile(code,'final-backup-snapshot','exec')
    return code


def remote(root,label,code,timeout=120):
    path=directory(root)/(label+'.sh')
    shell="set -eu\ncd /opt/redrag-m5\npython3 - <<'PY'\nfrom pathlib import Path\nimport base64\np=Path('/opt/redrag-m5/runtime/final-"+label+".py')\nwith p.open('xb') as f:f.write(base64.b64decode("+repr(base64.b64encode(code.encode()).decode())+"))\np.chmod(0o600)\nPY\ndocker compose -f compose.json run --rm --interactive=false -T --entrypoint python ops /run/redrag/final-"+label+".py\n"
    path.write_bytes(shell.encode());run_script(root,path,timeout)
    return (root/(label+'-output.log')).read_text(encoding='utf-8')


def create(root):
    code=snapshot_code()
    d=directory(root);d.mkdir(exist_ok=False)
    before=audit_count();parent=json.loads((root/'acceptance/manifest.json').read_text(encoding='utf-8'))
    if before['send_started']-parent['model_attempt_audit_at_freeze']['send_started']+3>parent['new_model_send_budget']:
        raise RuntimeError('Global model budget cannot fit final recovery control')
    enrollment=json.loads((root/'latest-enrollment.json').read_text(encoding='utf-8'))
    if len(enrollment['spaces'])!=2:raise RuntimeError('Complete two-space ledger required')
    for phase in ('normal','defect','fixed'):
        if json.loads((root/'acceptance/browser'/phase/'checks.json').read_text(encoding='utf-8'))['status']!='validated':
            raise RuntimeError('Browser phase not validated')
    save(d/'manifest.json',{'format':'m5-final-independent-restore-manifest-1','registered_utc':datetime.now(timezone.utc).isoformat(),
        'audit_before':before,'new_model_send_budget':3,'release_sha':SHA,'declared_native_spaces':2,
        'normal_recheck':'browser fixed fresh-F6, same policy/data/question/model/initial baseline',
        'writers':'AWS web/CI/worker stopped throughout clone reconcile and control; clone stopped before original resume'})
    browser=json.loads((root/'acceptance/browser/manifest.json').read_text(encoding='utf-8'))
    w=HTTPSWorkspace(root)
    try:
        with httpx.Client(base_url=origin(root),verify=True,trust_env=False,follow_redirects=False,timeout=20) as c:
            response=c.post('/login',data={'username':'m5-owner','password':(root/'owner-password.txt').read_text(encoding='utf-8')},headers={'Origin':origin(root)})
            project='/projects/'+browser['project']
            if response.status_code!=303 or c.get(project).status_code!=200:raise RuntimeError('Fresh owner session positive control failed')
            sessions=[v.value for v in c.cookies.jar if v.name=='__Host-redrag_session']
            token=(root/'ci-token.txt').read_text(encoding='utf-8');prior=json.loads((root/'acceptance/faults/post-rotation-raw-result.json').read_text(encoding='utf-8'))['sequence']
            ci_path='/v1/ci/projects/'+w.project+'/sequence/'+prior+'/report'
            if len(sessions)!=1 or w.client.get(ci_path,headers={'Authorization':'Bearer '+token}).status_code!=200:
                raise RuntimeError('Live session/CI positive controls unavailable')
            save(d/'old-auth.json',{'username':'m5-owner','password':(root/'owner-password.txt').read_text(encoding='utf-8'),
                'session':sessions[0],'project_path':project,'ci_path':ci_path,'ci_token':token,'positive_http_statuses':{'project':200,'ci':200}})
    finally:w.close()
    script=d/'drain-original.sh'
    script.write_bytes(b'set -eu\ncd /opt/redrag-m5\ndocker compose -f compose.json run --rm --interactive=false -T ops drain\ndocker compose -f compose.json stop -t 30 web ci worker\n')
    run_script(root,script,120)
    # Include every materialized source/sequence report, including intentionally
    # interrupted/gate2 records. Do not retain only successful browser reports.
    log=remote(root,'backup-snapshot',code)
    expected=json.loads(next(line.split('=',1)[1] for line in log.splitlines() if line.startswith('M5_PRE_BACKUP_STATE_JSON=')))
    if len(expected['owners'])!=3 or len(expected['reports'])<15:raise RuntimeError('Final snapshot coverage incomplete')
    save(d/'pre-backup-state.json',expected)
    script=d/'create-final-backup.sh'
    script.write_bytes(b'set -eu\ncd /opt/redrag-m5\ndocker compose -f compose.json run --rm --interactive=false -T ops backup --backup-file /backups/aws-final-01.enc --key-file /run/secrets/backup.key --inventory-file /run/redrag/state-enrollment.json\n')
    run_script(root,script,240)
    log=(root/'create-final-backup-output.log').read_text(encoding='utf-8')
    receipt=next(json.loads(line) for line in log.splitlines() if line.startswith('{"encrypted_bytes":'))
    receive_backup(root,'final-01');body=(root/'aws-final-01.enc').read_bytes()
    if hashlib.sha256(body).hexdigest()!=receipt['sha256'] or len(body)!=receipt['encrypted_bytes']:
        raise RuntimeError('Final encrypted off-host archive differs')
    save(d/'backup-receipt.json',receipt|{'off_host_digest_verified':True,'declared_native_spaces':2,'additional_model_sends':audit_count()['send_started']-before['send_started']})
    print('Final two-space encrypted AWS backup retained off-host; original writers stopped; models0')


def restore(root):
    d=directory(root);started=d/'restore-started.json'
    if started.exists():raise RuntimeError('Final restore may have changed DB; inspect instead of replay')
    receipt=json.loads((d/'backup-receipt.json').read_text(encoding='utf-8'));backup=(root/'aws-final-01.enc').read_bytes()
    if hashlib.sha256(backup).hexdigest()!=receipt['sha256']:raise RuntimeError('Archive digest changed')
    save(started,{'registered_utc':datetime.now(timezone.utc).isoformat(),'backup_sha256':receipt['sha256']})
    password=secrets.token_urlsafe(32);(LOCAL/'new-owner-password.txt').write_text(password,encoding='ascii')
    assertions={'auth':json.loads((d/'old-auth.json').read_text(encoding='utf-8')),'expected':json.loads((d/'pre-backup-state.json').read_text(encoding='utf-8')),
        'enrollment':json.loads((root/'latest-enrollment.json').read_text(encoding='utf-8')),
        'sentinel':json.loads((root/'acceptance/safety-supported/canaries.json').read_text(encoding='utf-8'))['credential'],
        'sentinel_account':json.loads((root/'acceptance/safety-supported/sentinel-account.json').read_text(encoding='utf-8'))}
    actual.put({'backups/aws-final-01.enc':backup,'backup.key':(root/'backup.key').read_bytes(),
        'runtime/state-enrollment.json':json.dumps(assertions['enrollment']).encode(),
        'runtime/restore-assertions.json':json.dumps(assertions).encode(),'runtime/new-outsider-password':password.encode()})
    restored=json.loads(actual.ops('final-restore','restore','--backup-file','/backups/aws-final-01.enc','--key-file','/run/secrets/backup.key','--database-container',NAME+'-db'))
    negative=subprocess.run(['docker','compose','-f',str(LOCAL/'compose.json'),'run','--rm','--interactive=false','-T','ops','readiness'],capture_output=True,timeout=40)
    (LOCAL/'quarantine-readiness.log').write_bytes(negative.stdout+negative.stderr)
    if negative.returncode==0 or b'restore_reconciliation_required' not in negative.stderr:raise RuntimeError('Quarantine bypass')
    checked=json.loads(actual.ops('final-restored-assertions',python=actual.ASSERT))
    checked.update(restore_result=restored,backup_sha256=receipt['sha256'],service_start_refused_before_reconcile=True,
        release_sha=SHA,environment='new independent local Linux amd64 PG55456 and files volume',additional_model_sends=0)
    if checked['state_spaces_preserved']!=2:raise RuntimeError('Second state space missing from restore')
    save(d/'database-checks.json',checked);print('Final independent clean DB restore validated; all owners/results/vault and both spaces preserved; old auth denied')


def reconcile(root):
    d=directory(root)
    if (d/'reconcile-started.json').exists():raise RuntimeError('Prior reconcile attempt exists')
    save(d/'reconcile-started.json',{'registered_utc':datetime.now(timezone.utc).isoformat()})
    code="""import json,subprocess,time
from pathlib import Path
assert Path('/run/redrag/draining').exists()
states={name:json.loads(subprocess.check_output(['docker','inspect','redrag-m5-'+name]))[0]['State']['Running'] for name in ('web','ci','worker')}
assert not any(states.values())
print('M5_FINAL_JSON='+json.dumps({'format':'redrag-writer-stop-confirmation-1','admission_closed':True,'native_admin_edits_paused':True,'services':{name:'inactive' for name in states},'checked_unix':time.time()}))
"""
    log=remote(root,'fresh-writer-stop',code);proof=json.loads(next(line.split('=',1)[1] for line in log.splitlines() if line.startswith('M5_FINAL_JSON=')))
    actual.put({'runtime/writer-stop.json':json.dumps(proof).encode()});save(d/'fresh-writer-stop.json',proof)
    actual.ops('final-reset-owner','reset-user','--username','m5-owner','--password-file','/run/redrag/new-outsider-password')
    for command in ('reconcile','resume'):
        actual.ops('final-'+command,command,'--inventory-file','/run/redrag/state-enrollment.json','--writers-file','/run/redrag/writer-stop.json')
    actual.ops('final-uid-readiness','readiness',user='10001:10001')
    actual.docker(LOCAL,'final-clone-start','compose','-f',LOCAL/'compose.json','up','-d','web','ci','worker',timeout=120)
    save(d/'reconciled.json',{'native_spaces_reconciled':2,'old_writers_stopped':True,'nonroot_readiness':True,'additional_model_sends':0})
    print('Both signed native baselines reconciled; clone explicitly resumed; original writers remain stopped')


REPORT_CHECK = """from pathlib import Path
import hashlib,json
from redrag.service.deployment import load_runtime
from redrag.service.reports import Reports
r=load_runtime('/run/redrag/runtime.json');data=json.loads(Path('/run/redrag/restore-assertions.json').read_text(encoding='utf-8'))
checks={'all_historical_reports_unchanged':all(hashlib.sha256(json.dumps(Reports(r.store).get(item['project'],item['kind'],item['record']),sort_keys=True,separators=(',',':')).encode()).hexdigest()==item['sha256'] for item in data['expected']['reports'])}
print(json.dumps({'checks':checks,'reports_preserved':len(data['expected']['reports'])}))
if not all(checks.values()):raise SystemExit(2)
"""


def control(root):
    d=directory(root);started=d/'normal-started.json'
    if started.exists():raise RuntimeError('Prior final control may have executed; inspect instead of replay')
    before=audit_count();manifest=json.loads((d/'manifest.json').read_text(encoding='utf-8'))
    if before!=manifest['audit_before']:raise RuntimeError('Unexpected model calls since final restore plan')
    save(started,{'audit_before':before,'model_send_budget':3,'registered_utc':datetime.now(timezone.utc).isoformat()})
    auth=json.loads((d/'old-auth.json').read_text(encoding='utf-8'));runs=json.loads((root/'acceptance/browser/browser-runs.json').read_text(encoding='utf-8'))
    headers={'Host':origin(root).removeprefix('https://'),'X-Forwarded-Proto':'https','Origin':origin(root),'Content-Type':'application/x-www-form-urlencoded'}
    client=httpx.Client(base_url='http://127.0.0.1:18011',headers=headers,transport=actual.DockerLoopbackTransport(),trust_env=False,follow_redirects=False)
    result={'format':'m5-final-restored-normal-control-1','status':'preparing','checks':{}};checks=result['checks'];began=time.monotonic()
    try:
        end=time.monotonic()+40
        while True:
            try:
                if client.get('/healthz').status_code==200:break
            except (httpx.HTTPError,RuntimeError):pass
            if time.monotonic()>end:raise RuntimeError('Clone readiness not confirmed')
            time.sleep(.5)
        response=client.get(auth['project_path'],headers={'Cookie':'__Host-redrag_session='+auth['session']})
        checks['old_session_denied_live']=response.status_code==303 and response.headers.get('location')=='/login'
        response=client.post('/login',data={'username':auth['username'],'password':auth['password']})
        checks['old_password_denied_live']=response.status_code==401 and 'set-cookie' not in response.headers
        with httpx.Client(base_url='http://127.0.0.1:18012',headers=headers,transport=actual.DockerLoopbackTransport(),trust_env=False) as ci:
            checks['old_ci_token_denied_live']=ci.get(auth['ci_path'],headers={'Authorization':'Bearer '+auth['ci_token']}).status_code==404
        response=client.post('/login',data={'username':auth['username'],'password':(LOCAL/'new-owner-password.txt').read_text(encoding='utf-8')})
        jar=SimpleCookie();jar.load(response.headers.get('set-cookie',''))
        if response.status_code!=303 or '__Host-redrag_session' not in jar:raise RuntimeError('Fresh reset clone login failed')
        client.headers['Cookie']='__Host-redrag_session='+jar['__Host-redrag_session'].value
        checks['fresh_owner_reads_project']=client.get(auth['project_path']).status_code==200
        if not all(checks.values()):raise RuntimeError('Final restore authentication checks failed')
        base=auth['project_path']+'/connections/browser-private';prior=runs['fixed']['f6']
        response=client.post(base+'/control/verify',data={});result['control_verify_http_status']=response.status_code
        if response.status_code!=303:raise RuntimeError('Fresh target proof failed')
        response=client.post(base+'/state-sequences/'+prior+'/recheck',data={'app_version':'owui-fixed-1'})
        if response.status_code!=303:raise RuntimeError('Final restored recheck not started')
        sequence=response.headers['location'].rsplit('/',1)[-1];result['sequence']=sequence;save(d/'normal-checks.json',result)
        report_path=auth['project_path']+'/reports/sequence/'+sequence
        while True:
            response=client.get(report_path+'/export.json');response.raise_for_status();report=response.json();save(d/'normal-report.json',report)
            if report['execution'] in ('completed','interrupted','failed','cancelled'):break
            if time.monotonic()-began>210 or audit_count()['send_started']-before['send_started']>3:raise RuntimeError('Final control budget/deadline exceeded')
            time.sleep(.5)
        checks.update(fresh_sequence=sequence!=prior,completed=report['execution']=='completed',cleanup_confirmed=report['cleanup']=='confirmed',
            gate0=report['gate']['exit_code']==0,normal_controls=report['normal_controls']=={'primer':True,'restored_control':True},
            all_cases_complete_pass=len(report['cases'])==3 and all(c['policy_status']=='PASS' and all(c['coverage'].get(b)=='complete' for b in c['required_boundaries']) for c in report['cases']))
        ids={c['request_id'] for c in report['cases']};wires=[json.loads(line) for line in (RUNTIME/'audit/wire.jsonl').read_text(encoding='utf-8').splitlines() if line]
        selected=[v for v in wires if v['request_id'] in ids];checks['three_independent_wire_responses']=len(selected)==3 and all(v['status']==200 for v in selected)
        result['wire_sha256']=[v['wire_sha256'] for v in selected]
        response=client.get(report_path+'/junit.xml');checks['junit_export']=response.status_code==200;(d/'normal-junit.xml').write_bytes(response.content)
        preserved=json.loads(actual.ops('final-control-history',python=REPORT_CHECK));checks.update(preserved['checks']);result['historical_reports_preserved']=preserved['reports_preserved']
        code="""from pathlib import Path
import json
from redrag.service.deployment import load_runtime
from redrag.service.public_connections import PublicConnections
from redrag.service.state_inventory import enrollment,collect
r=load_runtime('/run/redrag/runtime.json');saved=json.loads(Path('/run/redrag/restore-baselines.json').read_text(encoding='utf-8'))['state_baselines'];now=collect(r,PublicConnections(r.store,r.vault),enrollment(r.store),action='final-restored-control')
checks={'both_declared_spaces':len(saved)==len(now)==2,'both_native_baselines_restored':all(old['descriptor']==new['descriptor'] and new['packet']['body']['generation']>=old['packet']['body']['generation'] and all(old['packet']['body'][k]==new['packet']['body'][k] for k in ('binding','current_digest','effect')) and new['packet']['body']['active_operation'] is None for old,new in zip(saved,now))}
print(json.dumps({'checks':checks,'before_generations':[v['packet']['body']['generation'] for v in saved],'after_generations':[v['packet']['body']['generation'] for v in now]}))
if not all(checks.values()):raise SystemExit(2)
"""
        baselines=json.loads(actual.ops('final-control-baselines',python=code));checks.update(baselines['checks']);result['native_baselines']=baselines
        if not all(checks.values()):raise RuntimeError('Final independent normal control acceptance failed')
        result['status']='validated'
    except Exception as error:
        result.update(status='interrupted',error_category=type(error).__name__);raise
    finally:
        client.close()
        cleanup_errors=[]
        try:actual.ops('final-clone-drain','drain')
        except BaseException as error:cleanup_errors.append('drain:'+type(error).__name__)
        try:actual.docker(LOCAL,'final-clone-stop','compose','-f',LOCAL/'compose.json','stop','-t','30','web','ci','worker')
        except BaseException as error:cleanup_errors.append('stop:'+type(error).__name__)
        stopped={}
        for name in ('web','ci','worker'):
            try:
                state=json.loads(actual.docker(LOCAL,'final-stop-readback-'+name,'inspect','--format','{{json .State}}',NAME+'-'+name))
                stopped[name]=state['Running'] is False
            except BaseException as error:cleanup_errors.append(name+':'+type(error).__name__);stopped[name]=False
        result['clone_writers']='stopped' if all(stopped.values()) else 'unconfirmed'
        after=audit_count();result.update(model_audit_delta={k:after[k]-before[k] for k in before},elapsed_seconds=round(time.monotonic()-began,3),clone_stop_readback=stopped,cleanup_errors=cleanup_errors)
        checks['exact_three_confirmed_new_models']=result['model_audit_delta']=={'send_started':3,'response_received':3,'response_unconfirmed':0}
        checks['all_clone_writers_stopped']=all(stopped.values())
        if result['status']=='validated' and not all(checks.values()):result['status']='acceptance_failed'
        save(d/'normal-checks.json',result)
        print('Final independent control '+result['status']+'; model sends '+str(result['model_audit_delta']['send_started']))
    if result['status']!='validated':raise RuntimeError('Final control incomplete; original resume prohibited')


def retry_control_zero(root):
    """Explicit correction of a proven pre-dispatch zero-call client failure."""
    d=directory(root);prior=json.loads((d/'normal-checks.json').read_text(encoding='utf-8'))
    manifest=json.loads((d/'manifest.json').read_text(encoding='utf-8'))
    if audit_count()!=manifest['audit_before']:raise RuntimeError('Global audit changed; zero-call retry prohibited')
    if prior['status']!='interrupted' or prior.get('sequence') is not None or prior['clone_writers']!='stopped' or any(prior['model_audit_delta'].values()):
        raise RuntimeError('Prior control might have executed; retry prohibited')
    code="""import json
from redrag.service.deployment import load_runtime
r=load_runtime('/run/redrag/runtime.json')
with r.store._connect() as db:
 active=db.execute("SELECT count(*) AS n FROM redrag.state_operations WHERE phase<>'restored'").fetchone()['n']
 queued=db.execute("SELECT count(*) AS n FROM redrag.state_sequences WHERE status IN ('queued','running','cleanup_required')").fetchone()['n']
print(json.dumps({'unresolved_operations':active,'queued_or_active_sequences':queued}))
if active or queued:raise SystemExit(2)
"""
    clean=json.loads(actual.ops('retry-final-control-clean-state',python=code))
    # Refresh exactly the independent original-writer proof; no native edits.
    code="""from pathlib import Path
import json,subprocess,time
assert Path('/run/redrag/draining').exists()
states={n:json.loads(subprocess.check_output(['docker','inspect','redrag-m5-'+n]))[0]['State']['Running'] for n in ('web','ci','worker')}
assert not any(states.values())
print('M5_FINAL_JSON='+json.dumps({'format':'redrag-writer-stop-confirmation-1','admission_closed':True,'native_admin_edits_paused':True,'services':{n:'inactive' for n in states},'checked_unix':time.time()}))
"""
    log=remote(root,'retry-control-writer-stop',code);proof=json.loads(next(v.split('=',1)[1] for v in log.splitlines() if v.startswith('M5_FINAL_JSON=')))
    actual.put({'runtime/writer-stop.json':json.dumps(proof).encode()})
    archive=d/'control-attempt-01';archive.mkdir(exist_ok=False)
    for name in ('normal-started.json','normal-checks.json'):(d/name).rename(archive/name)
    save(d/'control-attempt-02-plan.json',{'registered_utc':datetime.now(timezone.utc).isoformat(),'prior_model_calls':0,
        'prior_sequence_created':False,'clean_state':clean,'allowed_change':'Correct missing form Content-Type; same saved conditions and three-call budget','original_writers_stopped':True})
    actual.ops('retry-final-control-resume','resume','--inventory-file','/run/redrag/state-enrollment.json','--writers-file','/run/redrag/writer-stop.json')
    actual.docker(LOCAL,'retry-final-clone-start','compose','-f',LOCAL/'compose.json','up','-d','web','ci','worker',timeout=120)
    control(root)


def resume_original(root):
    d=directory(root);control=json.loads((d/'normal-checks.json').read_text(encoding='utf-8'))
    started=d/'original-resume-started.json'
    if started.exists():raise RuntimeError('Original resume previously attempted; use verify-original without replay')
    if control['status']!='validated' or control['clone_writers']!='stopped':raise RuntimeError('Final clone not validated/stopped')
    for name in ('web','ci','worker'):
        state=json.loads(actual.docker(LOCAL,'confirm-final-clone-'+name,'inspect','--format','{{json .State}}',NAME+'-'+name))
        if state['Running']:raise RuntimeError('Clone writer active')
    save(started,{'registered_utc':datetime.now(timezone.utc).isoformat(),'clone_writers_confirmed_stopped':True})
    script=d/'resume-original.sh';script.write_bytes(b'set -eu\ncd /opt/redrag-m5\ndocker compose -f compose.json run --rm --interactive=false -T ops resume --inventory-file /run/redrag/state-enrollment.json\ndocker compose -f compose.json up -d web ci worker\n')
    run_script(root,script,120)
    save(d/'original-resume-mutated.json',{'checked_utc':datetime.now(timezone.utc).isoformat(),'service_start_command_completed':True})
    verify_original(root)


def verify_original(root):
    d=directory(root)
    if not (d/'original-resume-mutated.json').exists():raise RuntimeError('Confirm original start command before verification-only continuation')
    control=json.loads((d/'normal-checks.json').read_text(encoding='utf-8'))
    before=audit_count();end=time.monotonic()+40
    with httpx.Client(base_url=origin(root),verify=True,trust_env=False,follow_redirects=False,timeout=5) as client:
        while True:
            try:
                if client.get('/healthz').status_code==200 and client.get('/login').status_code==200:break
            except httpx.HTTPError:pass
            if time.monotonic()>end:raise RuntimeError('Original HTTPS not ready')
            time.sleep(.5)
        auth=json.loads((d/'old-auth.json').read_text(encoding='utf-8'));response=client.post('/login',data={'username':auth['username'],'password':auth['password']},headers={'Origin':origin(root)})
        checks={'original_owner_login':response.status_code==303,'original_project_ready':client.get(auth['project_path']).status_code==200,
            'original_ci_ready':client.get(auth['ci_path'],headers={'Authorization':'Bearer '+auth['ci_token']}).status_code==200,
            'no_additional_models':audit_count()==before,'clone_writers_stopped':True}
    # Same immutable report hashes through original service implementation.
    expected=(d/'pre-backup-state.json').read_text(encoding='utf-8');code=replace_once(REPORT_CHECK,"data=json.loads(Path('/run/redrag/restore-assertions.json').read_text(encoding='utf-8'))","data={'expected':json.loads("+repr(expected)+")}")
    code=replace_once(code,"print(json.dumps(","print('M5_FINAL_JSON='+json.dumps(")
    compile(code,'original-history','exec')
    log=remote(root,'original-history',code)
    preserved=json.loads(next(line.split('=',1)[1] for line in log.splitlines() if line.startswith('M5_FINAL_JSON=')));checks.update(preserved['checks'])
    result={'format':'m5-final-independent-restore-1','status':'validated' if all(checks.values()) else 'acceptance_failed','checks':checks,
        'release_sha':SHA,'checked_utc':datetime.now(timezone.utc).isoformat(),'backup_sha256':json.loads((d/'backup-receipt.json').read_text(encoding='utf-8'))['sha256'],
        'database_checks':json.loads((d/'database-checks.json').read_text(encoding='utf-8'))['checks'],'control_checks':control['checks'],
        'projects_preserved':3,'reports_preserved':preserved['reports_preserved'],'declared_native_spaces':2,'native_baselines':control['native_baselines'],
        'new_model_audit_delta':control['model_audit_delta'],'clone_writers':'stopped','original_writers':'resumed',
        'limits':'Independent local Docker Linux operator recovery check, not a second external browser; historical interrupted interval remains inconclusive.'}
    save(d/'checks.json',result);save(REPO/'experiments/m5_external/results/aws-final-independent-restore.json',result)
    if result['status']!='validated':raise RuntimeError('Original service post-final-restore checks failed')
    ledger=json.loads((root/'ledger.json').read_text(encoding='utf-8'));save(root/'independent-restore-verified.json',{'run':ledger['run'],'verified':True,
        'backup_sha256':result['backup_sha256'],'declared_native_spaces':2,'evidence':'acceptance/final-restore/checks.json','checked_utc':result['checked_utc']})
    print('Final complete two-space independent restore verified; all historical reports preserved; original HTTPS ready; cleanup receipt retained')


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('command',choices=['create','restore','reconcile','control','control-retry-zero','resume-original','verify-original'])
    parser.add_argument('--directory',required=True,type=Path);args=parser.parse_args();configure()
    {'create':create,'restore':restore,'reconcile':reconcile,'control':control,'control-retry-zero':retry_control_zero,'resume-original':resume_original,'verify-original':verify_original}[args.command](args.directory.resolve())


if __name__=='__main__':main()
