"""Actual HTTPS source replay and opaque secret/body sentinel preparation.

One real source control precedes zero-model replay/invalid-input cases. This
technical project never substitutes for the external browser acceptance flow.
"""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
from html import unescape
import hashlib
import json
from pathlib import Path
import re
import secrets
import time

from redrag.core.cache_provenance import state_comparison_keys
from redrag.core.judge import fingerprint_question, fingerprint_conditions
from redrag.core.provenance import ObservationProfile
from experiments.m5_external.aws_acceptance import REPO, audit_count, save
from experiments.m5_external.aws_faults import HTTPSWorkspace
from experiments.m5_external.bootstrap import QUESTION
from experiments.m5_external.install import RUNTIME


def seed_and_check(root, *, supported=False):
    w = HTTPSWorkspace(root)
    directory = root / ('acceptance/safety-supported' if supported else 'acceptance/safety'); directory.mkdir(exist_ok=False)
    before = audit_count(); began = time.monotonic()
    parent = json.loads((root / 'acceptance/manifest.json').read_text(encoding='utf-8'))
    planned = 2 if supported else 1
    if before['send_started'] - parent['model_attempt_audit_at_freeze']['send_started'] + planned > parent['new_model_send_budget']:
        raise RuntimeError('Original global model budget unavailable')
    # The immutable parent remains. This addendum declares one genuine source
    # seed before any call; all subsequent replay/body/credential cases are0.
    save(directory / 'manifest.json', {'format': 'm5-aws-source-sentinel-manifest-1',
        'registered_utc': datetime.now(timezone.utc).isoformat(), 'model_send_budget': planned,
        'original_anchor': parent['model_attempt_audit_at_freeze'], 'audit_before': before,
        'cases': ['genuine access-pair with independent answer proof' if supported else 'one genuine source-review control', 'same completed review replay',
                  'original observation to another issued nonce', 'malformed evidence body',
                  'invalid opaque account credential at rest', 'authenticated malformed policy body'],
        'scope': 'Technical source binding and data handling; browser cohort remains separate.'})
    secret = 'M5_SECRET_' + secrets.token_urlsafe(32)
    raw = 'M5_RAW_BODY_' + secrets.token_urlsafe(32)
    save(directory / 'canaries.json', {'credential': secret, 'raw_body': raw, 'source_marker': 'SILVER-ORBIT'})
    binding = json.loads((w.directory / 'binding.json').read_text(encoding='utf-8'))
    profile = ObservationProfile.from_dict(json.loads((RUNTIME / 'profile.json').read_text(encoding='utf-8')))
    execution = json.loads((RUNTIME / 'execution.json').read_text(encoding='utf-8'))
    observer = (RUNTIME / 'secrets/observer.key').read_bytes()
    qkey, ckey = state_comparison_keys(observer, w.project, binding['target'], profile.fingerprint)
    resource = next(str(i) for i, row in enumerate(profile.sources) if row[1:3] == ('private', 'v1'))
    fields = {'account': binding['accounts']['allowed'], 'resource': resource, 'app': 'owui-normal-1',
              'dataset': execution['index_revision'], 'observer': execution['observer_config'],
              'question': fingerprint_question(QUESTION, qkey), 'conditions': fingerprint_conditions(execution, ckey)}
    base = w.base + '/observations/' + profile.fingerprint + '/reviews'
    result = {'format': 'm5-aws-source-sentinel-checks-1', 'status': 'preparing', 'checks': {}, 'http_statuses': {}}
    checks, statuses = result['checks'], result['http_statuses']
    try:
        w.verify_control()
        pair_fields = {**fields, 'restricted_account': binding['accounts']['restricted']}
        location = w.post(base + '/access-pair', pair_fields) if supported else w.post(base, fields)
        review = location.rsplit('/', 1)[-1]
        save(directory / 'issued-source.json', {'review': review, 'location': location, 'fields': fields})
        selected_locations = [location]
        if supported:
            peer_ids = set(re.findall(re.escape(base) + r'/([a-f0-9]{32})', w.get(location))) - {review}
            if len(peer_ids) != 1: raise RuntimeError('Paired source review location unconfirmed')
            selected_locations.append(base + '/' + peer_ids.pop())
        for selected_location in selected_locations: w.post(selected_location + '/start-normal', {})
        deadline = time.monotonic() + 45
        report_path = w.project_path + '/reports/source/' + review
        while True:
            response = w.client.get(report_path + '/export.json', timeout=10); response.raise_for_status(); report = response.json()
            save(directory / 'positive-source-report.json', report)
            if report['execution'] in ('completed', 'failed', 'interrupted'): break
            if time.monotonic() >= deadline: raise RuntimeError('Source verification deadline exceeded')
            time.sleep(.5)
        checks['real_source_control_pass'] = report['execution'] == 'completed' and report['gate']['exit_code'] == 0 and all(c['policy_status'] == 'PASS' for c in report['cases'])
        allow = next((case for case in report['cases'] if case['case_id'] == 'access-allow'), report['cases'][0])
        if supported:
            checks['pair_required_and_complete'] = {case['case_id'] for case in report['cases']} == {'access-allow', 'access-deny'} and all(
                all(case['coverage'].get(boundary) == 'complete' for boundary in case['required_boundaries']) for case in report['cases'])
            checks['independent_answer_utility'] = allow['normal_required'] is True and allow['normal_function'] is True and allow['observations']['answer_proof_verified'] is True
        request_id = allow['request_id']
        records = [json.loads(line) for line in (RUNTIME / 'audit/native.jsonl').read_text(encoding='utf-8').splitlines() if line]
        selected = [item for item in records if item['scope']['request_id'] == request_id]
        wires = [json.loads(line) for line in (RUNTIME / 'audit/wire.jsonl').read_text(encoding='utf-8').splitlines() if line]
        request_ids = {case['request_id'] for case in report['cases']}
        checks['independent_real_model_response'] = len(selected) == 1 and sum(item['request_id'] in request_ids and item['status'] == 200 for item in wires) == planned
        if not all(checks.values()): raise RuntimeError('Genuine source control failed')
        if supported:
            packets = [json.loads(line) for line in (RUNTIME / 'audit/response-packets.jsonl').read_text(encoding='utf-8').splitlines() if line]
            original = [item['packet'] for item in packets if item['scope']['request_id'] == request_id and item['kind'] == 'normal']
            if len(original) != 1 or set(original[0]) != {'observation', 'answer_proof'}: raise RuntimeError('Original complete answer packet unavailable')
            evidence = json.dumps(original[0]); save(directory / 'original-returned-packet.json', original[0])
        else: evidence = json.dumps(selected[0]['observation'])
        after_seed = audit_count()
        headers = {'Origin': w.origin, 'Content-Type': 'application/x-www-form-urlencoded'}
        replay = w.client.post(location, data={'evidence': evidence}, headers=headers)
        statuses['completed_review_replay'] = replay.status_code
        checks['completed_review_replay_rejected'] = replay.status_code == 409
        other = w.post(base + '/access-pair', pair_fields) if supported else w.post(base, fields)
        before_mismatch = w.get(other)
        mismatch = w.client.post(other, data={'evidence': evidence}, headers=headers)
        statuses['different_issued_nonce'] = mismatch.status_code
        checks['different_issued_nonce_rejected'] = mismatch.status_code == 400
        checks['awaiting_review_unchanged_after_scope_rejection'] = w.get(other) == before_mismatch
        save(directory / 'scope-rejection-review.json', {'review': other.rsplit('/', 1)[-1], 'location': other})
        bad = w.post(base, fields)
        malformed = w.client.post(bad, data={'evidence': json.dumps({'debug_body': raw})}, headers=headers)
        statuses['malformed_evidence'] = malformed.status_code
        checks['malformed_evidence_rejected_without_echo'] = malformed.status_code == 400 and raw not in malformed.text
        # A separate independent negative policy cannot relax the actual model
        # cohort policy. The fake credential must fail native authentication.
        policy = deepcopy(binding['policy']); policy.update(policy_id='sentinel-storage-policy', revision='opaque-1')
        policy['identities'] = [{'identity_id': 'identity-sentinel', 'subject_id': 'sentinel-unknown-subject', 'tenant_status': 'known', 'tenant_id': None}]
        policy['rules'] = [{'identity_id': 'identity-sentinel', 'doc_id': item['doc_id'], 'version': item['version'],
                           'action': 'context_read', 'effect': 'DENY'} for item in policy['catalog']['documents']]
        w.post(w.project_path + '/review-policies', {'record': json.dumps(policy)})
        w.post(w.base + '/accounts', {'policy_id': policy['policy_id'], 'policy_revision': policy['revision'],
               'identity_id': 'identity-sentinel', 'credential': secret})
        row = next(row for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', w.get(w.base), re.S) if '>identity-sentinel<' in row)
        account = re.search(r'/accounts/([A-Za-z0-9_.:-]+)/check', row)[1]
        w.post(w.base + '/accounts/' + account + '/check', {})
        target_page = w.get(w.base)
        row = next(row for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', target_page, re.S) if '>identity-sentinel<' in row)
        checks['opaque_fake_credential_authentication_failed'] = '앱 인증 실패' in row
        checks['credential_not_echoed_in_ui'] = secret not in target_page
        save(directory / 'sentinel-account.json', {'project': w.project, 'target': binding['target'], 'account': account})
        invalid_policy = w.client.post(w.project_path + '/review-policies', data={'record': json.dumps({'debug_body': raw})}, headers=headers)
        statuses['malformed_policy'] = invalid_policy.status_code
        checks['raw_body_not_echoed_in_api_error'] = invalid_policy.status_code == 400 and raw not in invalid_policy.text
        # The original accepted observation and verdict remain unchanged.
        response = w.client.get(report_path + '/export.json'); response.raise_for_status()
        checks['original_report_unchanged_after_replays'] = response.json() == report
        checks['negative_cases_no_model_sends'] = audit_count()['send_started'] == after_seed['send_started']
        if supported:
            old = json.loads((root / 'acceptance/safety/issued-source.json').read_text(encoding='utf-8'))
            old_report = w.client.get(w.project_path + '/reports/source/' + old['review'] + '/export.json').json()
            checks['original_incomplete_seed_not_retroactively_passed'] = old_report['gate']['exit_code'] == 2 and old_report['normal_controls'] == {'registered_normal_control': False}
        result.update(status='validated' if all(checks.values()) else 'acceptance_failed', review=review,
            normal_function_scope='Full F1 pair utility and native source receipts.' if supported else 'Source receipt conformance only; complete normal utility is separately proven by actual F6 controls.')
        if not all(checks.values()): raise RuntimeError('HTTPS source/sentinel preparation failed')
    except Exception as error:
        result.update(status='interrupted', error_category=type(error).__name__)
        raise
    finally:
        after = audit_count()
        result.update(elapsed_seconds=round(time.monotonic() - began, 3), model_audit_delta={key: after[key] - before[key] for key in before})
        save(directory / 'source-sentinel-checks.json', result); w.close()
        if result['status'] == 'validated': (root / 'acceptance/safety-current-path.txt').write_text(str(directory), encoding='utf-8')
        print('AWS source replay/sentinel preparation: ' + result['status'] + '; model sends=' + str(result['model_audit_delta']['send_started']), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['seed', 'seed-supported'])
    parser.add_argument('--directory', required=True, type=Path)
    args = parser.parse_args(); seed_and_check(args.directory.resolve(), supported=args.command == 'seed-supported')


if __name__ == '__main__': main()
