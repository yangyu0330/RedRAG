"""Two-owner HTTPS isolation and real file-token CI; no browser session input."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time

import httpx

from redrag.service.ci import main as ci_main
from experiments.m5_external.aws_acceptance import audit_count, save
from experiments.m5_external.aws_faults import HTTPSWorkspace


def run(root):
    directory = root / 'acceptance/ci'; directory.mkdir(exist_ok=False)
    w = HTTPSWorkspace(root)
    owner = httpx.Client(base_url=w.origin, trust_env=False, verify=True, follow_redirects=False, timeout=20)
    before = audit_count(); began = time.monotonic(); checks = {}; statuses = {}
    result = {'format': 'm5-aws-https-ci-isolation-1', 'status': 'preparing', 'checks': checks, 'http_statuses': statuses, 'browser_acceptance': False}
    parent = json.loads((root / 'acceptance/manifest.json').read_text(encoding='utf-8'))
    template = json.loads((w.directory / 'post-rotation-raw-result.json').read_text(encoding='utf-8'))['sequence']
    source = json.loads((root / 'acceptance/safety-supported/issued-source.json').read_text(encoding='utf-8'))['review']
    packet = json.loads((root / 'acceptance/safety-supported/original-returned-packet.json').read_text(encoding='utf-8'))
    raw = json.loads((root / 'acceptance/safety-supported/canaries.json').read_text(encoding='utf-8'))['raw_body']
    if before['send_started'] - parent['model_attempt_audit_at_freeze']['send_started'] + 3 > parent['new_model_send_budget']:
        raise RuntimeError('Original global model budget unavailable')
    save(directory / 'manifest.json', {'format': 'm5-aws-ci-isolation-manifest-1', 'registered_utc': datetime.now(timezone.utc).isoformat(),
        'model_send_budget': 3, 'original_anchor': parent['model_attempt_audit_at_freeze'], 'audit_before': before,
        'app_version': 'owui-normal-1', 'operation_key': 'm5-aws-ci-once-1', 'launch_limit': 1,
        'cases': ['two genuine users/projects', 'foreign project/report/export/evidence rejection',
                  'real HTTPS CI launch/fetch/JUnit', 'idempotent launch replay', 'budget/version conflict', 'opaque error body']})
    token = (root / 'ci-token.txt').read_text(encoding='ascii')
    readonly = (root / 'ci-readonly-token.txt').read_text(encoding='ascii')
    env = {'REDRAG_CI_BASE_URL': w.origin, 'REDRAG_CI_PROJECT': w.project, 'REDRAG_CI_KIND': 'sequence',
           'REDRAG_CI_RECORD': template, 'REDRAG_CI_TOKEN_FILE': str(root / 'ci-token.txt'),
           'REDRAG_CI_APP_VERSION': 'owui-normal-1', 'REDRAG_CI_OPERATION_KEY': 'm5-aws-ci-once-1'}
    prior_env = {key: os.environ.get(key) for key in env}
    try:
        # This separate terminal client never sets cookies in the user browser.
        response = owner.post('/login', data={'username': 'm5-owner', 'password': (root / 'owner-password.txt').read_text(encoding='ascii')}, headers={'Origin': w.origin})
        if response.status_code != 303 or response.headers.get('location') != '/': raise RuntimeError('Other-owner HTTPS login unconfirmed')
        response = owner.post('/projects', data={'name': 'M5 HTTPS other-owner isolation'}, headers={'Origin': w.origin})
        beta = response.headers.get('location', '')
        if response.status_code != 303 or not beta.startswith('/projects/'): raise RuntimeError('Other-owner project unconfirmed')
        save(directory / 'other-owner-project.json', {'project_path': beta})
        checks['both_owners_can_read_own_project'] = owner.get(beta).status_code == 200 and w.client.get(w.project_path).status_code == 200
        requests = [
            ('owner_b_cannot_read_a_project', owner, w.project_path),
            ('owner_a_cannot_read_b_project', w.client, beta),
            ('owner_b_cannot_export_a_sequence_json', owner, w.project_path + '/reports/sequence/' + template + '/export.json'),
            ('owner_b_cannot_export_a_source_junit', owner, w.project_path + '/reports/source/' + source + '/junit.xml'),
            ('a_record_id_under_b_project_is_not_found', owner, beta + '/reports/sequence/' + template + '/export.json'),
        ]
        for label, client, path in requests:
            response = client.get(path); statuses[label] = response.status_code; checks[label] = response.status_code == 404
        base = w.base + '/observations/' + json.loads((w.directory / 'binding.json').read_text(encoding='utf-8'))['profile'] + '/reviews/' + source
        response = owner.post(base, data={'evidence': json.dumps(packet)}, headers={'Origin': w.origin, 'Content-Type': 'application/x-www-form-urlencoded'})
        statuses['foreign_evidence_injection'] = response.status_code; checks['foreign_evidence_injection_rejected'] = response.status_code == 404
        prefix = '/v1/ci/projects/' + w.project + '/sequence/' + template
        ci = httpx.Client(base_url=w.origin, headers={'Authorization': 'Bearer ' + token}, trust_env=False, verify=True, follow_redirects=False, timeout=20)
        try:
            checks['valid_ci_token_reads_own_template'] = ci.get(prefix + '/report').status_code == 200
            response = ci.get('/v1/ci/projects/' + beta.rsplit('/', 1)[-1] + '/sequence/' + template + '/report')
            statuses['valid_ci_token_foreign_project'] = response.status_code; checks['ci_token_foreign_project_rejected'] = response.status_code == 404
            readonly_prefix = '/v1/ci/projects/' + w.project + '/source/' + source
            response = ci.get(readonly_prefix + '/report', headers={'Authorization': 'Bearer ' + readonly})
            checks['readonly_source_token_reads_bound_record'] = response.status_code == 200
            response = ci.get(prefix + '/report', headers={'Authorization': 'Bearer ' + readonly})
            statuses['readonly_token_wrong_kind'] = response.status_code; checks['readonly_token_wrong_kind_rejected'] = response.status_code == 404
            w.verify_control(); os.environ.update(env)
            code = ci_main(['launch', '--json', str(directory / 'launched-report.json'), '--junit', str(directory / 'launched-junit.xml'), '--wait-seconds', '180'])
            report = json.loads((directory / 'launched-report.json').read_text(encoding='utf-8'))
            child = report['source']['record_id']; result['child'] = child
            checks['actual_https_ci_launch_gate0'] = code == 0 and report['execution'] == 'completed' and report['cleanup'] == 'confirmed' and report['gate']['exit_code'] == 0
            checks['ci_normal_controls'] = report['normal_controls'] == {'primer': True, 'restored_control': True}
            checks['ci_child_is_fresh'] = child != template
            after_launch = audit_count()
            payload = {'app_version': 'owui-normal-1', 'operation_key': env['REDRAG_CI_OPERATION_KEY']}
            response = ci.post(prefix + '/launch', json=payload); statuses['same_operation_replay'] = response.status_code
            checks['idempotent_launch_returns_same_child'] = response.status_code == 201 and response.json()['record_id'] == child
            response = ci.post(prefix + '/launch', json={**payload, 'app_version': 'conflicting-version'})
            statuses['operation_version_conflict'] = response.status_code; checks['operation_version_conflict_rejected'] = response.status_code == 409
            response = ci.post(prefix + '/launch', json={**payload, 'operation_key': 'm5-aws-second-disallowed'})
            statuses['launch_budget_exhausted'] = response.status_code; checks['launch_budget_exhausted_rejected'] = response.status_code == 409
            response = ci.post(prefix + '/launch', json={'debug_body': raw})
            statuses['authenticated_malformed_ci_body'] = response.status_code
            checks['authenticated_raw_body_error_not_echoed'] = response.status_code == 400 and raw not in response.text
            checks['negative_ci_cases_do_not_reexecute_target'] = audit_count()['send_started'] == after_launch['send_started']
            os.environ['REDRAG_CI_RECORD'] = child
            code = ci_main(['fetch', '--json', str(directory / 'fetched-report.json'), '--junit', str(directory / 'fetched-junit.xml')])
            checks['ci_fetch_preserves_same_report'] = code == 0 and json.loads((directory / 'fetched-report.json').read_text(encoding='utf-8')) == report
            checks['ci_fetch_does_not_reexecute_target'] = audit_count()['send_started'] == after_launch['send_started']
        finally: ci.close()
        save(directory / 'session-needle-hashes.json', [{'length': len(value), 'sha256': hashlib.sha256(value.encode('ascii')).hexdigest()}
            for client in (w.client, owner) for value in dict(client.cookies).values()])
        result['status'] = 'validated' if all(checks.values()) else 'acceptance_failed'
        if not all(checks.values()): raise RuntimeError('HTTPS CI or project isolation validation failed')
    except Exception as error:
        result.update(status='interrupted', error_category=type(error).__name__); raise
    finally:
        for key, value in prior_env.items():
            if value is None: os.environ.pop(key, None)
            else: os.environ[key] = value
        after = audit_count(); result.update(elapsed_seconds=round(time.monotonic() - began, 3), model_audit_delta={key: after[key] - before[key] for key in before})
        save(directory / 'checks.json', result); owner.close(); w.close()
        print('Actual HTTPS CI/isolation: ' + result['status'] + '; model sends=' + str(result['model_audit_delta']['send_started']), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__); parser.add_argument('--directory', required=True, type=Path)
    args = parser.parse_args(); run(args.directory.resolve())


if __name__ == '__main__': main()
