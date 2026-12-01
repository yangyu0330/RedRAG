"""Zero-model final HTTPS exports/CI and isolated retention-clock fixture."""

import argparse
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path

import httpx

from deploy.m5.remote import receive_ci_token
from experiments.m5_external.aws_acceptance import REPO,audit_count,origin,save
from experiments.m5_external.aws_final_restore import remote
from experiments.m5_external import aws_restore_actual as preliminary
from redrag.service.ci import main as ci_main


def https(root):
    d=root/'acceptance/final-https';d.mkdir(exist_ok=False);before=audit_count()
    browser=json.loads((root/'acceptance/browser/manifest.json').read_text(encoding='utf-8'))
    runs=json.loads((root/'acceptance/browser/browser-runs.json').read_text(encoding='utf-8'))
    project=browser['project'];record=runs['fixed']['f6'];checks={}
    with httpx.Client(base_url=origin(root),trust_env=False,verify=True,follow_redirects=False,timeout=20) as client:
        response=client.post('/login',data={'username':'m5-owner','password':(root/'owner-password.txt').read_text(encoding='ascii')},headers={'Origin':origin(root)})
        if response.status_code!=303:raise RuntimeError('Final owner login unavailable')
        base='/projects/'+project+'/connections/browser-private'
        response=client.get(base+'/state-sequences')
        checks['deployed_public_180_range']=response.status_code==200 and 'min="10" max="180"' in response.text
        checks['deployed_fresh_f6_explanation']='답변 캐시가 없는 것으로 등록한 경로' in response.text
        response=client.get(base+'/injections');checks['deployed_f3_180_range']=response.status_code==200 and 'max="180"' in response.text
        for phase in ('normal','defect','fixed'):
            for family in ('f1','f2','f6'):
                kind='sequence' if family=='f6' else 'source';item=runs[phase][family]
                prefix='/projects/'+project+'/reports/'+kind+'/'+item
                response=client.get(prefix+'/export.json');response.raise_for_status()
                saved=json.loads((root/'acceptance/browser'/phase/(family+'-report.json')).read_text(encoding='utf-8'))
                checks[phase+'_'+family+'_report_unchanged']=response.json()==saved
                junit=client.get(prefix+'/junit.xml');checks[phase+'_'+family+'_junit_unchanged']=junit.status_code==200 and junit.content==(root/'acceptance/browser'/phase/(family+'-junit.xml')).read_bytes()
    code="""from pathlib import Path
import json
from redrag.service.deployment import load_runtime
from redrag.service.ci_access import CIAccess
r=load_runtime('/run/redrag/runtime.json');credential,token=CIAccess(r.store).issue(PROJECT,'sequence',RECORD,days=1,launch_limit=0)
p=Path('/run/redrag/browser-ci-readonly-token')
with p.open('x') as f:f.write(token)
p.chmod(0o600)
print('M5_FINAL_JSON='+json.dumps({'credential_id':credential,'days':1,'launch_limit':0}))
""".replace('PROJECT',repr(project)).replace('RECORD',repr(record))
    log=remote(root,'browser-ci-issue',code);issued=json.loads(next(line.split('=',1)[1] for line in log.splitlines() if line.startswith('M5_FINAL_JSON=')))
    save(d/'ci-issued.json',issued);receive_ci_token(root,'browser-ci-readonly-token')
    token=(root/'browser-ci-readonly-token.txt').read_text(encoding='ascii');prefix='/v1/ci/projects/'+project+'/sequence/'+record
    with httpx.Client(base_url=origin(root),headers={'Authorization':'Bearer '+token},trust_env=False,verify=True,follow_redirects=False,timeout=20) as client:
        response=client.get(prefix+'/report');response.raise_for_status();report=response.json();save(d/'ci-report.json',report)
        junit=client.get(prefix+'/junit');(d/'ci-junit.xml').write_bytes(junit.content)
        checks['scoped_ci_actual_json_and_junit']=report==json.loads((root/'acceptance/browser/fixed/f6-report.json').read_text(encoding='utf-8')) and junit.status_code==200 and junit.content==(root/'acceptance/browser/fixed/f6-junit.xml').read_bytes()
        checks['readonly_same_kind_cannot_launch']=client.post(prefix+'/launch',json={'app_version':'owui-fixed-1','operation_key':'readonly-must-not-start'}).status_code==404
        checks['ci_foreign_project_denied']=client.get('/v1/ci/projects/other-project/sequence/'+record+'/report').status_code==404
        checks['ci_wrong_record_denied']=client.get('/v1/ci/projects/'+project+'/sequence/'+runs['normal']['f6']+'/report').status_code==404
        env={'REDRAG_CI_BASE_URL':origin(root),'REDRAG_CI_PROJECT':project,'REDRAG_CI_KIND':'sequence','REDRAG_CI_RECORD':record,
            'REDRAG_CI_TOKEN_FILE':str(root/'browser-ci-readonly-token.txt')}
        old={k:os.environ.get(k) for k in env}
        try:
            os.environ.update(env);checks['actual_cli_fetch_gate0']=ci_main(['fetch','--json',str(d/'cli-report.json'),'--junit',str(d/'cli-junit.xml')])==0
        finally:
            for key,value in old.items():
                if value is None:os.environ.pop(key,None)
                else:os.environ[key]=value
        code="from redrag.service.deployment import load_runtime\nfrom redrag.service.ci_access import CIAccess\nr=load_runtime('/run/redrag/runtime.json');CIAccess(r.store).revoke("+repr(project)+","+repr(issued['credential_id'])+")\nprint('M5_FINAL_JSON={\"revoked\":true}')\n"
        remote(root,'browser-ci-revoke',code)
        checks['revoked_token_denied']=client.get(prefix+'/report').status_code==404
    checks['no_model_calls']=audit_count()==before
    release_log=(root/'redeploy-4ccc1cf-output.log').read_text(encoding='utf-8')
    release=json.loads(next(line.split('=',1)[1] for line in release_log.splitlines() if line.startswith('M5_UI_RELEASE_JSON=')))
    result={'format':'m5-final-https-export-ci-1','status':'validated' if all(checks.values()) else 'acceptance_failed','checks':checks,
        'release':release,'checked_utc':datetime.now(timezone.utc).isoformat(),'model_audit_delta':{k:audit_count()[k]-before[k] for k in before},
        'scope':'Actual trusted HTTPS and CLI fetch. Browser views/tests were actual; browser file download completion was not confirmed.'}
    save(d/'checks.json',result);save(REPO/'experiments/m5_external/results/aws-final-https-ci.json',result)
    if result['status']!='validated':raise RuntimeError('Final HTTPS/CI acceptance failed')
    print('Final actual HTTPS report/JSON/JUnit/readonly-CI/revocation checks validated; models0')


def retention(root):
    d=root/'acceptance/retention';d.mkdir(exist_ok=False);before=audit_count()
    archive=root/'aws-operational-01.enc';digest=hashlib.sha256(archive.read_bytes()).hexdigest()
    save(d/'manifest.json',{'format':'m5-retention-clock-fixture-plan-1','registered_utc':datetime.now(timezone.utc).isoformat(),
        'scope':'Only the stopped preliminary independent local clone, never the AWS source or final clone.',
        'clock_fixture':'Backdate one restored synthetic source record by31days; not 30days real elapsed time.',
        'backup_before_sha256':digest,'new_model_send_budget':0})
    code="""from pathlib import Path
import json
from redrag.service.deployment import load_runtime
from redrag.service.web_source_reviews import WebSourceReviews
from redrag.service.reports import Reports
r=load_runtime('/run/redrag/runtime.json');data=json.loads(Path('/run/redrag/restore-assertions.json').read_text(encoding='utf-8'))
item=next(v for v in data['expected']['reports'] if v['kind']=='source')
with r.store._connect() as db:
 before=db.execute('SELECT * FROM redrag.web_source_reviews WHERE (project_id,review_id)=(%s,%s)',(item['project'],item['record'])).fetchone()
 if before is None or before['status']!='reviewed' or before['result'] is None:raise RuntimeError('Restored retention fixture absent')
 db.execute("UPDATE redrag.web_source_reviews SET created_at=clock_timestamp()-interval '31 days' WHERE (project_id,review_id)=(%s,%s)",(item['project'],item['record']))
WebSourceReviews(r.store).purge_expired()
with r.store._connect() as db:
 after=db.execute('SELECT * FROM redrag.web_source_reviews WHERE (project_id,review_id)=(%s,%s)',(item['project'],item['record'])).fetchone()
checks={'actual_purge_removed_payloads':after['status']=='purged' and all(after[k] is None for k in ('result','evidence','answer_proof')),
 'nonpayload_metadata_preserved':all(before[k]==after[k] for k in ('project_id','target_id','review_id','account_id','plan','scope','trusted_identity'))}
report=Reports(r.store).get(item['project'],'source',item['record']);checks['expired_report_is_not_false_pass']=report['gate']['exit_code']==2
print(json.dumps({'format':'m5-retention-clock-fixture-1','checks':checks,'scope':'Stopped preliminary independent clone only; actual purge with31day timestamp fixture, not30days elapsed.'}))
if not all(checks.values()):raise SystemExit(2)
"""
    record=json.loads(preliminary.ops('retention-clock-fixture',python=code))
    record['checks']['retained_encrypted_backup_unchanged']=hashlib.sha256(archive.read_bytes()).hexdigest()==digest
    record['checks']['no_model_calls']=audit_count()==before
    record.update(evidence_lifecycle='Normalized result was present before purge and removed. Evidence/answer_proof were already NULL after normal processing.',backup_sha256=digest,backup_deletion_lag='The prior encrypted backup still retains its pre-purge snapshot until separate operator deletion.',
        vault_limit='This payload purge does not remove vault entries or state-sequence metadata; the trial VM/EBS deletion removes the live database.',
        off_host_backup_retention='Operator expiry2026-12-31T13:38:24Z; no automatic local-backup deletion was configured.',
        checked_utc=datetime.now(timezone.utc).isoformat())
    record['status']='validated' if all(record['checks'].values()) else 'acceptance_failed'
    save(d/'checks.json',record);save(REPO/'experiments/m5_external/results/aws-retention-clock-checks.json',record)
    if record['status']!='validated':raise RuntimeError('Retention boundary fixture failed')
    print('Isolated restored-source payload purge and backup deletion lag verified; models0')


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('command',choices=['https','retention'])
    parser.add_argument('--directory',required=True,type=Path);args=parser.parse_args()
    {'https':https,'retention':retention}[args.command](args.directory.resolve())


if __name__=='__main__':main()
