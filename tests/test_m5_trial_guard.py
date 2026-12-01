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
            deleted=[]
            def aws(service,operation,*args):
                if operation=='get-caller-identity':return {'Account':'synthetic'}
                if operation=='describe-security-groups':return {'SecurityGroups':[{'GroupId':'sg-synthetic'}]}
                if operation=='describe-key-pairs':return {'KeyPairs':[{'KeyPairId':'key-synthetic'}]}
                if operation=='describe-instances':return {'Reservations':[]}
                if operation.startswith('delete-'):deleted.append((operation,args[-1]));return {}
                self.fail('Unexpected mutation '+operation)
            with patch.object(trial,'aws',side_effect=aws):trial.cleanup(root,record)
            self.assertEqual(deleted,[('delete-security-group','sg-synthetic'),('delete-key-pair','key-synthetic')])

    def test_first_boot_installs_expiry_before_any_package_or_application_step(self):
        script=trial.first_boot_guard(time.time()+3600,'redrag-m5-synthetic')
        self.assertLess(script.index('systemctl enable --now redrag-m5-stop.timer'),script.index('python3 /var/lib/redrag-m5-guard/host_guard.py quota'))
        self.assertNotIn('apt-get',script);self.assertIn('Persistent=true',script)
        self.assertIn('shutdown -h now',script)
