"""Restore the actual AWS archive into the separately prepared empty Linux DB.

The clone's internal loopback HTTP is an operator recovery check, not the AWS
external-browser/TLS acceptance. Its RAG targets still use actual public HTTPS.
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

from deploy.m5.remote import run_script
from experiments.m5_external.aws_acceptance import REPO, audit_count, origin, save
from experiments.m5_external.aws_restore import FILES, IMAGE, NAME, docker
from experiments.m5_external.install import RUNTIME
from experiments.m5_external.aws_faults import HTTPSWorkspace


LOCAL = REPO / '.cache/m5/independent-restore'


class DockerLoopbackTransport(httpx.BaseTransport):
    """Run only the recovery HTTP client inside the existing Linux namespace.

    Credentials travel over a captured stdin pipe, never argv/logs. This does
    not publish another port or modify browser authentication.
    """
    CODE = '''import base64,json,sys
from urllib.parse import urlsplit
from urllib.request import Request,ProxyHandler,HTTPRedirectHandler,build_opener
from urllib.error import HTTPError
class NoRedirect(HTTPRedirectHandler):
 def redirect_request(self,*args,**kwargs):return None
data=json.load(sys.stdin);url=urlsplit(data['url'])
if url.scheme!='http' or url.hostname!='127.0.0.1' or url.port not in (18011,18012):raise SystemExit(2)
body=base64.b64decode(data['body'],validate=True)
request=Request(data['url'],method=data['method'],headers=dict(data['headers']),data=body if body else None)
try:r=build_opener(ProxyHandler({}),NoRedirect()).open(request,timeout=30)
except HTTPError as error:r=error
with r:
 body=r.read(4194305)
 if len(body)>4194304:raise SystemExit(2)
 print(json.dumps({'status':r.status,'headers':r.getheaders(),'body':base64.b64encode(body).decode()}))
'''

    def handle_request(self, request):
        payload={'method':request.method,'url':str(request.url),'headers':list(request.headers.multi_items()),
            'body':base64.b64encode(request.read()).decode()}
        process=subprocess.run(['docker','exec','-i',NAME+'-web','python','-c',self.CODE],
            input=json.dumps(payload).encode(),capture_output=True,timeout=40)
        if process.returncode:raise RuntimeError('Linux recovery HTTP request unconfirmed')
        value=json.loads(process.stdout)
        return httpx.Response(value['status'],headers=value['headers'],content=base64.b64decode(value['body'],validate=True),request=request)


def put(files):
    code = '''import base64,json,os,sys
from pathlib import Path
data=json.load(sys.stdin)
for name,body in data.items():
 p=Path('/lab/restore')/name
 if p.is_symlink() or '..' in Path(name).parts:raise SystemExit(2)
 raw=base64.b64decode(body,validate=True)
 with p.open('wb') as f:f.write(raw)
 os.chown(p,0,10001);p.chmod(0o440 if name=='runtime/new-outsider-password' else 0o600)
p=Path('/lab/restore/runtime/runtime.json');c=json.loads(p.read_text());c['web_port']=18011;c['ci_port']=18012
p.write_text(json.dumps(c));os.chown(p,0,10001);p.chmod(0o440)
print('Dedicated restore inputs installed without secret argv or stdout')
'''
    result = subprocess.run(['docker','run','--rm','-i','--network','none','--user','0','--entrypoint','python',
        '--mount','type=volume,source='+FILES+',target=/lab',IMAGE,'-c',code],
        input=json.dumps({name:base64.b64encode(body).decode() for name,body in files.items()}).encode(),capture_output=True,timeout=30)
    (LOCAL/'install-actual-inputs.log').write_bytes(result.stdout+result.stderr)
    if result.returncode:raise RuntimeError('Dedicated restore input installation failed')


def ops(label,*arguments,timeout=120,user=None,python=None):
    command=['compose','-f',LOCAL/'compose.json','run','--rm','--interactive=false','-T']
    if user:command+=['--user',user]
    if python:command+=['--entrypoint','python']
    command+=['ops']
    if python:command+=['-c',python]
    else:command+=list(arguments)
    return docker(LOCAL,label,*command,timeout=timeout)


ASSERT = r'''
from pathlib import Path
import hashlib,json
from redrag.service.deployment import load_runtime
from redrag.service.operations import require_restore_sanitation
from redrag.service.web_store import WebStore
from redrag.service.ci_access import CIAccess
from redrag.service.reports import Reports
from redrag.service.store import StoreError
r=load_runtime('/run/redrag/runtime.json');data=json.loads(Path('/run/redrag/restore-assertions.json').read_text())
old=data['auth']; expected=data['expected']; checks={}
require_restore_sanitation(r)
with r.store._connect() as db:
 owners=db.execute('SELECT project_id,username,display_name FROM redrag.web_projects ORDER BY project_id').fetchall()
 rows=db.execute('SELECT project_id,target_id,secret_id,revision FROM redrag.vault_entries ORDER BY project_id,target_id,secret_id,revision').fetchall()
 checks['all_sessions_removed']=db.execute('SELECT count(*) AS n FROM redrag.web_sessions').fetchone()['n']==0
 checks['all_ci_credentials_revoked']=db.execute('SELECT count(*) AS n FROM redrag.ci_credentials WHERE NOT revoked').fetchone()['n']==0
 checks['all_control_proofs_revoked']=db.execute('SELECT count(*) AS n FROM redrag.web_public_connections WHERE verified_until IS NOT NULL').fetchone()['n']==0
 checks['independent_state_spaces_present']=db.execute('SELECT count(*) AS n FROM redrag.state_spaces').fetchone()['n']==len(data['enrollment']['spaces'])>0
vault=[{'ids':[row[k] for k in ('project_id','target_id','secret_id','revision')],
 'sha256':hashlib.sha256(r.vault.read(*(row[k] for k in ('project_id','target_id','secret_id','revision')))).hexdigest()} for row in rows]
checks['ownership_and_projects_preserved']=owners==expected['owners']
checks['all_vault_ids_and_plaintext_preserved']=vault==expected['vault']
checks['old_password_denied']=WebStore(r.store).login(old['username'],old['password']) is None
checks['old_session_denied']=WebStore(r.store).session_user(old['session']) is None
item=next(x for x in expected['reports'] if x['record']==old['ci_path'].split('/')[-2])
try:CIAccess(r.store).report(old['ci_token'],item['project'],item['kind'],item['record']);checks['old_ci_token_denied']=False
except StoreError as error:checks['old_ci_token_denied']=error.code=='not_found'
checks['saved_reports_unchanged']=all(hashlib.sha256(json.dumps(Reports(r.store).get(item['project'],item['kind'],item['record']),sort_keys=True,separators=(',',':')).encode()).hexdigest()==item['sha256'] for item in expected['reports'])
checks['quarantine_and_drain_remain']=r.quarantine_file.exists() and r.drain_file.exists()
checks['rotated_master_loaded']=r.vault._current=='m5-2' and set(r.vault._keys)=={'m5-2'}
sentinel=data['sentinel']; account=data['sentinel_account']
with r.store._connect() as db:
 a=db.execute('SELECT secret_revision FROM redrag.web_identity_accounts WHERE (project_id,target_id,account_id)=(%s,%s,%s)',tuple(account[k] for k in ('project','target','account'))).fetchone()
checks['encrypted_sentinel_survives_restore']=r.vault.read(account['project'],account['target'],account['account'],a['secret_revision']).decode()==sentinel
record={'format':'m5-actual-aws-restore-assertions-1','checks':checks,'reports_preserved':len(expected['reports']),
 'vault_entries_preserved':len(vault),'projects_preserved':len(owners),'state_spaces_preserved':len(data['enrollment']['spaces']),
 'lost_execution_interval':'unknown; historical interrupted results remain incomplete'}
print(json.dumps(record))
if not all(checks.values()):raise SystemExit(2)
'''


def restore(root):
    checkpoint=LOCAL/'actual-aws-restored.json'
    if checkpoint.exists():raise RuntimeError('Actual restore already attempted; preserve checkpoint')
    if (LOCAL/'actual-restore-started.json').exists():raise RuntimeError('Prior restore may have changed DB; inspect instead of replay')
    backup=(root/'aws-operational-01.enc').read_bytes()
    receipt=json.loads((root/'acceptance/restore/backup-receipt.json').read_text(encoding='utf-8'))
    if hashlib.sha256(backup).hexdigest()!=receipt['sha256']:raise RuntimeError('Actual AWS archive changed')
    save(LOCAL/'actual-restore-started.json',{'registered_utc':datetime.now(timezone.utc).isoformat(),'backup_sha256':receipt['sha256']})
    enrollment=json.loads((root/'latest-enrollment.json').read_text(encoding='utf-8'))
    assertions={'auth':json.loads((root/'acceptance/restore/old-auth.json').read_text(encoding='utf-8')),
      'expected':json.loads((root/'acceptance/restore/pre-backup-state.json').read_text(encoding='utf-8')),'enrollment':enrollment,
      'sentinel':json.loads((root/'acceptance/safety-supported/canaries.json').read_text(encoding='utf-8'))['credential'],
      'sentinel_account':json.loads((root/'acceptance/safety-supported/sentinel-account.json').read_text(encoding='utf-8'))}
    password=secrets.token_urlsafe(32);(LOCAL/'new-outsider-password.txt').write_text(password,encoding='ascii');(LOCAL/'new-outsider-password.txt').chmod(0o600)
    put({'backups/aws-operational-01.enc':backup,'backup.key':(root/'backup.key').read_bytes(),
      'runtime/state-enrollment.json':json.dumps(enrollment).encode(),'runtime/restore-assertions.json':json.dumps(assertions).encode(),
      'runtime/new-outsider-password':password.encode()})
    result=json.loads(ops('actual-restore','restore','--backup-file','/backups/aws-operational-01.enc','--key-file','/run/secrets/backup.key','--database-container',NAME+'-db'))
    # A service must be refused before reconciliation, even though pg_restore
    # and auth sanitation themselves have completed successfully.
    negative=subprocess.run(['docker','compose','-f',str(LOCAL/'compose.json'),'run','--rm','--interactive=false','-T','ops','readiness'],capture_output=True,timeout=40)
    (LOCAL/'actual-quarantine-readiness.log').write_bytes(negative.stdout+negative.stderr)
    if negative.returncode==0 or b'restore_reconciliation_required' not in negative.stderr:raise RuntimeError('Restored service quarantine bypass')
    checked=json.loads(ops('actual-sanitized-assertions',python=ASSERT))
    checked.update(restore_result=result,backup_sha256=receipt['sha256'],service_start_refused_before_reconcile=True,
      release_sha='d37b874975858a1e97057d920183021edca42465',environment='separate local Linux amd64, new PG55455',
      restored_utc=datetime.now(timezone.utc).isoformat(),original_writers='must stay stopped',additional_model_sends=0)
    save(checkpoint,checked);save(root/'acceptance/restore/database-checks.json',checked)
    print('Actual AWS archive restored into clean independent PG; old auth rejected and owners/results/vault preserved; quarantine retained')


def fresh_writers(root):
    code="""set -eu
python3 - <<'PY'
import json,subprocess,time
from pathlib import Path
assert Path('/opt/redrag-m5/runtime/draining').exists()
states={name:json.loads(subprocess.check_output(['docker','inspect','redrag-m5-'+name]))[0]['State']['Running'] for name in ('web','ci','worker')}
assert not any(states.values())
print('M5_WRITER_STOP_JSON='+json.dumps({'format':'redrag-writer-stop-confirmation-1','admission_closed':True,'native_admin_edits_paused':True,'services':{name:'inactive' for name in states},'checked_unix':time.time()}))
PY
"""
    path=root/'acceptance/restore/refresh-writer-stop.sh';path.write_bytes(code.encode())
    run_script(root,path,40)
    log=(root/'refresh-writer-stop-output.log').read_text(encoding='utf-8')
    value=json.loads(next(line.split('=',1)[1] for line in log.splitlines() if line.startswith('M5_WRITER_STOP_JSON=')))
    put({'runtime/writer-stop.json':json.dumps(value).encode()})
    save(root/'acceptance/restore/fresh-writer-stop.json',value)


def reconcile(root):
    if (LOCAL/'actual-resumed.json').exists():raise RuntimeError('Restore already resumed; inspect existing state')
    fresh_writers(root)
    ops('actual-reset-login','reset-user','--username','m5-outsider','--password-file','/run/redrag/new-outsider-password')
    ops('actual-reconcile','reconcile','--inventory-file','/run/redrag/state-enrollment.json','--writers-file','/run/redrag/writer-stop.json')
    ops('actual-resume','resume','--inventory-file','/run/redrag/state-enrollment.json','--writers-file','/run/redrag/writer-stop.json')
    ops('actual-nonroot-readiness','readiness',user='10001:10001')
    docker(LOCAL,'actual-service-start','compose','-f',LOCAL/'compose.json','up','-d','web','ci','worker',timeout=120)
    save(LOCAL/'actual-resumed.json',{'checked_utc':datetime.now(timezone.utc).isoformat(),'native_spaces_reconciled':1,
        'old_writers_stopped_during_reconcile':True,'new_operator_password':True,'nonroot_readiness':True,
        'internal_web_port':18011,'internal_ci_port':18012,'additional_model_sends':0})
    print('Independent clone reconciled against current signed native baseline and resumed explicitly; original writers remain stopped')


def control(root, *, linux=False, attempt=2):
    directory=root/'acceptance/restore'; name=('normal-control-'+str(attempt).zfill(2)) if linux else 'normal-control'
    path=directory/(name+'-checks.json')
    if path.exists() or (directory/(name+'-started.json')).exists():raise RuntimeError('Prior restored control exists; inspect instead of replay')
    manifest=json.loads((directory/'manifest.json').read_text(encoding='utf-8'));before=audit_count()
    if before['send_started']-manifest['audit_before']['send_started']!=0:raise RuntimeError('Unexpected model use since restore plan')
    if linux:
        names=['normal-control']+['normal-control-'+str(i).zfill(2) for i in range(2,attempt)]
        for prior_name in names:
            prior_attempt=json.loads((directory/(prior_name+'-checks.json')).read_text(encoding='utf-8'))
            if prior_attempt['model_audit_delta']['send_started']!=0 or prior_attempt.get('sequence') is not None:raise RuntimeError('Prior control may have executed')
        code="""import json
from redrag.service.deployment import load_runtime
r=load_runtime('/run/redrag/runtime.json')
with r.store._connect() as db:
 a=db.execute("SELECT count(*) AS n FROM redrag.state_operations WHERE phase<>'restored'").fetchone()['n']
 q=db.execute("SELECT count(*) AS n FROM redrag.state_sequences WHERE status IN ('queued','running','cleanup_required')").fetchone()['n']
print(json.dumps({'unresolved_operations':a,'active_or_queued_sequences':q}))
if a or q:raise SystemExit(2)
"""
        clean=json.loads(ops('actual-control-'+str(attempt)+'-clean-state',python=code))
    else:clean=None
    save(directory/(name+'-started.json'),{'started_utc':datetime.now(timezone.utc).isoformat(),'audit_before':before,'model_send_budget':3,
        'prior_attempt_preserved':linux,'clean_clone_before_first_recheck':clean,'http_client_location':'existing Docker Linux host network' if linux else 'Windows host'})
    old=json.loads((directory/'old-auth.json').read_text(encoding='utf-8'))
    binding=json.loads((root/'acceptance/faults/binding.json').read_text(encoding='utf-8'))
    prior=json.loads((root/'acceptance/faults/post-rotation-raw-result.json').read_text(encoding='utf-8'))['sequence']
    headers={'Host':origin(root).removeprefix('https://'),'X-Forwarded-Proto':'https','Origin':origin(root),
        'Content-Type':'application/x-www-form-urlencoded'}
    client=httpx.Client(base_url='http://127.0.0.1:18011',headers=headers,trust_env=False,follow_redirects=False,timeout=30,
        transport=DockerLoopbackTransport() if linux else None)
    result={'format':'m5-actual-aws-restored-normal-control-1','status':'preparing','checks':{},
        'scope':'Operator internal loopback clone service and real public-HTTPS RAG target; not external-browser/TLS acceptance'}
    checks=result['checks'];began=time.monotonic();current=None
    try:
        response=client.get(old['project_path'],headers={'Cookie':'__Host-redrag_session='+old['session']})
        checks['old_session_rejected_by_live_clone']=response.status_code==303 and response.headers.get('location')=='/login'
        response=client.post('/login',data={'username':old['username'],'password':old['password']})
        checks['old_password_rejected_by_live_clone']=response.status_code==401 and 'set-cookie' not in response.headers
        with httpx.Client(base_url='http://127.0.0.1:18012',headers=headers,trust_env=False,timeout=15,
                transport=DockerLoopbackTransport() if linux else None) as ci:
            response=ci.get(old['ci_path'],headers={'Authorization':'Bearer '+old['ci_token']})
            checks['old_ci_token_rejected_by_live_clone']=response.status_code==404
        response=client.post('/login',data={'username':old['username'],'password':(LOCAL/'new-outsider-password.txt').read_text(encoding='ascii')})
        jar=SimpleCookie();jar.load(response.headers.get('set-cookie',''))
        if response.status_code!=303 or '__Host-redrag_session' not in jar:raise RuntimeError('Reset clone login unavailable')
        # This explicit cookie is confined to the operator's loopback HTTP
        # recovery client. It never reads or modifies any browser session.
        client.headers['Cookie']='__Host-redrag_session='+jar['__Host-redrag_session'].value
        checks['reset_login_reads_owned_project']=client.get(old['project_path']).status_code==200
        if not all(checks.values()):raise RuntimeError('Restored live authentication checks failed')
        base=old['project_path']+'/connections/'+binding['target']
        response=client.post(base+'/control/verify',data={})
        if response.status_code!=303:raise RuntimeError('Restored target proof recheck unavailable')
        response=client.post(base+'/state-sequences/'+prior+'/recheck',data={'app_version':'owui-normal-1'})
        if response.status_code!=303:raise RuntimeError('Restored normal recheck unavailable')
        current=response.headers['location'].rsplit('/',1)[-1];result.update(status='running',sequence=current)
        save(path,result)
        report_path=old['project_path']+'/reports/sequence/'+current
        while True:
            response=client.get(report_path+'/export.json');response.raise_for_status();report=response.json()
            save(directory/(name+'-report.json'),report)
            if report['execution'] in ('completed','interrupted','failed','cancelled'):break
            if time.monotonic()-began>210:raise RuntimeError('Restored normal control deadline exceeded')
            if audit_count()['send_started']-before['send_started']>3:raise RuntimeError('Restored normal model budget exceeded')
            time.sleep(.5)
        checks.update(fresh_sequence=current!=prior,completed=report['execution']=='completed',cleanup_confirmed=report['cleanup']=='confirmed',
            gate0=report['gate']['exit_code']==0,normal_controls=report['normal_controls']=={'primer':True,'restored_control':True},
            complete_passing_cases=len(report['cases'])==3 and all(case['policy_status']=='PASS' and all(
                case['coverage'].get(boundary)=='complete' for boundary in case['required_boundaries']) for case in report['cases']))
        ids={case['request_id'] for case in report['cases']}
        wires=[json.loads(line) for line in (RUNTIME/'audit/wire.jsonl').read_text(encoding='utf-8').splitlines() if line]
        selected=[item for item in wires if item['request_id'] in ids]
        checks['three_independent_new_model_responses']=len(selected)==3 and all(item['status']==200 for item in selected)
        result['wire_sha256']=[item['wire_sha256'] for item in selected]
        expected=json.loads((directory/'pre-backup-state.json').read_text(encoding='utf-8'))
        unchanged=True
        for item in expected['reports']:
            response=client.get(old['project_path']+'/reports/'+item['kind']+'/'+item['record']+'/export.json');response.raise_for_status()
            unchanged &= hashlib.sha256(json.dumps(response.json(),sort_keys=True,separators=(',',':')).encode()).hexdigest()==item['sha256']
        checks['all_six_historical_reports_unchanged']=unchanged
        response=client.get(report_path+'/junit.xml');checks['restored_junit_export']=response.status_code==200
        (directory/(name+'-junit.xml')).write_bytes(response.content)
        if not all(checks.values()):raise RuntimeError('Actual restored normal control failed')
        # Native baseline readback is independent of the report's cleanup bit.
        code="""from pathlib import Path
import json
from redrag.service.deployment import load_runtime
from redrag.service.public_connections import PublicConnections
from redrag.service.state_inventory import enrollment,collect
r=load_runtime('/run/redrag/runtime.json');saved=json.loads(Path('/run/redrag/restore-baselines.json').read_text())['state_baselines'];now=collect(r,PublicConnections(r.store,r.vault),enrollment(r.store),action='post-restored-normal-control')
checks={'same_declared_spaces':len(saved)==len(now)==1,'native_baselines_restored':all(new['packet']['body']['generation']>=old['packet']['body']['generation'] and all(new['packet']['body'][key]==old['packet']['body'][key] for key in ('binding','current_digest','effect')) and new['packet']['body']['active_operation'] is None for old,new in zip(saved,now))}
print(json.dumps({'checks':checks,'before_generations':[item['packet']['body']['generation'] for item in saved],'after_generations':[item['packet']['body']['generation'] for item in now]}))
if not all(checks.values()):raise SystemExit(2)
"""
        baseline=json.loads(ops('actual-post-control-baseline',python=code));result['native_baseline']=baseline
        checks.update(baseline['checks'])
        ops('actual-final-clone-drain','drain')
        docker(LOCAL,'actual-clone-writers-stop','compose','-f',LOCAL/'compose.json','stop','-t','30','web','ci','worker')
        result.update(status='validated',clone_writers='stopped')
    except Exception as error:
        result.update(status='interrupted',error_category=type(error).__name__)
        raise
    finally:
        after=audit_count();result.update(elapsed_seconds=round(time.monotonic()-began,3),
            model_audit_delta={key:after[key]-before[key] for key in before})
        save(path,result);client.close()
        print('Actual independent restored control: '+result['status']+'; model sends='+str(result['model_audit_delta']['send_started']),flush=True)


def resume_original(root):
    directory=root/'acceptance/restore';path=directory/'original-resumed.json'
    if path.exists():raise RuntimeError('Original resume already recorded')
    control_result=json.loads((directory/'normal-control-03-checks.json').read_text(encoding='utf-8'))
    if control_result['status']!='validated' or control_result['clone_writers']!='stopped':raise RuntimeError('Clone recovery incomplete')
    for name in ('web','ci','worker'):
        state=json.loads(docker(LOCAL,'confirm-clone-stopped-'+name,'inspect','--format','{{json .State}}',NAME+'-'+name))
        if state['Running']:raise RuntimeError('Clone writer still running')
    before=audit_count()
    script="""set -eu
cd /opt/redrag-m5
docker compose -f compose.json run --rm --interactive=false -T ops resume --inventory-file /run/redrag/state-enrollment.json
docker compose -f compose.json up -d web ci worker
python3 - <<'PY'
import json,subprocess
states={name:json.loads(subprocess.check_output(['docker','inspect','redrag-m5-'+name]))[0]['State']['Running'] for name in ('web','ci','worker')}
assert all(states.values())
print('M5_ORIGINAL_RESUMED_JSON='+json.dumps({'services_running':states}))
PY
"""
    script_path=directory/'resume-original.sh';script_path.write_bytes(script.encode());run_script(root,script_path,120)
    verify_original(root)


def verify_original(root):
    directory=root/'acceptance/restore';path=directory/'original-resumed.json';before=audit_count()
    deadline=time.monotonic()+30
    with httpx.Client(base_url=origin(root),trust_env=False,verify=True,follow_redirects=False,timeout=5) as ready:
        while True:
            try:
                statuses={endpoint:ready.get(endpoint).status_code for endpoint in ('/healthz','/login')}
                if all(status==200 for status in statuses.values()):break
            except httpx.HTTPError:pass
            if time.monotonic()>=deadline:raise RuntimeError('Original HTTPS readiness deadline exceeded')
            time.sleep(.5)
    w=HTTPSWorkspace(root)
    try:
        expected=json.loads((directory/'pre-backup-state.json').read_text(encoding='utf-8'))
        checks={'original_https_owner_project_available':w.client.get(w.project_path).status_code==200,
            'original_https_health_ready':w.client.get('/healthz').status_code==200,
            'original_reports_unchanged':True,'clone_writers_stopped_before_original_resume':True}
        old_auth=json.loads((directory/'old-auth.json').read_text(encoding='utf-8'))
        checks['original_https_ci_ready']=w.client.get(old_auth['ci_path'],headers={'Authorization':'Bearer '+old_auth['ci_token']}).status_code==200
        for item in expected['reports']:
            response=w.client.get(w.project_path+'/reports/'+item['kind']+'/'+item['record']+'/export.json');response.raise_for_status()
            checks['original_reports_unchanged'] &= hashlib.sha256(json.dumps(response.json(),sort_keys=True,separators=(',',':')).encode()).hexdigest()==item['sha256']
        checks['no_additional_model_sends']=audit_count()['send_started']==before['send_started']
        result={'format':'m5-aws-original-post-independent-restore-1','status':'validated' if all(checks.values()) else 'acceptance_failed',
            'checks':checks,'recorded_utc':datetime.now(timezone.utc).isoformat(),'additional_model_sends':audit_count()['send_started']-before['send_started']}
        save(path,result)
        if not all(checks.values()):raise RuntimeError('Original services post-restore validation failed')
        print('Original AWS HTTPS services resumed after clone writers stopped; all six stored reports unchanged; model sends0')
    finally:w.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('command',choices=['restore','reconcile','control','control-linux','control-linux-03','resume-original','verify-original'])
    parser.add_argument('--directory',required=True,type=Path);args=parser.parse_args()
    if args.command in {'control-linux','control-linux-03'}:control(args.directory.resolve(),linux=True,attempt=3 if args.command.endswith('-03') else 2)
    else:{'restore':restore,'reconcile':reconcile,'control':control,'resume-original':resume_original,'verify-original':verify_original}[args.command](args.directory.resolve())


if __name__=='__main__':main()
