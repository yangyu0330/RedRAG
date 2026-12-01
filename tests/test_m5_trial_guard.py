"""Fault windows in the disposable trial controller; no AWS/network calls."""

import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

MODULE=Path(__file__).resolve().parents[1]/'deploy/m5/aws_trial.py'
spec=importlib.util.spec_from_file_location('m5_trial',MODULE);trial=importlib.util.module_from_spec(spec);spec.loader.exec_module(trial)


class TrialGuardTests(unittest.TestCase):
    def fixture(self):
        return {'format':'redrag-aws-trial-plan-1','run':'redrag-m5-fault-window','profile':'personal','region':'us-east-1','account':'synthetic',
            'vpc':'vpc-synthetic','subnet':'subnet-synthetic','ami':'ami-synthetic','ssh_cidr':'1.1.1.1/32','type':'t4g.small','resources':{}}

    def group(self,record):
        return {'GroupId':'sg-synthetic','GroupName':record['run'],'VpcId':record['vpc'],
            'OwnerId':record['account'],'Tags':trial.tags(record['run'])}

    def key(self,record):
        return {'KeyPairId':'key-synthetic','KeyName':record['run'],'Tags':trial.tags(record['run'])}

    def test_lost_launch_response_reconciles_one_instance_without_extending_deadline(self):
        remote={'group':False,'key':False,'instance':False,'launches':0}
        with TemporaryDirectory() as folder:
            root=Path(folder);record=self.fixture();approved={'hours':1,'trial_data_at_deadline':'terminate_and_delete'}
            def aws(service,operation,*args):
                if operation=='get-caller-identity':return {'Account':'synthetic'}
                if operation=='create-security-group':remote['group']=True;return {'GroupId':'sg-synthetic'}
                if operation=='describe-security-groups':return {'SecurityGroups':[{'GroupId':'sg-synthetic','IpPermissions':[]}] if remote['group'] else []}
                if operation=='authorize-security-group-ingress':return {}
                if operation=='import-key-pair':remote['key']=True;return {'KeyPairId':'key-synthetic'}
                if operation=='describe-key-pairs':return {'KeyPairs':[{'KeyPairId':'key-synthetic'}] if remote['key'] else []}
                if operation=='run-instances':
                    body=json.loads(Path(args[args.index('--cli-input-json')+1].removeprefix('file://')).read_text())
                    self.assertEqual(body['ClientToken'],record['run']);self.assertEqual(body['InstanceInitiatedShutdownBehavior'],'terminate')
                    self.assertEqual(body['CreditSpecification'],{'CpuCredits':'standard'})
                    self.assertTrue(body['BlockDeviceMappings'][0]['Ebs']['Encrypted'])
                    remote['instance']=True;remote['launches']+=1
                    raise RuntimeError('synthetic response loss after allocation')
                if operation=='describe-instances':return {'Reservations':[{'Instances':[{'InstanceId':'i-synthetic','Tags':trial.tags(record['run']),
                    'State':{'Name':'running'},'BlockDeviceMappings':[{'Ebs':{'VolumeId':'vol-synthetic'}}]}]}] if remote['instance'] else []}
                self.fail('Unexpected API '+operation)
            with patch.object(trial,'aws',side_effect=aws):
                with self.assertRaises(RuntimeError):trial.create(root,record,approved)
                original=json.loads((root/'ledger.json').read_text())['deadline_unix']
                trial.create(root,record,approved)
            ledger=json.loads((root/'ledger.json').read_text())
            self.assertEqual(remote['launches'],1);self.assertEqual(ledger['resources']['instance'],'i-synthetic')
            self.assertEqual(ledger['resources']['volumes'],['vol-synthetic']);self.assertEqual(ledger['deadline_unix'],original)

    def test_partial_group_and_key_can_be_cleaned_without_database_backup(self):
        with TemporaryDirectory() as folder:
            root=Path(folder);record={**self.fixture(),'deadline_unix':time.time()+3600,'approval':{'trial_data_at_deadline':'terminate_and_delete'},'cleanup':{}}
            deleted=[];present={'group':True,'key':True}
            def aws(service,operation,*args):
                if operation=='get-caller-identity':return {'Account':'synthetic'}
                if operation=='describe-security-groups':return {'SecurityGroups':[self.group(record)] if present['group'] else []}
                if operation=='describe-key-pairs':return {'KeyPairs':[self.key(record)] if present['key'] else []}
                if operation=='describe-instances':return {'Reservations':[]}
                if operation.startswith('delete-'):
                    deleted.append((operation,args[-1]));present['group' if operation=='delete-security-group' else 'key']=False;return {}
                self.fail('Unexpected mutation '+operation)
            with patch.object(trial,'aws',side_effect=aws):trial.cleanup(root,record)
            self.assertEqual(deleted,[('delete-security-group','sg-synthetic'),('delete-key-pair','key-synthetic')])

    def test_first_boot_installs_expiry_before_any_package_or_application_step(self):
        script=trial.first_boot_guard(time.time()+3600,'redrag-m5-synthetic')
        self.assertLess(script.index('systemctl enable --now redrag-m5-stop.timer'),script.index('python3 /var/lib/redrag-m5-guard/host_guard.py quota'))
        self.assertNotIn('apt-get',script);self.assertIn('Persistent=true',script)
        self.assertIn('shutdown -h now',script)

    def test_deadline_watcher_verifies_ip_volume_and_exact_resources_after_response_loss(self):
        clock={'now':1001.0,'ticks':0}
        remote={'state':'running','ip':'1.1.1.1','volume':True,'group':True,'key':True,'terminations':0}
        deleted=[]
        with TemporaryDirectory() as folder:
            root=Path(folder)
            record={**self.fixture(),'deadline_unix':1000,'deployment_started':950,
                'approval':{'trial_data_at_deadline':'terminate_and_delete'},'cleanup':{'terminate_requested_unix':999},
                'resources':{'instance':'i-synthetic','security_group':'sg-synthetic','key_pair':'key-synthetic','volumes':['vol-synthetic']}}
            trial.save(root/'ledger.json',record)
            # The approved expired path must not be blocked by a corrupt local
            # backup receipt; its pre-deadline protection is checked separately.
            (root/'independent-restore-verified.json').write_text('{broken',encoding='utf-8')
            def sleep(seconds):
                clock['now']+=seconds;clock['ticks']+=1;remote['state']='terminated'
                if clock['ticks']>=2:remote['ip']=None
                if clock['ticks']>=3:remote['volume']=False
            def aws(service,operation,*args):
                if operation=='get-caller-identity':return {'Account':'synthetic'}
                if operation=='describe-security-groups':return {'SecurityGroups':[self.group(record)] if remote['group'] else []}
                if operation=='describe-key-pairs':return {'KeyPairs':[self.key(record)] if remote['key'] else []}
                if operation=='describe-instances':return {'Reservations':[{'Instances':[{'InstanceId':'i-synthetic',
                    'Tags':trial.tags(record['run']),'State':{'Name':remote['state']},'PublicIpAddress':remote['ip'],
                    'BlockDeviceMappings':[{'Ebs':{'VolumeId':'vol-synthetic'}}]}]}]}
                if operation=='terminate-instances':
                    self.assertEqual(args,('--instance-ids','i-synthetic'));remote['terminations']+=1
                    if remote['terminations']==1:raise RuntimeError('synthetic response loss after termination')
                    return {}
                if operation=='describe-volumes':
                    self.assertIn('Name=volume-id,Values=vol-synthetic',args)
                    return {'Volumes':[{'VolumeId':'vol-synthetic'}] if remote['volume'] else []}
                if operation in ('delete-security-group','delete-key-pair'):
                    self.assertGreaterEqual(clock['ticks'],3)
                    expected='sg-synthetic' if operation=='delete-security-group' else 'key-synthetic'
                    self.assertEqual(args[-1],expected);deleted.append(expected)
                    remote['group' if operation=='delete-security-group' else 'key']=False;return {}
                self.fail('Unexpected API '+operation)
            with patch.object(trial,'aws',side_effect=aws),patch.object(trial.time,'time',side_effect=lambda:clock['now']),\
                    patch.object(trial.time,'monotonic',side_effect=lambda:clock['now']),patch.object(trial.time,'sleep',side_effect=sleep):
                trial.watchdog(root,record)
            final=json.loads((root/'ledger.json').read_text(encoding='utf-8'))
            self.assertEqual(deleted,['sg-synthetic','key-synthetic'])
            self.assertEqual(final['deadline_unix'],1000)
            self.assertIn('group_and_key_deleted_unix',final['cleanup'])
            self.assertEqual(final['observed_instance']['state'],'terminated')
            self.assertIsNone(final['observed_instance']['public_ip'])
            self.assertEqual(remote['terminations'],1)
            self.assertEqual(json.loads((root/'watchdog-status.json').read_text())['phase'],'verified')

    def test_deadline_watcher_cannot_report_completion_while_volume_remains(self):
        clock={'now':1001.0}
        with TemporaryDirectory() as folder:
            root=Path(folder);record={**self.fixture(),'deadline_unix':1000,'cleanup':{'terminate_requested_unix':1000}}
            trial.save(root/'ledger.json',record)
            def sleep(seconds):clock['now']+=seconds
            with patch.object(trial,'cleanup') as cleanup,patch.object(trial,'status'),patch.object(trial,'finish',side_effect=ValueError('EBS still present')),\
                    patch.object(trial.time,'time',side_effect=lambda:clock['now']),\
                    patch.object(trial.time,'monotonic',side_effect=lambda:clock['now']),patch.object(trial.time,'sleep',side_effect=sleep):
                with self.assertRaisesRegex(RuntimeError,'Deadline cleanup unconfirmed'):trial.watchdog(root,record)
                cleanup.assert_not_called()
            final=json.loads((root/'ledger.json').read_text(encoding='utf-8'))
            self.assertNotIn('group_and_key_deleted_unix',final['cleanup'])
            self.assertGreaterEqual(clock['now'],1601)
            self.assertLess(clock['now'],1602)
            self.assertEqual(json.loads((root/'watchdog-status.json').read_text())['phase'],'unconfirmed')

    def test_predeadline_corrupt_receipt_never_authorizes_deletion(self):
        with TemporaryDirectory() as folder:
            root=Path(folder);record={**self.fixture(),'deadline_unix':time.time()+3600,'deployment_started':time.time(),
                'approval':{'trial_data_at_deadline':'terminate_and_delete'},'cleanup':{}}
            (root/'independent-restore-verified.json').write_text('{broken',encoding='utf-8')
            with patch.object(trial,'aws') as aws:
                with self.assertRaises(json.JSONDecodeError):trial.cleanup(root,record)
                aws.assert_not_called()

    def test_exact_resource_tag_drift_or_unconfirmed_delete_cannot_mark_cleanup_complete(self):
        for scenario in ('group_tag_drift','key_tag_drift','delete_response_without_absence','missing_volume_ids'):
            with self.subTest(scenario=scenario),TemporaryDirectory() as folder:
                root=Path(folder);record={**self.fixture(),'cleanup':{},
                    'resources':{'security_group':'sg-synthetic','key_pair':'key-synthetic'}}
                if scenario=='missing_volume_ids':
                    record['resources']['instance']='i-synthetic';record['observed_instance']={'state':'terminated','public_ip':None}
                deletes=[]
                def aws(service,operation,*args):
                    if operation=='describe-security-groups':
                        self.assertEqual(args,('--filters','Name=group-id,Values=sg-synthetic'))
                        row=self.group(record)
                        if scenario=='group_tag_drift':row['Tags']=[]
                        return {'SecurityGroups':[row]}
                    if operation=='describe-key-pairs':
                        self.assertEqual(args,('--filters','Name=key-pair-id,Values=key-synthetic'))
                        row=self.key(record)
                        if scenario=='key_tag_drift':row['Tags']=[]
                        return {'KeyPairs':[row]}
                    if operation.startswith('delete-'):deletes.append(operation);return {}
                    self.fail('Unexpected API '+operation)
                with patch.object(trial,'status'),patch.object(trial,'aws',side_effect=aws):
                    with self.assertRaises(ValueError):trial.finish(root,record)
                self.assertNotIn('group_and_key_deleted_unix',record['cleanup'])
                self.assertEqual(len(deletes),2 if scenario=='delete_response_without_absence' else 0)

    def test_cleanup_subprocess_timeout_uses_remaining_budget_and_stops_at_expiry(self):
        completed=trial.subprocess.CompletedProcess([],0,stdout=b'{}',stderr=b'')
        with patch.object(trial,'AWS_DEADLINE',1003.5),patch.object(trial.time,'monotonic',return_value=1001),\
                patch.object(trial.subprocess,'run',return_value=completed) as run:
            self.assertEqual(trial.aws('ec2','describe-volumes'),{})
            self.assertEqual(run.call_args.kwargs['timeout'],2.5)
            with patch.object(trial.time,'monotonic',return_value=1004):
                with self.assertRaises(TimeoutError):trial.aws('ec2','describe-volumes')
            self.assertEqual(run.call_count,1)
