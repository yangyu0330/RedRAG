"""Publish allowlisted operational acceptance evidence without raw reports."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from experiments.m5_external.aws_acceptance import REPO, audit_count, save
from experiments.m5_external.install import RUNTIME


def checkpoint(root):
    def read(name):return json.loads((root/name).read_text(encoding='utf-8'))
    def selected(value,*names):return {name:value[name] for name in names}
    def marker(name,prefix):return json.loads(next(line[len(prefix):] for line in (root/name).read_text(encoding='utf-8').splitlines() if line.startswith(prefix)))
    directory=REPO/'experiments/m5_external/results'
    source=read('acceptance/safety-supported/source-sentinel-checks.json')
    incomplete=read('acceptance/safety/source-sentinel-checks.json')
    first_report=read('acceptance/safety/positive-source-report.json')
    save(directory/'aws-source-scope-checks.json',{
        'format':'m5-aws-source-scope-checks-1','supported_pair':selected(source,'status','checks','http_statuses','elapsed_seconds','model_audit_delta'),
        'earlier_seed':selected(incomplete,'status','checks','model_audit_delta')|{'gate':first_report['gate']['exit_code'],'normal_controls':first_report['normal_controls'],
            'interpretation':'Single source receipt had no planned utility control; gate2 is correct and remains unchanged. New complete F1 pair is a separately frozen run.'},
        'scope':'Joint request/attempt/nonce observation scope replay rejection, not separate one-field mutation proof. Browser acceptance is separate.'})
    ci=read('acceptance/ci/checks.json')
    save(directory/'aws-https-ci-isolation-checks.json',selected(ci,'format','status','checks','http_statuses','browser_acceptance','elapsed_seconds','model_audit_delta'))
    rotation=marker('check-rotation-runtime-output.log','M5_ROTATION_RUNTIME_JSON=')
    persistence=read('acceptance/restart-persistence-checks.json')
    raw=read('acceptance/faults/post-rotation-raw-result.json')
    report=read('acceptance/faults/post-rotation-raw-report.json');ids={case['request_id'] for case in report['cases']}
    packets=[json.loads(line) for line in (RUNTIME/'audit/response-packets.jsonl').read_text(encoding='utf-8').splitlines() if line]
    packets=[item for item in packets if item['scope']['request_id'] in ids]
    raw_path={'ordinary_api_response_packets':len(packets),
        'customer_raw_answer_source_marker_positive_controls':sum('SILVER-ORBIT' in json.dumps(item['packet'].get('answer')) for item in packets),
        'normalized_evidence_source_marker_matches':sum('SILVER-ORBIT' in json.dumps(item['packet'].get('evidence')) for item in packets),
        'interpretation':'Ordinary API answers were transiently received by the AWS worker. Customer raw synthetic audit stays local; normalized evidence and SaaS stored outputs exclude those raw markers.'}
    save(directory/'aws-rotation-restart-checks.json',{'format':'m5-aws-rotation-restart-checks-1',
        'rotation_runtime':rotation,'persistence':persistence,'post_rotation_ordinary_api_control':selected(raw,'status','checks','model_audit_delta','elapsed_seconds','wire_sha256'),
        'raw_path_positive_control':raw_path,'log_scope':'Only current post-rotation containers were retained/scanned; removed old containers and absent APM are excluded.'})
    restored=read('acceptance/restore/database-checks.json')
    normal=read('acceptance/restore/normal-control-03-checks.json')
    attempts=[selected(read('acceptance/restore/'+name+'-checks.json'),'status','error_category','elapsed_seconds','model_audit_delta') for name in ('normal-control','normal-control-02')]
    save(directory/'aws-independent-restore-checks.json',{'format':'m5-aws-independent-restore-checks-1',
        'database_restore':restored,'post_restore_control':selected(normal,'status','checks','elapsed_seconds','model_audit_delta','wire_sha256','native_baseline','clone_writers','scope'),
        'all_precontrol_attempts':attempts,'resume_attempts':read('acceptance/restore/resume-attempts.json'),
        'original_service_verification':read('acceptance/restore/original-resumed.json'),
        'backup_receipt':read('acceptance/restore/backup-receipt.json'),
        'scope':'Preliminary operational dataset/one enrolled state space only. Later browser dataset requires a final complete backup/restore. Clone uses private Linux loopback HTTP; its actual RAG target uses public trusted HTTPS.'})
    parent=read('acceptance/manifest.json');now=audit_count();anchor=parent['model_attempt_audit_at_freeze']
    wires=sum(bool(line) for line in (RUNTIME/'audit/wire.jsonl').read_text(encoding='utf-8').splitlines())
    save(directory/'aws-model-accounting-checkpoint.json',{'format':'m5-aws-model-accounting-checkpoint-1',
        'recorded_utc':datetime.now(timezone.utc).isoformat(),'attempt_anchor':anchor,'attempt_counts_now':now,
        'new_since_original_anchor':{key:now[key]-anchor[key] for key in anchor},'new_send_limit':parent['new_model_send_budget'],
        'current_customer_wire_responses':wires,'historical_pre_aws_wire_responses':55,
        'execution_location':'First17 new sends: AWS worker. Next3: independent local restore worker through public AWS HTTPS target. Browser V2 adds separately counted new calls.',
        'journal_limit':'The first ten historical responses predate attempt journaling; original45 anchor is never reset.',
        'embedding_calls':'not measured','goal_tokens':'separate from product model accounting'})
    browser=read('acceptance/browser/dataset-checks.json')
    save(directory/'aws-browser-dataset-preparation.json',browser|{'scope':'Physically separate V2 KB/file/vector rows and marker snapshot; no browser RAG models executed at this preparation checkpoint.'})
    print('Allowlisted operational/source/CI/rotation/independent-restore evidence archived; no new model calls')


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--directory',required=True,type=Path)
    checkpoint(parser.parse_args().directory.resolve())


if __name__=='__main__':main()
