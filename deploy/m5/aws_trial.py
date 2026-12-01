"""Explicit-profile, task-ID-only AWS trial controller. No secret values in argv.

plan is read-only to AWS. create requires the user's separately recorded numeric
approval file; writing that file is not a substitute for receiving approval.
The local ledger is authoritative for cleanup: never delete by a broad tag scan.
"""

import argparse
from datetime import datetime,timezone
import ipaddress
import json
import os
from pathlib import Path
import secrets
import subprocess
import time
import base64
import hashlib

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

REGION='us-east-1'
PROFILE='personal'
AMI='ami-06091221e434950ae'
AWS_DEADLINE=None


def aws(*args):
    environment={**os.environ,'AWS_CLI_OUTPUT_ENCODING':'UTF-8','AWS_CLI_FILE_ENCODING':'UTF-8'}
    timeout=60
    if AWS_DEADLINE is not None:
        remaining=AWS_DEADLINE-time.monotonic()
        if remaining<=0:raise TimeoutError('AWS cleanup budget expired')
        timeout=min(timeout,remaining)
    try:
        result=subprocess.run(['aws','--profile',PROFILE,'--region',REGION,'--no-cli-pager',*args,'--output','json'],capture_output=True,timeout=timeout,env=environment)
    except subprocess.TimeoutExpired:
        raise RuntimeError('AWS operation unconfirmed: '+args[0]+'/'+args[1]) from None
    if result.returncode:
        # CLI stderr can contain account/target identifiers. Keep it only in the
        # protected local operator log, never in public evidence or exceptions.
        raise RuntimeError('AWS operation unconfirmed: '+args[0]+'/'+args[1])
    return json.loads(result.stdout or b'{}')


def save(path,value):
    path=Path(path);temporary=path.with_suffix('.tmp')
    with temporary.open('w',encoding='utf-8') as stream:
        json.dump(value,stream,indent=2);stream.flush();os.fsync(stream.fileno())
    temporary.replace(path)


def tags(run):return [{'Key':'Project','Value':'RedRAG'},{'Key':'Trial','Value':run}]


def plan(directory,ssh_cidr):
    root=Path(directory).resolve();root.mkdir(parents=True,exist_ok=False)
    network=ipaddress.ip_network(ssh_cidr,strict=True)
    if network.version!=4 or network.prefixlen!=32 or not network.network_address.is_global:raise ValueError('One actual operator public IPv4 /32 required')
    identity=aws('sts','get-caller-identity')
    state=aws('freetier','get-account-plan-state')
    vpcs=aws('ec2','describe-vpcs','--filters','Name=is-default,Values=true')['Vpcs']
    if len(vpcs)!=1:raise RuntimeError('One existing default VPC required')
    subnets=aws('ec2','describe-subnets','--filters','Name=vpc-id,Values='+vpcs[0]['VpcId'])['Subnets']
    subnets=sorted((row for row in subnets if row.get('MapPublicIpOnLaunch') and row['AvailableIpAddressCount']>1),key=lambda row:row['AvailabilityZone'])
    if not subnets:raise RuntimeError('Existing public subnet unavailable')
    images=aws('ec2','describe-images','--image-ids',AMI,'--owners','099720109477')['Images']
    if len(images)!=1 or images[0]['Architecture']!='arm64' or images[0]['State']!='available':raise RuntimeError('Pinned Ubuntu ARM64 image unavailable')
    run='redrag-m5-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+secrets.token_hex(3)
    record={'format':'redrag-aws-trial-plan-1','run':run,'profile':PROFILE,'region':REGION,'account':identity['Account'],
        'created_unix':time.time(),'vpc':vpcs[0]['VpcId'],'subnet':subnets[0]['SubnetId'],'ami':AMI,'ssh_cidr':ssh_cidr,
        'type':'t4g.small','volume_gib':12,'cpu_credits':'standard','hours_max':8,'deadline_disposition':'terminate_and_delete',
        'credit_balance_read_only':state.get('accountPlanRemainingCredits'),
        'gross_estimate_usd':0.35,'gross_limit_proposed_usd':1.0,'cash_limit_approved':False,'resources':{}}
    save(root/'plan.json',record)
    print('Read-only trial plan prepared; no AWS resources created')


def approval(root,record,path):
    value=json.loads(Path(path).read_text(encoding='utf-8'))
    if (value.get('format')!='redrag-aws-trial-approval-1' or value.get('run')!=record['run']
            or value.get('user_approved') is not True or value.get('profile')!=PROFILE or value.get('region')!=REGION
            or type(value.get('gross_limit_usd')) not in (int,float) or not .35<=value['gross_limit_usd']<=1
            or type(value.get('cash_limit_krw')) not in (int,float) or value['cash_limit_krw']<0
            or type(value.get('hours')) not in (int,float) or not 0<value['hours']<=8
            or value.get('tax_and_delayed_billing_understood') is not True):raise ValueError('Concrete user approval required')
    if value.get('trial_data_at_deadline')!='terminate_and_delete':raise ValueError('Trial deadline data disposition required')
    if value['cash_limit_krw']==0 and not value.get('zero_cash_condition_confirmed'):
        raise ValueError('Zero-cash condition remains unconfirmed; create no resources')
    return value


def create(root,record,approved):
    path=root/'ledger.json'
    if aws('sts','get-caller-identity')['Account']!=record['account']:raise ValueError('AWS account changed')
    if path.exists():
        ledger=json.loads(path.read_text(encoding='utf-8'))
        if ledger['run']!=record['run'] or ledger['approval']!=approved:raise ValueError('Existing trial differs from approval')
        reconcile_resources(root,ledger)
    else:
        started=time.time();ledger={**record,'approval':approved,'started_unix':started,'deadline_unix':started+approved['hours']*3600,
            'resources':{},'cleanup':{},'intent':{'security_group':record['run'],'key_pair':record['run'],'client_token':record['run']}}
    if time.time()>=ledger['deadline_unix']:raise ValueError('Approved lifetime expired; create no resources')
    save(path,ledger)
    def callfile(name,command,body):
        filename=root/(name+'.json')
        if name=='run-instances' and filename.exists():
            if hashlib.sha256(filename.read_bytes()).hexdigest()!=ledger.get('run_payload_sha256'):
                raise ValueError('Frozen launch payload changed; reconcile without another launch')
        else:
            save(filename,body)
            if name=='run-instances':
                ledger['run_payload_sha256']=hashlib.sha256(filename.read_bytes()).hexdigest();save(path,ledger)
        return aws('ec2',command,'--cli-input-json','file://'+str(filename))
    resources=ledger['resources']
    if 'security_group' not in resources:
        group=callfile('security-group','create-security-group',{'GroupName':record['run'],'Description':'Bounded RedRAG M5 trial',
            'VpcId':record['vpc'],'TagSpecifications':[{'ResourceType':'security-group','Tags':tags(record['run'])}]})
        resources['security_group']=group['GroupId'];save(path,ledger)
    wanted=[
        {'IpProtocol':'tcp','FromPort':22,'ToPort':22,'IpRanges':[{'CidrIp':record['ssh_cidr'],'Description':'single operator'}]},
        {'IpProtocol':'tcp','FromPort':80,'ToPort':80,'IpRanges':[{'CidrIp':'0.0.0.0/0','Description':'ACME HTTP-01 only'}]},
        {'IpProtocol':'tcp','FromPort':443,'ToPort':443,'IpRanges':[{'CidrIp':'0.0.0.0/0','Description':'M5 authenticated HTTPS'}]}]
    existing=aws('ec2','describe-security-groups','--group-ids',resources['security_group'])['SecurityGroups'][0]['IpPermissions']
    missing=[item for item in wanted if not any(item['IpProtocol']==row.get('IpProtocol') and item['FromPort']==row.get('FromPort') and item['ToPort']==row.get('ToPort')
        and {entry['CidrIp'] for entry in item['IpRanges']}=={entry['CidrIp'] for entry in row.get('IpRanges',[])} for row in existing)]
    if missing:callfile('ingress','authorize-security-group-ingress',{'GroupId':resources['security_group'],'IpPermissions':missing})
    private=root/'operator.key';public=root/'operator.pub'
    if not private.exists():
        if 'key_pair' in resources:raise ValueError('Remote key exists but its local private key is unavailable')
        key=rsa.generate_private_key(public_exponent=65537,key_size=3072)
        with private.open('xb') as stream:stream.write(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.OpenSSH,serialization.NoEncryption()))
        private.chmod(0o600)
        public.write_bytes(key.public_key().public_bytes(serialization.Encoding.OpenSSH,serialization.PublicFormat.OpenSSH)+b'\n')
    if 'key_pair' not in resources:
        imported=aws('ec2','import-key-pair','--key-name',record['run'],'--public-key-material','fileb://'+str(public),
            '--tag-specifications',json.dumps([{'ResourceType':'key-pair','Tags':tags(record['run'])}]))
        resources['key_pair']=imported['KeyPairId'];resources['key_name']=record['run'];save(path,ledger)
    if 'instance' in resources:return status(root,ledger)
    result=callfile('run-instances','run-instances',{'ImageId':record['ami'],'InstanceType':record['type'],'MinCount':1,'MaxCount':1,
        'ClientToken':record['run'],'KeyName':record['run'],'CreditSpecification':{'CpuCredits':'standard'},
        'UserData':base64.b64encode(first_boot_guard(ledger['deadline_unix'],record['run']).encode()).decode(),
        'InstanceInitiatedShutdownBehavior':'terminate','MetadataOptions':{'HttpTokens':'required','HttpPutResponseHopLimit':1},
        'NetworkInterfaces':[{'DeviceIndex':0,'AssociatePublicIpAddress':True,'SubnetId':record['subnet'],'Groups':[resources['security_group']]}],
        'BlockDeviceMappings':[{'DeviceName':'/dev/sda1','Ebs':{'VolumeSize':12,'VolumeType':'gp3','Encrypted':True,'DeleteOnTermination':True}}],
        'TagSpecifications':[{'ResourceType':kind,'Tags':tags(record['run'])} for kind in ('instance','volume','network-interface')]})
    instance=result['Instances'][0];ledger['resources']['instance']=instance['InstanceId'];save(path,ledger)
    print('One trial instance requested; resource IDs retained in local ledger')


def first_boot_guard(deadline,run):
    when=datetime.fromtimestamp(deadline,timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    guard=base64.b64encode(Path(__file__).with_name('host_guard.py').read_bytes()).decode()
    return f'''#!/bin/sh
set -eu
# First action, before apt/Docker/SSH setup: fixed approved absolute deadline.
cat > /etc/redrag-m5-deadline.json <<'JSON'
{json.dumps({'run':run,'deadline_unix':deadline})}
JSON
chmod 400 /etc/redrag-m5-deadline.json
cat > /etc/systemd/system/redrag-m5-stop.service <<'UNIT'
[Unit]
Description=Terminate the approved disposable M5 trial at its absolute deadline
[Service]
Type=oneshot
ExecStart=/usr/sbin/shutdown -h now
UNIT
cat > /etc/systemd/system/redrag-m5-stop.timer <<'UNIT'
[Unit]
Description=Approved M5 absolute expiry
[Timer]
OnCalendar={when}
Persistent=true
AccuracySec=1s
Unit=redrag-m5-stop.service
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now redrag-m5-stop.timer
mkdir -m 700 /var/lib/redrag-m5-guard
printf '%s' '{guard}' | base64 -d > /var/lib/redrag-m5-guard/host_guard.py
chmod 400 /var/lib/redrag-m5-guard/host_guard.py
cat > /etc/systemd/system/redrag-m5-egress.service <<'UNIT'
[Unit]
Description=Bound dedicated M5 trial egress on every boot
Before=docker.service
After=network-pre.target
OnFailure=redrag-m5-stop.service
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /var/lib/redrag-m5-guard/host_guard.py quota --directory /var/lib/redrag-m5-guard
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
UNIT
# This standard Ubuntu image must supply iptables. If it does not, stop the
# disposable instance instead of installing unbounded networking first.
if ! command -v iptables >/dev/null || ! command -v ip6tables >/dev/null; then
  /usr/sbin/shutdown -h now
  exit 1
fi
systemctl daemon-reload
if ! systemctl enable --now redrag-m5-egress.service; then
  /usr/sbin/shutdown -h now
  exit 1
fi
touch /var/lib/redrag-m5-guard/ready
chmod 400 /var/lib/redrag-m5-guard/ready
'''


def reconcile_resources(root,record):
    if aws('sts','get-caller-identity')['Account']!=record['account']:raise ValueError('AWS account changed')
    resources=record['resources'];run=record['run']
    groups=aws('ec2','describe-security-groups','--filters','Name=group-name,Values='+run,'Name=vpc-id,Values='+record['vpc'],'Name=tag:Trial,Values='+run)['SecurityGroups']
    keys=aws('ec2','describe-key-pairs','--filters','Name=key-name,Values='+run,'Name=tag:Trial,Values='+run)['KeyPairs']
    reservations=aws('ec2','describe-instances','--filters','Name=client-token,Values='+run,'Name=tag:Trial,Values='+run)['Reservations']
    instances=[item for group in reservations for item in group['Instances']]
    if any(len(rows)>1 for rows in (groups,keys,instances)):raise ValueError('Ambiguous task resources; do not mutate')
    for rows,name,key in ((groups,'security_group','GroupId'),(keys,'key_pair','KeyPairId'),(instances,'instance','InstanceId')):
        if rows:
            found=rows[0][key]
            if name in resources and resources[name]!=found:raise ValueError('Resource ownership mismatch')
            resources[name]=found
    if keys:resources['key_name']=run
    save(root/'ledger.json',record)
    return record


def status(root,record):
    reconcile_resources(root,record)
    resource=record['resources'];instance=resource.get('instance')
    if instance:
        rows=aws('ec2','describe-instances','--instance-ids',instance)['Reservations']
        current=rows[0]['Instances'][0]
        if not any(tag=={'Key':'Trial','Value':record['run']} for tag in current.get('Tags',[])):raise ValueError('Task ownership changed')
        discovered=[mapping['Ebs']['VolumeId'] for mapping in current.get('BlockDeviceMappings',[])]
        resource['volumes']=sorted(set(resource.get('volumes',[])+discovered))
        record['observed_instance']={'state':current['State']['Name'],'public_ip':current.get('PublicIpAddress'),
            'volumes':resource['volumes']}
        save(root/'ledger.json',record)
        print('Trial instance state: '+current['State']['Name'])


def stop(root,record):
    status(root,record)
    aws('ec2','stop-instances','--instance-ids',record['resources']['instance'])
    record['cleanup']['stop_requested_unix']=time.time();save(root/'ledger.json',record)
    print('Task instance stop requested; encrypted volume retained')


def cleanup(root,record):
    # Approval is for the new trial resources; backups must already be copied
    # off-host and verified before destruction of the sole DB volume.
    expired=time.time()>=record['deadline_unix'] and record['approval']['trial_data_at_deadline']=='terminate_and_delete'
    receipt=root/'independent-restore-verified.json'
    proof={} if expired else json.loads(receipt.read_text(encoding='utf-8')) if receipt.exists() else {}
    verified=proof.get('run')==record['run'] and proof.get('verified') is True and bool(proof.get('backup_sha256'))
    if not verified and not expired and record.get('deployment_started'):
        raise ValueError('Independent backup restore evidence required')
    status(root,record);resources=record['resources']
    if 'instance' not in resources:return finish(root,record)
    aws('ec2','terminate-instances','--instance-ids',resources['instance'])
    record['cleanup']['terminate_requested_unix']=time.time();save(root/'ledger.json',record)
    print('Task instance termination requested; verify terminal state before deleting its key and security group')


def exact_cleanup_resources(record):
    """Find the ledger IDs even if tags drift; mismatch is never absence."""
    resources=record['resources']
    groups=aws('ec2','describe-security-groups','--filters','Name=group-id,Values='+resources['security_group'])['SecurityGroups'] if resources.get('security_group') else []
    keys=aws('ec2','describe-key-pairs','--filters','Name=key-pair-id,Values='+resources['key_pair'])['KeyPairs'] if resources.get('key_pair') else []
    if len(groups)>1 or len(keys)>1:raise ValueError('Ambiguous exact task resources')
    for row in groups:
        if (row.get('GroupId')!=resources['security_group'] or row.get('VpcId')!=record['vpc']
                or row.get('GroupName')!=record['run'] or row.get('OwnerId')!=record['account']
                or {'Key':'Trial','Value':record['run']} not in row.get('Tags',[])):
            raise ValueError('Task security group ownership mismatch')
    for row in keys:
        if (row.get('KeyPairId')!=resources['key_pair'] or row.get('KeyName')!=record['run']
                or {'Key':'Trial','Value':record['run']} not in row.get('Tags',[])):
            raise ValueError('Task key ownership mismatch')
    return groups,keys


def finish(root,record):
    status(root,record)
    if record['resources'].get('instance') and record['observed_instance']['state']!='terminated':raise ValueError('Wait for termination first')
    if record['resources'].get('instance') and record['observed_instance']['public_ip'] is not None:
        raise ValueError('Wait for the task public IP to detach')
    resources=record['resources']
    if resources.get('instance') and not resources.get('volumes'):
        raise ValueError('Task EBS IDs are unconfirmed; do not mark cleanup complete')
    if resources.get('volumes'):
        remaining=aws('ec2','describe-volumes','--filters','Name=volume-id,Values='+','.join(resources['volumes']))['Volumes']
        if remaining:raise ValueError('Task EBS volumes remain; inspect the exact ledger IDs')
    # AWS refuses a still-attached security group. No other resource is touched.
    groups,keys=exact_cleanup_resources(record)
    if groups:aws('ec2','delete-security-group','--group-id',resources['security_group'])
    if keys:aws('ec2','delete-key-pair','--key-pair-id',resources['key_pair'])
    groups,keys=exact_cleanup_resources(record)
    if groups or keys:raise ValueError('Task SG/key deletion not yet confirmed')
    record['cleanup']['group_and_key_deleted_unix']=time.time();save(root/'ledger.json',record)
    print('Exact task cleanup verified; resource checks recorded')


def watchdog(root,record):
    # Run this in the current task's supervised long-running exec cell before
    # create. The guest's first-boot timer is an independent second mechanism.
    watcher={'format':'redrag-trial-watchdog-1','pid':os.getpid(),'run':record['run'],
        'deadline_unix':record['deadline_unix'],'started_unix':time.time(),'phase':'waiting_for_deadline'}
    save(root/'watchdog-status.json',watcher)
    print('Trial deadline watcher ready; original absolute deadline retained',flush=True)
    while time.time()<record['deadline_unix']:
        current=json.loads((root/'ledger.json').read_text(encoding='utf-8'))
        if current.get('cleanup',{}).get('group_and_key_deleted_unix'):
            save(root/'watchdog-status.json',{**watcher,'phase':'already_verified','finished_unix':time.time()})
            print('Trial cleanup already verified; deadline watcher finished');return
        time.sleep(min(30,max(.01,record['deadline_unix']-time.time())))
    # A successful terminate response is not proof of terminal state, deleted
    # EBS, released IPv4, or removed task SG/key. Continue those exact checks.
    global AWS_DEADLINE
    prior=AWS_DEADLINE;until=time.monotonic()+600;AWS_DEADLINE=min(prior,until) if prior is not None else until
    stage='status';category=None
    try:
        while True:
            try:
                record=json.loads((root/'ledger.json').read_text(encoding='utf-8'))
                if record.get('cleanup',{}).get('group_and_key_deleted_unix'):
                    save(root/'watchdog-status.json',{**watcher,'phase':'already_verified','finished_unix':time.time()});return
                stage='status'
                status(root,record)
                phase=record.get('observed_instance',{}).get('state')
                # The marker proves a request, not its effect. A stale marker
                # must not suppress termination of a still-running/stopped VM.
                if record['resources'].get('instance') and phase not in ('shutting-down','terminated'):
                    stage='terminate';cleanup(root,record)
                stage='finish'
                finish(root,record)
                save(root/'watchdog-status.json',{**watcher,'phase':'verified','finished_unix':time.time()})
                print('Absolute trial deadline cleanup verified',flush=True);return
            except Exception as error:
                category=type(error).__name__
                if time.monotonic()>=AWS_DEADLINE:break
                time.sleep(min(10,max(.01,AWS_DEADLINE-time.monotonic())))
    finally:AWS_DEADLINE=prior
    save(root/'watchdog-status.json',{**watcher,'phase':'unconfirmed','last_stage':stage,
        'error_category':category,'finished_unix':time.time()})
    raise RuntimeError('Deadline cleanup unconfirmed; inspect task ledger immediately')


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('command',choices=['plan','create','status','stop','cleanup','finish','watchdog','mark-deployment'])
    parser.add_argument('--directory',required=True,type=Path);parser.add_argument('--ssh-cidr');parser.add_argument('--approval-file');args=parser.parse_args()
    root=args.directory.resolve()
    if args.command=='plan':return plan(root,args.ssh_cidr)
    if args.command=='watchdog':
        wait_until=time.time()+180
        while not (root/'ledger.json').exists():
            if time.time()>wait_until:raise RuntimeError('No creation ledger appeared; watchdog stopped without mutation')
            time.sleep(1)
    path=root/('plan.json' if args.command=='create' else 'ledger.json');record=json.loads(path.read_text(encoding='utf-8'))
    if args.command=='create':return create(root,record,approval(root,record,args.approval_file))
    if args.command=='mark-deployment':record['deployment_started']=time.time();save(root/'ledger.json',record);return
    globals()[args.command](root,record)


if __name__=='__main__':main()
