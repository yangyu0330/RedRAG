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


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('command',choices=['pin','run','upload','tunnel','receive-login','receive-backup-key'])
    parser.add_argument('--directory',required=True,type=Path);parser.add_argument('--file',type=Path)
    parser.add_argument('--timeout',type=int,default=1800);parser.add_argument('--role',choices=['owner','outsider']);args=parser.parse_args();root=args.directory.resolve()
    if args.command=='pin':pin(root)
    elif args.command=='run':run_script(root,args.file,args.timeout)
    elif args.command=='upload':upload(root,args.file,'/tmp/redrag-m5-source.tar')
    elif args.command=='receive-login':receive_login(root,args.role)
    elif args.command=='receive-backup-key':receive_backup_key(root)
    else:
        result=ssh(root,['-N','-T','-o','ExitOnForwardFailure=yes','-R','127.0.0.1:18896:127.0.0.1:18796'],timeout=8*3600)
        (root/'tunnel-output.log').write_bytes(result.stderr)
        if result.returncode:raise SystemExit('Native tunnel disconnected')


if __name__=='__main__':main()
