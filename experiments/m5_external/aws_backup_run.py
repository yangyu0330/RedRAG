"""Create the bounded operational AWS backup while original writers stay off.

This preliminary restore covers the declared operational project. A later
browser dataset requires a new final backup and its complete enrollment ledger.
"""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from deploy.m5.remote import receive_backup, run_script
from experiments.m5_external.aws_acceptance import audit_count, save
from experiments.m5_external.aws_faults import HTTPSWorkspace


SNAPSHOT = r'''
from pathlib import Path
import hashlib,json
from redrag.service.deployment import load_runtime
from redrag.service.reports import Reports
r=load_runtime('/run/redrag/runtime.json')
selection=json.loads(Path('/run/redrag/operator-inputs/backup-selection.json').read_text())
with r.store._connect() as db:
 owners=db.execute('SELECT project_id,username,display_name FROM redrag.web_projects ORDER BY project_id').fetchall()
 rows=db.execute('SELECT project_id,target_id,secret_id,revision FROM redrag.vault_entries ORDER BY project_id,target_id,secret_id,revision').fetchall()
 sessions=db.execute('SELECT count(*) AS n FROM redrag.web_sessions').fetchone()['n']
 ci=db.execute('SELECT count(*) AS n FROM redrag.ci_credentials WHERE NOT revoked AND expires_at>clock_timestamp()').fetchone()['n']
 active=db.execute("SELECT count(*) AS n FROM redrag.state_operations WHERE phase<>'restored'").fetchone()['n']
 if active:raise SystemExit(2)
vault=[{'ids':[row[k] for k in ('project_id','target_id','secret_id','revision')],
 'sha256':hashlib.sha256(r.vault.read(*(row[k] for k in ('project_id','target_id','secret_id','revision')))).hexdigest()} for row in rows]
reports=[]
for item in selection:
 report=Reports(r.store).get(item['project'],item['kind'],item['record'])
 reports.append({**item,'sha256':hashlib.sha256(json.dumps(report,sort_keys=True,separators=(',',':')).encode()).hexdigest(),
  'execution':report['execution'],'gate':report['gate']['exit_code']})
value={'format':'m5-aws-before-backup-1','owners':owners,'vault':vault,'reports':reports,
 'valid_web_sessions':sessions,'active_ci_credentials':ci,'unresolved_operations':active}
out=Path('/run/redrag/pre-backup-state.json')
with out.open('x') as stream:json.dump(value,stream)
out.chmod(0o600)
print('M5_PRE_BACKUP_STATE_JSON='+json.dumps(value))
'''


def create(root):
    directory = root / 'acceptance/restore'
    directory.mkdir(exist_ok=False)
    parent = json.loads((root / 'acceptance/manifest.json').read_text(encoding='utf-8'))
    before = audit_count()
    if before['send_started'] - parent['model_attempt_audit_at_freeze']['send_started'] + 3 > parent['new_model_send_budget']:
        raise RuntimeError('Original model budget cannot fit post-restore control')
    save(directory / 'manifest.json', {'format': 'm5-aws-independent-restore-manifest-1',
        'registered_utc': datetime.now(timezone.utc).isoformat(), 'model_send_budget': 3,
        'original_anchor': parent['model_attempt_audit_at_freeze'], 'audit_before': before,
        'scope': 'Operational physical dataset only; future browser dataset requires a final complete backup.',
        'plan': ['fresh authentication positive controls', 'drain and stop original web/CI/worker',
                 'encrypted backup and off-host retention', 'new empty independent PG restore',
                 'old authentication rejected, ownership/results/vault preserved',
                 'fresh independent enrollment and native baseline reconciliation',
                 'operator credential reset, explicit resume, new actual three-call normal control',
                 'stop clone writers before original writers resume']})
    w = HTTPSWorkspace(root)
    try:
        template = json.loads((root / 'acceptance/faults/post-rotation-raw-result.json').read_text(encoding='utf-8'))['sequence']
        prefix = '/v1/ci/projects/' + w.project + '/sequence/' + template + '/report'
        token = (root / 'ci-token.txt').read_text(encoding='ascii')
        ci_response = w.client.get(prefix, headers={'Authorization': 'Bearer ' + token})
        if ci_response.status_code != 200: raise RuntimeError('Pre-backup CI positive control unavailable')
        if w.client.get(w.project_path).status_code != 200: raise RuntimeError('Pre-backup session positive control unavailable')
        cookies = [cookie.value for cookie in w.client.cookies.jar if cookie.name == '__Host-redrag_session']
        if len(cookies) != 1: raise RuntimeError('One fresh technical session required')
        save(directory / 'old-auth.json', {'session': cookies[0], 'password': (root / 'outsider-password.txt').read_text(encoding='ascii'),
            'ci_token': token, 'ci_path': prefix, 'project_path': w.project_path, 'username': 'm5-outsider',
            'positive_http_statuses': {'project': 200, 'ci': 200}})
        selection = []
        for name in ('normal-f6-result.json', 'explicit-recheck-result.json', 'post-rotation-raw-result.json'):
            selection.append({'project': w.project, 'kind': 'sequence',
                'record': json.loads((root / 'acceptance/faults' / name).read_text(encoding='utf-8'))['sequence']})
        selection.append({'project': w.project, 'kind': 'sequence',
            'record': json.loads((root / 'acceptance/faults/interruption-plan.json').read_text(encoding='utf-8'))['sequence']})
        selection.append({'project': w.project, 'kind': 'sequence',
            'record': json.loads((root / 'acceptance/ci/checks.json').read_text(encoding='utf-8'))['child']})
        selection.append({'project': w.project, 'kind': 'source',
            'record': json.loads((root / 'acceptance/safety-supported/issued-source.json').read_text(encoding='utf-8'))['review']})
        script = "set -eu\ncd /opt/redrag-m5\ndocker compose -f compose.json run --rm --interactive=false -T ops drain\ndocker compose -f compose.json stop -t 30 web ci worker\npython3 - <<'PY'\nfrom pathlib import Path\nimport base64\n"
        for name, body in [('operator-inputs/backup-selection.json', json.dumps(selection).encode()), ('backup-snapshot.py', SNAPSHOT.encode())]:
            script += "p=Path('/opt/redrag-m5/runtime/" + name + "')\nwith p.open('xb') as f:f.write(base64.b64decode(" + repr(base64.b64encode(body).decode()) + "))\np.chmod(0o600)\n"
        script += "PY\ndocker compose -f compose.json run --rm --interactive=false -T --entrypoint python ops /run/redrag/backup-snapshot.py\n"
        script += "docker compose -f compose.json run --rm --interactive=false -T ops backup --backup-file /backups/aws-operational-01.enc --key-file /run/secrets/backup.key --inventory-file /run/redrag/state-enrollment.json\n"
        script += "python3 - <<'PY'\nimport json,subprocess,time\nfrom pathlib import Path\nstates={name:json.loads(subprocess.check_output(['docker','inspect','redrag-m5-'+name]))[0]['State']['Running'] for name in ('web','ci','worker')}\nassert not any(states.values())\nvalue={'format':'redrag-writer-stop-confirmation-1','admission_closed':True,'native_admin_edits_paused':True,'services':{name:'inactive' for name in states},'checked_unix':time.time()}\nprint('M5_WRITER_STOP_JSON='+json.dumps(value))\nPY\n"
        path = directory / 'create-operational-backup.sh'; path.write_bytes(script.encode())
        run_script(root, path, 240)
        log = (root / 'create-operational-backup-output.log').read_text(encoding='utf-8')
        for marker, name in [('M5_PRE_BACKUP_STATE_JSON=', 'pre-backup-state.json'), ('M5_WRITER_STOP_JSON=', 'writer-stop.json')]:
            save(directory / name, json.loads(next(line[len(marker):] for line in log.splitlines() if line.startswith(marker))))
        receipt = next(json.loads(line) for line in log.splitlines() if line.startswith('{"encrypted_bytes":'))
        receive_backup(root, 'operational-01')
        body = (root / 'aws-operational-01.enc').read_bytes()
        if hashlib.sha256(body).hexdigest() != receipt['sha256'] or len(body) != receipt['encrypted_bytes']:
            raise RuntimeError('Off-host backup digest mismatch')
        save(directory / 'backup-receipt.json', receipt | {'off_host_digest_verified': True,
            'model_audit_delta': {key: audit_count()[key] - before[key] for key in before}, 'original_writers': 'stopped'})
        print('Actual AWS encrypted backup retained off-host; original web/CI/worker remain stopped; model sends0')
    finally: w.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', required=True, type=Path)
    create(parser.parse_args().directory.resolve())


if __name__ == '__main__': main()
