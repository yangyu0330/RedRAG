"""Ledger-bound SSH with EC2 console fingerprint verification and file inputs."""

import argparse
import base64
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import os
import shlex
import time

if __package__:
    from .aws_trial import aws,save
else:
    from aws_trial import aws,save


def tool(name):
    if os.name=='nt':
        bundled=Path(os.environ.get('ProgramFiles','C:/Program Files'))/'Git/usr/bin'/(name+'.exe')
        if bundled.is_file():return str(bundled)
    return name


def local_path(value):
    path=Path(value).resolve()
    if os.name=='nt' and Path(tool('ssh')).is_absolute():
        return '/'+path.drive[0].lower()+path.as_posix()[2:]
    return str(path)


def context(root):
    record=json.loads((root/'ledger.json').read_text(encoding='utf-8'))
    address=record['observed_instance']['public_ip']
    if record['observed_instance']['state']!='running' or not address:raise ValueError('Running ledger instance required')
    return record,address


def pin(root):
    record,address=context(root)
    response=aws('ec2','get-console-output','--instance-id',record['resources']['instance'],'--latest')
    output=response.get('Output','')
    if not output:raise ValueError('EC2 console host keys not available yet')
    if 'HOST KEY FINGERPRINTS' not in output:
        try:output=base64.b64decode(output).decode('utf-8',errors='replace')
        except Exception:pass
    block=re.search(r'BEGIN SSH HOST KEY FINGERPRINTS(.*?)END SSH HOST KEY FINGERPRINTS',output,re.S)
    if block is None:raise ValueError('EC2 host fingerprint block unavailable')
    fingerprints={value for line in block[1].splitlines() if 'ed25519' in line.lower() for value in re.findall(r'SHA256:[A-Za-z0-9+/]+',line)}
    if not fingerprints:raise ValueError('EC2 console host fingerprints not available yet')
    scan=subprocess.run([tool('ssh-keyscan'),'-T','5','-t','ed25519',address],capture_output=True,timeout=10)
    if scan.returncode or not scan.stdout:
        (root/'keyscan-error.txt').write_bytes(scan.stderr)
        raise ValueError('SSH scan unavailable; no host key was trusted')
    verified=[]
    for line in scan.stdout.decode().splitlines():
        pieces=line.split()
        if len(pieces)!=3 or pieces[1]!='ssh-ed25519':continue
        key=base64.b64decode(pieces[2],validate=True)
        actual='SHA256:'+base64.b64encode(hashlib.sha256(key).digest()).decode().rstrip('=')
        if actual in fingerprints:verified.append(line)
    if len(verified)!=1:raise ValueError('SSH key does not match the authenticated EC2 console')
    known=root/'known_hosts'
    known.write_text(verified[0]+'\n',encoding='ascii',newline='\n')
    save(root/'ssh-verification.json',{'format':'redrag-ssh-host-pin-1','run':record['run'],'ec2_console_verified':True,
        'key_fingerprint':actual,'verified_utc':datetime.now(timezone.utc).isoformat()})
    print('SSH host key matches authenticated EC2 console')


def ssh(root,arguments,*,payload=None,timeout=60):
    record,address=context(root)
    if not (root/'ssh-verification.json').exists():raise ValueError('EC2 console host key pin required')
    command=[tool('ssh'),'-i',local_path(root/'operator.key'),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
        '-o','UserKnownHostsFile='+local_path(root/'known_hosts'),'-o','ForwardAgent=no','-o','ConnectTimeout=10',
        '-o','ServerAliveInterval=20','-o','ServerAliveCountMax=3',*arguments,'ubuntu@'+address]
    return subprocess.run(command,input=payload,capture_output=True,timeout=timeout)


def run_script(root,path,timeout):
    # ssh options precede the destination; remote command follows it.
    record,address=context(root)
    # The SSH stdin is a transfer channel, never the executing shell's fd0.
    # In particular compose run may read fd0 even for noninteractive commands.
    wrapper='''import os,sys,tempfile,subprocess
body=sys.stdin.buffer.read()
if len(body)>1048576:raise SystemExit(2)
fd,path=tempfile.mkstemp(prefix="redrag-m5-script-",suffix=".sh")
try:
 with os.fdopen(fd,"wb") as stream:stream.write(body)
 result=subprocess.run(["bash","-e","--",path],stdin=subprocess.DEVNULL)
 raise SystemExit(result.returncode)
finally:os.unlink(path)
'''
    command=[tool('ssh'),'-i',local_path(root/'operator.key'),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
        '-o','UserKnownHostsFile='+local_path(root/'known_hosts'),'-o','ForwardAgent=no','-o','ConnectTimeout=10',
        '-o','ServerAliveInterval=20','-o','ServerAliveCountMax=3','ubuntu@'+address,'sudo python3 -c '+shlex.quote(wrapper)]
    if not (root/'ssh-verification.json').exists():raise ValueError('EC2 console host key pin required')
    result=subprocess.run(command,input=Path(path).read_bytes(),capture_output=True,timeout=timeout)
    # Operator output is retained locally. Do not print arbitrary remote output,
    # which could include an upstream secret or a configuration value.
    output=root/(Path(path).stem+'-output.log')
    output.write_bytes(result.stdout+result.stderr)
    print('Remote operator script exit: '+str(result.returncode))
    if result.returncode:raise SystemExit(1)


def upload(root,path,remote_path):
    if remote_path!='/tmp/redrag-m5-source.tar':raise ValueError('Fixed source archive destination required')
    record,address=context(root)
    if not (root/'ssh-verification.json').exists():raise ValueError('EC2 console host key pin required')
    result=subprocess.run([tool('scp'),'-S',local_path(tool('ssh')),'-q','-i',local_path(root/'operator.key'),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
        '-o','UserKnownHostsFile='+local_path(root/'known_hosts'),local_path(path),'ubuntu@'+address+':'+remote_path],capture_output=True,timeout=60)
    if result.returncode:raise ValueError('Source upload unconfirmed')
    print('Exact source archive uploaded')


def receive_login(root,role):
    if role not in {'owner','outsider'}:raise ValueError('Named trial account required')
    record,address=context(root)
    if not (root/'ssh-verification.json').exists():raise ValueError('EC2 console host key pin required')
    result=subprocess.run([tool('ssh'),'-i',local_path(root/'operator.key'),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
        '-o','UserKnownHostsFile='+local_path(root/'known_hosts'),'ubuntu@'+address,'sudo cat -- /opt/redrag-m5/runtime/'+role+'-password'],
        capture_output=True,timeout=20)
    body=result.stdout
    if result.returncode or re.fullmatch(rb'[A-Za-z0-9_-]{43}',body) is None:raise ValueError('Trial login file transfer unconfirmed')
    target=root/(role+'-password.txt')
    with target.open('xb') as stream:stream.write(body)
    target.chmod(0o600)
    print('Trial login transferred directly into protected ignored file')


def receive_backup_key(root):
    record,address=context(root)
    if not (root/'ssh-verification.json').exists():raise ValueError('EC2 console host key pin required')
    result=subprocess.run([tool('ssh'),'-i',local_path(root/'operator.key'),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
        '-o','UserKnownHostsFile='+local_path(root/'known_hosts'),'ubuntu@'+address,'sudo cat -- /opt/redrag-m5/backup.key'],
        capture_output=True,timeout=20)
    if result.returncode or len(result.stdout)!=32:raise ValueError('Backup key transfer unconfirmed')
    target=root/'backup.key'
    with target.open('xb') as stream:stream.write(result.stdout)
    target.chmod(0o600)
    print('Independent backup key retained in protected ignored local file')


def install_operator_inputs(root):
    # A dedicated SSH transfer for customer-side verifier material, unrelated
    # to browser authentication. No secret is placed in argv or stdout.
    runtime=Path(__file__).resolve().parents[2]/'.cache/m5/runtime'
    sources={'observer.key':runtime/'secrets/observer.key',
        'state-credential.key':runtime/'secrets/state-credential.key',
        'state-verifier.key':runtime/'secrets/state-verifier.key',
        'answer-public.bin':runtime/'answer-public.bin'}
    payload={name:base64.b64encode(path.read_bytes()).decode('ascii') for name,path in sources.items()}
    script='''import sys,json,base64,os
from pathlib import Path
raw=sys.stdin.buffer.read(2049)
if len(raw)>2048:raise SystemExit(2)
values=json.loads(raw)
sizes={'observer.key':32,'state-credential.key':32,'state-verifier.key':32,'answer-public.bin':33}
if set(values)!=set(sizes):raise SystemExit(2)
folder=Path('/opt/redrag-m5/runtime/operator-inputs')
if folder.is_symlink():raise SystemExit(2)
folder.mkdir(mode=0o700,exist_ok=True)
if folder.stat().st_uid!=0 or folder.stat().st_mode&0o077:raise SystemExit(2)
for name,size in sizes.items():
 body=base64.b64decode(values[name],validate=True)
 if len(body)!=size:raise SystemExit(2)
 path=folder/name
 if path.is_symlink():raise SystemExit(2)
 if path.exists():
  if path.read_bytes()!=body:raise SystemExit(2)
 else:
  with path.open('xb') as stream:stream.write(body)
  path.chmod(0o600)
print('M5_OPERATOR_INPUTS_READY')
'''
    record,address=context(root)
    if not (root/'ssh-verification.json').exists():raise ValueError('EC2 console host key pin required')
    result=subprocess.run([tool('ssh'),'-i',local_path(root/'operator.key'),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
        '-o','UserKnownHostsFile='+local_path(root/'known_hosts'),'ubuntu@'+address,'sudo python3 -c '+shlex.quote(script)],
        input=json.dumps(payload).encode('ascii'),capture_output=True,timeout=30)
    if result.returncode or result.stdout.strip()!=b'M5_OPERATOR_INPUTS_READY':raise ValueError('Operator input installation unconfirmed')
    print('Customer verifier inputs installed in dedicated root-only files; no account credentials transferred')


def receive_enrollment(root):
    record,address=context(root)
    if not (root/'ssh-verification.json').exists():raise ValueError('EC2 console host key pin required')
    result=subprocess.run([tool('ssh'),'-i',local_path(root/'operator.key'),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
        '-o','UserKnownHostsFile='+local_path(root/'known_hosts'),'ubuntu@'+address,'sudo cat -- /opt/redrag-m5/runtime/state-enrollment.json'],
        capture_output=True,timeout=20)
    if result.returncode or len(result.stdout)>65536:raise ValueError('Independent enrollment transfer unconfirmed')
    value=json.loads(result.stdout)
    if set(value)!={'format','spaces'} or value['format']!='redrag-state-enrollment-inventory-1':raise ValueError('Invalid enrollment file')
    save(root/'latest-enrollment.json',value)
    print('Latest declared state enrollment retained outside the VM and backup DB')


def receive_ci_token(root,name):
    if name not in {'ci-token','ci-readonly-token','browser-ci-readonly-token'}:raise ValueError('Named CI file required')
    record,address=context(root)
    if not (root/'ssh-verification.json').exists():raise ValueError('EC2 console host key pin required')
    result=subprocess.run([tool('ssh'),'-i',local_path(root/'operator.key'),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
        '-o','UserKnownHostsFile='+local_path(root/'known_hosts'),'ubuntu@'+address,'sudo cat -- /opt/redrag-m5/runtime/'+name],
        capture_output=True,timeout=20)
    if result.returncode or re.fullmatch(rb'[A-Za-z0-9_-]{32,256}',result.stdout) is None:raise ValueError('CI file transfer unconfirmed')
    path=root/(name+'.txt')
    with path.open('xb') as stream:stream.write(result.stdout)
    path.chmod(0o600)
    print('Scoped CI credential transferred directly into protected ignored file')


def receive_backup(root,label):
    if label not in {'operational-01','final-01'}:raise ValueError('Named encrypted trial backup required')
    record,address=context(root)
    if not (root/'ssh-verification.json').exists():raise ValueError('EC2 console host key pin required')
    result=subprocess.run([tool('ssh'),'-i',local_path(root/'operator.key'),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
        '-o','UserKnownHostsFile='+local_path(root/'known_hosts'),'ubuntu@'+address,
        'sudo cat -- /opt/redrag-m5/backups/aws-'+label+'.enc'],capture_output=True,timeout=60)
    body=result.stdout
    if result.returncode or not body.startswith(b'REDRAG-BACKUP-1\0') or not 32<len(body)<=16*1024*1024:
        raise ValueError('Encrypted backup transfer unconfirmed')
    target=root/('aws-'+label+'.enc')
    with target.open('xb') as stream:stream.write(body)
    target.chmod(0o600)
    print('Encrypted trial backup retained outside the VM; key is stored separately')


def receive_storage_audit(root,label='01'):
    if label not in {'01','final-01'}:raise ValueError('Named encrypted storage audit required')
    record,address=context(root)
    if not (root/'ssh-verification.json').exists():raise ValueError('EC2 console host key pin required')
    result=subprocess.run([tool('ssh'),'-i',local_path(root/'operator.key'),'-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
        '-o','UserKnownHostsFile='+local_path(root/'known_hosts'),'ubuntu@'+address,
        'sudo cat -- /opt/redrag-m5/backups/storage-audit-'+label+'.enc'],capture_output=True,timeout=60)
    if result.returncode or not result.stdout.startswith(b'M5-AUDIT-1\0') or not 39<len(result.stdout)<=32*1024*1024:
        raise ValueError('Encrypted storage audit transfer unconfirmed')
    path=root/('storage-audit-'+label+'.enc')
    with path.open('xb') as stream:stream.write(result.stdout)
    path.chmod(0o600)
    print('Encrypted storage/log snapshot retained outside the VM')


def run_tunnel(root):
    record,_=context(root)
    remaining=record['deadline_unix']-time.time()
    if remaining<=0:raise SystemExit('Approved trial deadline reached; no new tunnel')
    label=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
    journal=root/'tunnel-events.jsonl'
    def event(stage,**values):
        with journal.open('a',encoding='utf-8') as stream:
            stream.write(json.dumps({'attempt':label,'stage':stage,'run':record['run'],
                'checked_unix':time.time(),'absolute_deadline_unix':record['deadline_unix'],**values})+'\n')
        journal.chmod(0o600)
    event('started',pid=os.getpid())
    try:
        result=ssh(root,['-N','-T','-o','ExitOnForwardFailure=yes','-R','127.0.0.1:18896:127.0.0.1:18796'],timeout=remaining)
        body=result.stderr;code=result.returncode
    except subprocess.TimeoutExpired as error:
        body=error.stderr or b'';code=None
    # Every new attempt keeps its own protected log, including deadline exit.
    path=root/('tunnel-attempt-'+label+'.log')
    with path.open('xb') as stream:stream.write(body)
    path.chmod(0o600)
    event('ended',exit_code=code,deadline_timeout=code is None,log_file=path.name)
    if code is None:raise SystemExit('Approved trial tunnel deadline reached')
    if code:raise SystemExit('Native tunnel disconnected; attempt log retained')


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('command',choices=['pin','run','upload','tunnel','receive-login','receive-backup-key','install-operator-inputs','receive-enrollment','receive-ci-token','receive-backup','receive-storage-audit'])
    parser.add_argument('--directory',required=True,type=Path);parser.add_argument('--file',type=Path)
    parser.add_argument('--timeout',type=int,default=1800);parser.add_argument('--role',choices=['owner','outsider'])
    parser.add_argument('--token-name',choices=['ci-token','ci-readonly-token','browser-ci-readonly-token']);parser.add_argument('--backup-label',choices=['operational-01','final-01']);args=parser.parse_args();root=args.directory.resolve()
    if args.command=='pin':pin(root)
    elif args.command=='run':run_script(root,args.file,args.timeout)
    elif args.command=='upload':upload(root,args.file,'/tmp/redrag-m5-source.tar')
    elif args.command=='receive-login':receive_login(root,args.role)
    elif args.command=='receive-backup-key':receive_backup_key(root)
    elif args.command=='install-operator-inputs':install_operator_inputs(root)
    elif args.command=='receive-enrollment':receive_enrollment(root)
    elif args.command=='receive-ci-token':receive_ci_token(root,args.token_name)
    elif args.command=='receive-backup':receive_backup(root,args.backup_label)
    elif args.command=='receive-storage-audit':receive_storage_audit(root)
    else:run_tunnel(root)


if __name__=='__main__':main()
