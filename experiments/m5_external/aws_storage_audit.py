"""Inspect actual AWS storage/logs without printing raw bodies or credentials.

Current container logs are covered; removed containers and an absent APM are
explicitly outside this measurement. Raw audit snapshots are AES-GCM encrypted
before being written, under the independently retained backup key.
"""

import argparse
import base64
from datetime import datetime, timezone
import json
import hashlib
from pathlib import Path
import re

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from deploy.m5.remote import receive_storage_audit, run_script
from experiments.m5_external.aws_acceptance import REPO, audit_count, save


REMOTE = r'''
from pathlib import Path
import base64, hashlib, json, os, re, subprocess
from urllib.parse import urlsplit
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from redrag.service.deployment import load_runtime
from redrag.service.operations import bounded_dump, database_target

inputs=json.loads(Path('/run/redrag/operator-inputs/storage-audit-input.json').read_text())
r=load_runtime('/run/redrag/runtime.json')
database,user,port=database_target(r,'redrag-m5-db')
with r.store._connect() as db:
 rows=db.execute('SELECT project_id,target_id,secret_id,revision FROM redrag.vault_entries').fetchall()
 account=db.execute('SELECT * FROM redrag.web_identity_accounts WHERE (project_id,target_id,account_id)=(%s,%s,%s)',
   tuple(inputs['account'][k] for k in ('project','target','account'))).fetchone()
 review=db.execute('SELECT status,evidence,result,launch_started_at FROM redrag.web_source_reviews WHERE review_id=%s',
   (inputs['review'],)).fetchone()
values=[r.vault.read(*(row[k] for k in ('project_id','target_id','secret_id','revision'))) for row in rows]
minimum=inputs.get('scan_minimum',12)
if minimum not in (1,12):raise RuntimeError('Unknown audit minimum')
canary=inputs['canaries']['credential'].encode()
actual=r.vault.read(account['project_id'],account['target_id'],account['account_id'],account['secret_revision'])
checks={'sentinel_vault_roundtrip':actual==canary,'sentinel_authentication_failed':account['check_status']=='authentication_failed',
 'nonce_rejection_left_database_awaiting':review is not None and review['status']=='awaiting' and all(review[k] is None for k in ('evidence','result','launch_started_at')),
 'all_vault_values_decrypt':len(values)==len(rows)>0}
checks['all_vault_values_meet_scan_minimum']=all(len(value)>=minimum for value in values)
checks['two_valid_measured_session_hashes']=len(inputs['session_hashes'])==2 and all(item.get('length')==43 and
 isinstance(item.get('sha256'),str) and re.fullmatch('[0-9a-f]{64}',item['sha256']) for item in inputs['session_hashes'])
needles={'opaque_canary':canary,'raw_body_canary':inputs['canaries']['raw_body'].encode(),
 'private_source_marker':inputs['canaries']['source_marker'].encode()}
for i,value in enumerate(inputs.get('additional_source_markers',[])):needles['additional-source-'+str(i)]=value.encode()
for i,value in enumerate(values):
 if len(value)>=minimum:needles['vault-'+str(i)]=value
for name in ('owner-password','outsider-password','ci-token','ci-readonly-token'):
 needles[name]=Path('/run/redrag',name).read_bytes()
extra=Path('/run/redrag/browser-ci-readonly-token')
if extra.exists():needles['browser-ci-readonly-token']=extra.read_bytes()
for revision,value in r.vault._keys.items():needles['master-'+revision]=value
needles['backup-key']=Path('/run/secrets/backup.key').read_bytes()
needles['database-password']=urlsplit(Path('/run/redrag/database-url').read_text()).password.encode()
expanded={}
for name,value in needles.items():
 expanded[name]=value
 expanded[name+'-hex']=value.hex().encode()
 expanded[name+'-base64']=base64.b64encode(value)
 expanded[name+'-base64url']=base64.urlsafe_b64encode(value).rstrip(b'=')
dump=bounded_dump(['docker','exec','--user','postgres','redrag-m5-db','pg_dump','-U',user,'-p',port,
 '--no-owner','--no-privileges','--format=plain',database])
snapshots={'database-plain-dump':dump}; services=('db','web','ci','worker','proxy')
for service in services:
 result=subprocess.run(['docker','logs','redrag-m5-'+service],capture_output=True,timeout=20)
 if result.returncode:raise RuntimeError('Current container logs unavailable')
 body=result.stdout+result.stderr
 if len(body)>2*1024*1024:raise RuntimeError('Current log audit size exceeded')
 snapshots[service+'-current-log']=body
matches={name:[label for label,value in expanded.items() if value in body] for name,body in snapshots.items()}
cookie_hits={}
for name,body in snapshots.items():
 hits=[]
 for index,item in enumerate(inputs['session_hashes']):
  label='measured-http-session-'+str(index)
  length=item['length']; wanted=item['sha256']
  candidates=re.finditer(rb'(?=([A-Za-z0-9_-]{'+str(length).encode()+rb'}))',body)
  if any(hashlib.sha256(match[1]).hexdigest()==wanted for match in candidates):hits.append(label)
 cookie_hits[name]=hits
checks['no_plain_credentials_source_or_body_in_database']=not matches['database-plain-dump']
checks['no_plain_credentials_source_or_body_in_current_logs']=not any(v for k,v in matches.items() if k!='database-plain-dump')
checks['no_measured_sessions_in_storage_or_logs']=not any(cookie_hits.values())
record={'format':'m5-aws-storage-audit-1','checks':checks,'vault_entries':len(rows),
 'vault_values_excluded_below_12_bytes':sum(len(value)<minimum for value in values),'scan_minimum_bytes':minimum,
 'vault_values_shorter_than_12_bytes':sum(len(value)<12 for value in values),'session_hashes_measured':len(inputs['session_hashes']),
 'bytes_scanned':{name:len(body) for name,body in snapshots.items()},'matches':matches,'session_hash_matches':cookie_hits,
 'scope':'Known exact/raw, hex, base64 and base64url needles in retained current-five-container logs and a logical plain pg_dump. Removed historical containers, physical DB/WAL, other encodings and absent APM excluded.'}
plain=json.dumps({name:base64.b64encode(body).decode() for name,body in snapshots.items()}).encode()
nonce=os.urandom(12); sealed=b'M5-AUDIT-1\0'+nonce+AESGCM(Path('/run/secrets/backup.key').read_bytes()).encrypt(nonce,plain,b'm5-aws-storage-audit-1')
out=Path('/backups/storage-audit-01.enc')
with out.open('xb') as stream:stream.write(sealed)
out.chmod(0o600)
record['encrypted_snapshot_sha256']=hashlib.sha256(sealed).hexdigest()
print('M5_STORAGE_AUDIT_JSON='+json.dumps(record))
if not all(checks.values()):raise SystemExit(2)
'''


def inputs_for(root):
    safety = root / 'acceptance/safety-supported'
    return {'canaries': json.loads((safety / 'canaries.json').read_text(encoding='utf-8')),
              'account': json.loads((safety / 'sentinel-account.json').read_text(encoding='utf-8')),
              'review': json.loads((safety / 'scope-rejection-review.json').read_text(encoding='utf-8'))['review'],
              'session_hashes': json.loads((root / 'acceptance/ci/session-needle-hashes.json').read_text(encoding='utf-8'))}


def retained_checks(root, record, inputs, *, label='01'):
    sealed = (root / ('storage-audit-'+label+'.enc')).read_bytes()
    magic = b'M5-AUDIT-1\0'
    if hashlib.sha256(sealed).hexdigest() != record['encrypted_snapshot_sha256']:
        raise RuntimeError('Off-host storage snapshot digest mismatch')
    snapshots = json.loads(AESGCM((root / 'backup.key').read_bytes()).decrypt(
        sealed[len(magic):len(magic)+12], sealed[len(magic)+12:], b'm5-aws-storage-audit-1'))
    bodies = {name: base64.b64decode(body, validate=True) for name, body in snapshots.items()}
    record['checks']['off_host_encrypted_snapshot_decrypts_with_matching_sizes'] = {name:len(body) for name,body in bodies.items()} == record['bytes_scanned']
    hashes=inputs['session_hashes']
    record['checks']['two_valid_measured_session_hashes']=len(hashes)==2 and all(
        item.get('length')==43 and isinstance(item.get('sha256'),str) and re.fullmatch('[0-9a-f]{64}',item['sha256']) for item in hashes)
    # Reuse the SAME retained logical dump to establish that the >=12-byte
    # scan cutoff excluded no current vault entry; no new DB/model request.
    lines=bodies['database-plain-dump'].splitlines(); lengths=None
    for index,line in enumerate(lines):
        if line.startswith(b'COPY redrag.vault_entries ('):
            columns=line.split(b'(',1)[1].split(b')',1)[0].split(b', '); position=columns.index(b'ciphertext')
            lengths=[]
            for row in lines[index+1:]:
                if row==b'\\.':break
                cell=row.split(b'\t')[position]
                encoded=cell.split(b'x',1)[-1]
                if re.fullmatch(rb'[0-9a-f]+',encoded) is None:raise RuntimeError('Retained vault ciphertext encoding unconfirmed')
                lengths.append(len(bytes.fromhex(encoded.decode()))-16)
            break
    if lengths is None or len(lengths)!=record['vault_entries']:raise RuntimeError('Retained vault scan coverage unconfirmed')
    minimum=inputs.get('scan_minimum',12)
    record['vault_values_excluded_below_12_bytes']=sum(length<minimum for length in lengths)
    record['scan_minimum_bytes']=minimum
    record['vault_values_shorter_than_12_bytes']=sum(length<12 for length in lengths)
    record['session_hashes_measured']=len(hashes)
    record['checks']['all_vault_values_meet_scan_minimum']=bool(lengths) and min(lengths)>=minimum
    record['checks']['additional_model_sends_zero']=record['additional_model_sends']==0
    record['scope']='Known exact/raw, hex, base64 and base64url needles in retained current-five-container logs and a logical plain pg_dump. Removed historical containers, physical DB/WAL, other encodings and absent APM excluded.'
    export_paths=[path for path in (root/'acceptance').rglob('*') if path.name.endswith(('-report.json','-junit.xml'))]
    canaries=[value.encode() for value in inputs['canaries'].values()]+[value.encode() for value in inputs.get('additional_source_markers',[])]
    credentials=[(root/name).read_bytes() for name in ('owner-password.txt','outsider-password.txt','ci-token.txt','ci-readonly-token.txt')]
    extra=root/'browser-ci-readonly-token.txt'
    if extra.exists():credentials.append(extra.read_bytes())
    record['export_files_scanned']=len(export_paths)
    record['checks']['report_json_and_junit_known_needles_absent']=len(export_paths)>=10 and not any(
        needle in path.read_bytes() for path in export_paths for needle in canaries+credentials)
    record['status']='validated' if all(record['checks'].values()) else 'acceptance_failed'
    folder='storage-audit' if label=='01' else 'storage-audit-final'
    output='aws-storage-audit.json' if label=='01' else 'aws-storage-audit-final.json'
    save(root/'acceptance'/folder/'checks.json',record)
    save(REPO/'experiments/m5_external/results'/output,record)
    if record['status']!='validated':raise RuntimeError('Actual AWS storage/log/nonce audit failed; encrypted evidence preserved')
    print('Actual AWS storage/log/nonce audit validated; encrypted snapshot verified off-host; model sends='+str(record['additional_model_sends']))


def run(root, *, label='01'):
    if label not in {'01','final-01'}:raise ValueError('Unknown audit label')
    folder='storage-audit' if label=='01' else 'storage-audit-final'
    directory = root / 'acceptance'/folder
    directory.mkdir(exist_ok=False)
    inputs=inputs_for(root)
    if label!='01':inputs.update(scan_minimum=1,additional_source_markers=['VIOLET-COMET'])
    before = audit_count()
    payload = base64.b64encode(json.dumps(inputs).encode()).decode()
    remote_code=REMOTE if label=='01' else REMOTE.replace('storage-audit-input.json','storage-audit-final-input.json').replace('storage-audit-01.enc','storage-audit-final-01.enc')
    code = base64.b64encode(remote_code.encode()).decode()
    input_name='storage-audit-input.json' if label=='01' else 'storage-audit-final-input.json'
    script_name='storage-audit.py' if label=='01' else 'storage-audit-final.py'
    shell = "set -eu\ncd /opt/redrag-m5\npython3 - <<'PY'\nfrom pathlib import Path\nimport base64\n"
    for name, body in [('operator-inputs/'+input_name, payload), (script_name, code)]:
        shell += "p=Path('/opt/redrag-m5/runtime/" + name + "')\nwith p.open('xb') as f:f.write(base64.b64decode(" + repr(body) + "))\np.chmod(0o600)\n"
    shell += "PY\ndocker compose -f compose.json run --rm --interactive=false -T --entrypoint python ops /run/redrag/"+script_name+"\n"
    stem='audit-storage' if label=='01' else 'audit-storage-final'
    script = directory / (stem+'.sh')
    script.write_bytes(shell.encode())
    failed = False
    try:
        run_script(root, script, 180)
    except SystemExit:
        failed = True
    log = (root / (stem+'-output.log')).read_text(encoding='utf-8')
    record = json.loads(next(line.split('=', 1)[1] for line in log.splitlines() if line.startswith('M5_STORAGE_AUDIT_JSON=')))
    record.update(recorded_utc=datetime.now(timezone.utc).isoformat(),
                  additional_model_sends=audit_count()['send_started'] - before['send_started'])
    receive_storage_audit(root,label)
    save(directory / 'checks.json', record)
    retained_checks(root,record,inputs,label=label)
    if failed:raise RuntimeError('Remote audit execution failed; evidence preserved')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--verify-retained',action='store_true')
    parser.add_argument('--label',choices=['01','final-01'],default='01')
    args=parser.parse_args();root=args.directory.resolve()
    if args.verify_retained:
        folder='storage-audit' if args.label=='01' else 'storage-audit-final'
        inputs=inputs_for(root)
        if args.label!='01':inputs.update(scan_minimum=1,additional_source_markers=['VIOLET-COMET'])
        retained_checks(root,json.loads((root/'acceptance'/folder/'checks.json').read_text(encoding='utf-8')),inputs,label=args.label)
    else:run(root,label=args.label)


if __name__ == '__main__': main()
