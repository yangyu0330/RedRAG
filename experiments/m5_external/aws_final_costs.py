"""Read exact deleted trial resources and report estimates, never a final bill."""

import argparse
from datetime import datetime,timezone
import hashlib
import json
import math
from pathlib import Path

from deploy.m5.aws_trial import aws
from experiments.m5_external.aws_acceptance import REPO,audit_count,save


def stamp(value):
    return datetime.fromtimestamp(value,timezone.utc).isoformat()


def run(root):
    ledger=json.loads((root/'ledger.json').read_text(encoding='utf-8'));r=ledger['resources']
    if not ledger['cleanup'].get('group_and_key_deleted_unix'):raise RuntimeError('Cleanup not complete')
    reservations=aws('ec2','describe-instances','--instance-ids',r['instance'])['Reservations']
    instance=reservations[0]['Instances'][0]
    volumes=aws('ec2','describe-volumes','--filters','Name=volume-id,Values='+','.join(r['volumes']))['Volumes']
    groups=aws('ec2','describe-security-groups','--filters','Name=group-id,Values='+r['security_group'])['SecurityGroups']
    keys=aws('ec2','describe-key-pairs','--filters','Name=key-pair-id,Values='+r['key_pair'])['KeyPairs']
    credit=aws('freetier','get-account-plan-state')
    restore=json.loads((root/'independent-restore-verified.json').read_text(encoding='utf-8'))
    checked=datetime.now(timezone.utc);hours=(checked.timestamp()-ledger['started_unix'])/3600
    rounded_hours=math.ceil(hours)
    charges={'ec2':round(rounded_hours*.0168,6),'gp3':round(12*.08*rounded_hours/730,6),
        'public_ipv4':round(rounded_hours*.005,6),'data_transfer_reserve':.12}
    gross=round(sum(charges.values())*1.1,4)
    checks={'instance_terminated':instance['State']['Name']=='terminated','public_ipv4_detached':instance.get('PublicIpAddress') is None,
        'all_known_task_ebs_absent':not volumes,'exact_security_group_absent':not groups,'exact_key_pair_absent':not keys,
        'cleanup_before_approved_deadline':ledger['cleanup']['group_and_key_deleted_unix']<ledger['deadline_unix'],
        'complete_two_space_independent_restore':restore['verified'] is True and restore.get('declared_native_spaces')==2,
        'off_host_final_backup_unchanged':hashlib.sha256((root/'aws-final-01.enc').read_bytes()).hexdigest()==restore['backup_sha256'],
        'within_approved_gross_usage_limit_estimate':gross<=1}
    anchor=json.loads((root/'acceptance/manifest.json').read_text(encoding='utf-8'))['model_attempt_audit_at_freeze'];audit=audit_count()
    result={'format':'m5-aws-final-cleanup-costs-1','status':'validated' if all(checks.values()) else 'acceptance_failed','checks':checks,
        'checked_utc':checked.isoformat(),'region':'us-east-1','created_configuration':{'instance':'t4g.small','instance_count':1,'encrypted_gp3_gib':12,'public_ipv4_count':1,'eip':False,'cpu_credits':'standard'},
        'started_utc':stamp(ledger['started_unix']),'termination_requested_utc':stamp(ledger['cleanup']['terminate_requested_unix']),
        'cleanup_verified_utc':stamp(ledger['cleanup']['group_and_key_deleted_unix']),'approved_deadline_utc':stamp(ledger['deadline_unix']),
        'runtime_to_absence_observation_hours_upper':round(hours,4),'estimate_rounded_hours':rounded_hours,
        'estimated_gross_before_credits_usd':gross,'estimate_components_usd':charges,'tax_reserve_fraction':.1,
        'credit_before_usd':ledger.get('credit_balance_read_only'),'credit_after_read_only_usd':credit.get('accountPlanRemainingCredits'),
        'approved_gross_usage_limit_usd':1,'approved_cash_reserve_krw':1000,'final_invoice_usd':None,'final_cash_invoice_krw':None,
        'billing_status':'Unconfirmed. Credit/account API and earlier zero/no-data Bills are delayed snapshots, not a finalized usage/tax invoice. No paid Cost Explorer API used.',
        'data_transfer':'Final billed/actual bytes unmeasured; estimate includes full configured transfer reserve, no free allocation assumed.',
        'remaining_aws_task_resources':{'running_instances':0,'ebs_volumes':0,'attached_public_ipv4':0,'security_groups':0,'key_pairs':0},
        'expected_residual_aws_task_cost_usd':0,'models_after_aws_acceptance_anchor':{k:audit[k]-anchor[k] for k in anchor},
        'off_host_retention_expiry_utc':'2026-12-31T13:38:24Z','off_host_expiry_enforcement':'Operator deletion; no automatic local-backup deletion configured.',
        'limits':'Exact ledger resources only. Existing VPC/subnet and all unrelated resources preserved. API resource absence does not finalize delayed billing.'}
    save(root/'final-cleanup-costs.json',result);save(REPO/'experiments/m5_external/results/aws-final-cleanup-costs.json',result)
    if result['status']!='validated':raise RuntimeError('Final exact resource/cost checks failed')
    print('Exact task resources absent; conservative gross estimate USD'+str(gross)+'; final credits/tax/cash invoice unconfirmed')


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--directory',required=True,type=Path)
    run(parser.parse_args().directory.resolve())


if __name__=='__main__':main()
