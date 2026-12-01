"""Provision initial observer/state verifiers after ordinary browser enrollment.

No UI registration is replaced with successful DB edits. SQL is used only to
corroborate the browser-created bindings; keys use the deployment CLI.
"""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from deploy.m5.remote import receive_enrollment, run_script
from experiments.m5_external.aws_acceptance import audit_count, save
from experiments.m5_external.bootstrap import QUESTION
from experiments.m5_external.install import RUNTIME
from redrag.core.provenance import ObservationProfile,digest
from redrag.core.cache_provenance import state_comparison_keys
from redrag.core.judge import fingerprint_question,fingerprint_conditions


def prepare(root):
    directory=root/'acceptance/browser';manifest=json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
    profile=ObservationProfile.from_dict(json.loads((directory/'profile.json').read_text(encoding='utf-8')))
    if profile.fingerprint!='67b4226b4df2d7fdd3340b87062b15ef9d3ba4d154b8eb3538398ba205a248e7':raise RuntimeError('Observed browser profile differs from frozen source')
    project=manifest['project'];before=audit_count()
    if before['send_started']!=manifest['audit_before']['send_started']:raise RuntimeError('Unexpected browser model use before setup')
    if (directory/'operator-provision-started.json').exists():raise RuntimeError('Keep prior operator attempt; inspect before resuming')
    save(directory/'operator-provision-started.json',{'started_utc':datetime.now(timezone.utc).isoformat(),'audit_before':before})
    old=root/'latest-enrollment-before-browser.json'
    with old.open('xb') as stream:stream.write((root/'latest-enrollment.json').read_bytes())
    policy=json.loads((directory/'policies.json').read_text(encoding='utf-8'))
    policy['versions']=json.loads((directory/'policy-versions-confirmed.json').read_text(encoding='utf-8'))
    expected={'project':project,'profile':profile.to_dict(),'policies':policy,
        'targets':{'private':'browser-private','versions':'browser-versions'}}
    shell="set -eu\ncd /opt/redrag-m5\ndocker compose -f compose.json run --rm --interactive=false -T ops drain\ndocker compose -f compose.json stop -t 30 worker\n"
    for name,target in expected['targets'].items():
        shell+='docker compose -f compose.json run --rm --interactive=false -T ops register-observer --project '+project+' --target '+target+' --profile '+profile.fingerprint+' --key-file /run/redrag/operator-inputs/observer.key\n'
        resource='private' if name=='private' else 'guide'
        check=digest({'installation':'m5-native','resource':resource,'matcher':'unique-casefold-substring-1'})
        shell+='docker compose -f compose.json run --rm --interactive=false -T ops register-answer --project '+project+' --target '+target+' --profile '+profile.fingerprint+' --document '+resource+' --version v1 --check '+check+' --key-file /run/redrag/operator-inputs/answer-public.bin\n'
    shell+='cp --no-clobber runtime/state-enrollment.json runtime/state-enrollment-before-browser.json\n'
    shell+='docker compose -f compose.json run --rm --interactive=false -T ops register-state --project '+project+' --target browser-private --space browser-private-acl --key-file /run/redrag/operator-inputs/state-credential.key --verifier-file /run/redrag/operator-inputs/state-verifier.key > runtime/state-enrollment.json\nchmod 600 runtime/state-enrollment.json\n'
    path=directory/'provision-observer-state.sh';path.write_bytes(shell.encode());run_script(root,path,180)
    receive_enrollment(root)
    ledger=json.loads((root/'latest-enrollment.json').read_text(encoding='utf-8'))
    entries=[item for item in ledger['spaces'] if (item['project_id'],item['target_id'],item['space_id'])==(project,'browser-private','browser-private-acl')]
    if len(ledger['spaces'])!=2 or len(entries)!=1:raise RuntimeError('Both old and new enrollment spaces required')
    config_path=RUNTIME/'config.json';config=json.loads(config_path.read_text(encoding='utf-8'))
    save(directory/'config-before-inventory-binding.json',config)
    config['browser-private']['inventory_endpoint']=entries[0]['endpoint_fingerprint']
    config['browser-private']['inventory_contract']=entries[0]['contract_fingerprint']
    config_path.write_bytes(json.dumps(config,indent=2).encode())
    code=r'''
from pathlib import Path
import json,hmac
from redrag.service.deployment import load_runtime
from redrag.service.public_connections import PublicConnections
from redrag.service.state_inventory import collect,enrollment
from redrag.core.provenance import ObservationProfile
from redrag.core.judge import fingerprint_policy
r=load_runtime('/run/redrag/runtime.json');expected=json.loads(Path('/run/redrag/operator-inputs/browser-expected.json').read_text())
project=expected['project'];checks={};accounts={}
with r.store._connect() as db:
 for name,target in expected['targets'].items():
  wanted=expected['policies'][name]
  policy=db.execute('SELECT snapshot,fingerprint FROM redrag.web_review_policies WHERE (project_id,target_id,policy_id,revision)=(%s,%s,%s,%s)',(project,target,wanted['policy_id'],wanted['revision'])).fetchone()
  p=ObservationProfile.from_dict(expected['profile'])
  actual=db.execute('SELECT profile FROM redrag.web_observation_profiles WHERE (project_id,target_id,fingerprint)=(%s,%s,%s)',(project,target,p.fingerprint)).fetchone()
  attached=db.execute('SELECT 1 FROM redrag.web_observation_policies WHERE (project_id,target_id,fingerprint,policy_id,policy_revision)=(%s,%s,%s,%s,%s)',(project,target,p.fingerprint,wanted['policy_id'],wanted['revision'])).fetchone()
  rows=db.execute('SELECT account_id,identity_id,check_status FROM redrag.web_identity_accounts WHERE (project_id,target_id,policy_id,policy_revision)=(%s,%s,%s,%s) ORDER BY identity_id',(project,target,wanted['policy_id'],wanted['revision'])).fetchall()
  checks[name+'_frozen_policy_matches']=policy is not None and policy['snapshot']==wanted and policy['fingerprint']==fingerprint_policy(wanted)
  checks[name+'_frozen_profile_matches']=actual is not None and actual['profile']==expected['profile'] and attached is not None
  checks[name+'_both_native_accounts_verified']=len(rows)==2 and all(row['check_status']=='verified' for row in rows)
  accounts[name]={row['identity_id']:row['account_id'] for row in rows}
 baselines=collect(r,PublicConnections(r.store,r.vault),enrollment(r.store),action='browser-initial-native-baselines')
checks['both_declared_native_spaces_restored']=len(baselines)==2 and all(item['packet']['body']['active_operation'] is None and item['packet']['body']['effect']['allowed'] is True for item in baselines)
out=Path('/run/redrag/browser-initial-baselines.json');out.write_text(json.dumps(baselines));out.chmod(0o600)
print('M5_BROWSER_OPERATOR_JSON='+json.dumps({'format':'m5-browser-operator-setup-1','checks':checks,'accounts':accounts,'native_baseline_generations':[item['packet']['body']['generation'] for item in baselines]}))
if not all(checks.values()):raise SystemExit(2)
'''
    shell="set -eu\ncd /opt/redrag-m5\npython3 - <<'PY'\nfrom pathlib import Path\nimport base64\n"
    for name,body in [('operator-inputs/browser-expected.json',json.dumps(expected).encode()),('browser-setup-check.py',code.encode())]:
        shell+="p=Path('/opt/redrag-m5/runtime/"+name+"')\nwith p.open('xb') as f:f.write(base64.b64decode("+repr(base64.b64encode(body).decode())+"))\np.chmod(0o600)\n"
    shell+="PY\ndocker compose -f compose.json run --rm --interactive=false -T --entrypoint python ops /run/redrag/browser-setup-check.py\ndocker compose -f compose.json run --rm --interactive=false -T ops resume --inventory-file /run/redrag/state-enrollment.json\ndocker compose -f compose.json up -d worker\n"
    path=directory/'check-and-resume-browser.sh';path.write_bytes(shell.encode());run_script(root,path,180)
    log=(root/'check-and-resume-browser-output.log').read_text(encoding='utf-8')
    result=json.loads(next(line.split('=',1)[1] for line in log.splitlines() if line.startswith('M5_BROWSER_OPERATOR_JSON=')))
    result.update(additional_model_sends=audit_count()['send_started']-before['send_started'])
    save(directory/'operator-checks.json',result)
    execution=json.loads((directory/'execution.json').read_text(encoding='utf-8'));key=(RUNTIME/'secrets/observer.key').read_bytes();fields={}
    for name,target in expected['targets'].items():
        qkey,ckey=state_comparison_keys(key,project,target,profile.fingerprint)
        fields[name]={'account':result['accounts'][name]['identity-allowed'],'app':'owui-normal-1','dataset':execution['index_revision'],
            'observer':execution['observer_config'],'question':fingerprint_question(QUESTION,qkey),'conditions':fingerprint_conditions(execution,ckey)}
        if name=='private':fields[name].update(restricted_account=result['accounts'][name]['identity-restricted'],resource='3')
        else:fields[name].update(resource='0',restricted_resource='1',additional_restricted_resource='')
    save(directory/'source-fields.json',fields)
    print('Browser-created policy/accounts/profile corroborated; initial CLI keys/two native baselines ready; model sends0')


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--directory',required=True,type=Path)
    prepare(parser.parse_args().directory.resolve())


if __name__=='__main__':main()
