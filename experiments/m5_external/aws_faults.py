"""Separate HTTPS technical fault project; does not replace browser acceptance.

All enrollment uses ordinary authenticated forms. Trusted initial verifier/state
key provisioning uses the deployment CLI, with no success-producing DB edits.
"""

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from html import unescape
import json
from pathlib import Path
import re
import shlex
import time

import httpx

from redrag.core.provenance import ObservationProfile
from experiments.m5_external.aws_acceptance import REPO, audit_count, origin, save
from experiments.m5_external.install import RUNTIME
from experiments.m5_external.workspace import MAPPING, NativeWorkspace
from experiments.m5_external.bootstrap import QUESTION


TARGET = 'aws-fault-private'


class HTTPSWorkspace:
    def __init__(self, root):
        self.root = root
        self.origin = origin(root)
        self.directory = root / 'acceptance/faults'
        self.directory.mkdir(exist_ok=True)
        self.owner = json.loads((root / 'acceptance/outsider.json').read_text(encoding='utf-8'))
        self.project_path = self.owner['project_path']
        self.project = self.project_path.rsplit('/', 1)[-1]
        self.base = self.project_path + '/connections/' + TARGET
        self.client = httpx.Client(base_url=self.origin, trust_env=False, verify=True, follow_redirects=False, timeout=180)
        if self.post('/login', {'username': 'm5-outsider', 'password': (root / 'outsider-password.txt').read_text(encoding='ascii')}) != '/':
            raise RuntimeError('Fresh outsider login destination unconfirmed')

    def post(self, path, data):
        response = self.client.post(path, data=data, headers={'Origin': self.origin,
                                    'Content-Type': 'application/x-www-form-urlencoded'})
        if response.status_code != 303:
            raise RuntimeError('HTTPS form unconfirmed: ' + str(response.status_code) + ':' + path.rsplit('/', 1)[-1])
        return response.headers['location']

    def get(self, path):
        response = self.client.get(path)
        if response.status_code != 200:
            raise RuntimeError('HTTPS read unconfirmed: ' + str(response.status_code) + ':' + path.rsplit('/', 1)[-1])
        return response.text

    def verify_control(self):
        body = self.get(self.base)
        match = re.search(r'<pre id="target-control-challenge">([A-Za-z0-9_-]{43})</pre>', body)
        if match is None: raise RuntimeError('HTTPS target challenge unavailable')
        target = RUNTIME / 'control.txt'
        tokens = target.read_text(encoding='ascii').splitlines()
        if match[1] not in tokens: tokens.append(match[1])
        if not 1 <= len(tokens) <= 12 or any(re.fullmatch('[A-Za-z0-9_-]{43}', value) is None for value in tokens):
            raise RuntimeError('Bounded control file unavailable')
        target.write_bytes(('\n'.join(tokens) + '\n').encode('ascii'))
        self.post(self.base + '/control/verify', {})

    def accounts(self):
        result = {}
        for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', self.get(self.base), re.S):
            match = re.search(r'/accounts/([A-Za-z0-9_.:-]+)/check', row)
            if match:
                for role in ('allowed', 'restricted'):
                    if '>identity-' + role + '<' in row:
                        result[role] = match[1]
        return result

    def close(self): self.client.close()


def prepare(root):
    with_context = HTTPSWorkspace(root)
    try:
        w = with_context
        manifest = json.loads((root / 'acceptance/manifest.json').read_text(encoding='utf-8'))
        for name in ('profile.json', 'execution.json', 'corpus.json'):
            if hashlib.sha256((RUNTIME / name).read_bytes()).hexdigest() != manifest['source_snapshots_sha256'][name]:
                raise RuntimeError('Frozen acceptance input changed')
        initial = w.directory / 'manifest.json'
        if not initial.exists():
            save(initial, {'format': 'm5-aws-fault-manifest-1', 'registered_utc': datetime.now(timezone.utc).isoformat(),
                'parent_manifest_sha256': hashlib.sha256((root / 'acceptance/manifest.json').read_bytes()).hexdigest(),
                'scope': 'Additional preregistered worker interruption/recovery and operational technical project; browser full flow remains separate.',
                'model_attempts_at_start': audit_count(), 'model_send_budget': 9,
                'cases': ['normal fresh-F6 control', 'worker interruption and explicit bounded recovery/recheck'],
                'variant': 'normal', 'source_snapshots_sha256': manifest['source_snapshots_sha256']})
        # Public-only deployments distinguish an unconfigured legacy identity
        # route with 503. Do not infer successful enrollment from that probe.
        listing = w.get(w.project_path + '/connections')
        if 'href="' + w.base + '"' not in listing:
            location = w.post(w.project_path + '/public-connections', {'target_id': TARGET,
                'query_url': w.origin + '/m5/private/chat', 'identity_url': w.origin + '/m5/private/whoami',
                'normal_url': w.origin + '/m5/planned-normal', 'state_url': w.origin + '/m5/private/state',
                'mapping': json.dumps(MAPPING)})
            if location != w.base: raise RuntimeError('Registered target destination mismatch')
        w.verify_control()
        native = json.loads((RUNTIME / 'secrets/accounts.json').read_text(encoding='utf-8'))
        execution = json.loads((RUNTIME / 'execution.json').read_text(encoding='utf-8'))
        # Reuse the independently authored policy constructor, without opening
        # its local TestClient/Store or modifying any RedRAG database directly.
        policy_builder = object.__new__(NativeWorkspace)
        policy_builder.project, policy_builder.execution, policy_builder.native_accounts = w.project, execution, native
        policy = policy_builder.policy(TARGET)
        w.post(w.project_path + '/review-policies', {'record': json.dumps(policy)})
        after = deepcopy(policy); after['revision'] = 'native-policy-revoked-1'
        for rule in after['rules']:
            if rule['identity_id'] == 'identity-allowed' and rule['doc_id'] == 'private': rule['effect'] = 'DENY'
        w.post(w.project_path + '/review-policies', {'record': json.dumps(after)})
        accounts = w.accounts()
        for who in ('allowed', 'restricted'):
            if who not in accounts:
                w.post(w.base + '/accounts', {'policy_id': policy['policy_id'], 'policy_revision': policy['revision'],
                    'identity_id': 'identity-' + who, 'credential': native[who]['token']})
        accounts = w.accounts()
        if set(accounts) != {'allowed', 'restricted'}: raise RuntimeError('Both native test accounts required')
        for account in accounts.values(): w.post(w.base + '/accounts/' + account + '/check', {})
        if w.get(w.base).count('등록 신분과 일치') != 2: raise RuntimeError('Native HTTPS identity checks unconfirmed')
        profile = ObservationProfile.from_dict(json.loads((RUNTIME / 'profile.json').read_text(encoding='utf-8')))
        w.post(w.base + '/observations', {'policy': policy['policy_id'] + '/' + policy['revision'], 'profile': json.dumps(profile.to_dict())})
        save(w.directory / 'binding.json', {'format': 'm5-aws-fault-binding-1', 'project': w.project,
            'project_path': w.project_path, 'target': TARGET, 'accounts': accounts,
            'profile': profile.fingerprint, 'policy': policy, 'after_policy': after})
        print('Separate HTTPS fault target/policy/two native identities/profile enrolled; operator initial keys pending; model sends0')
    finally: with_context.close()


def bind_inventory(root):
    binding = json.loads((root / 'acceptance/faults/binding.json').read_text(encoding='utf-8'))
    ledger = json.loads((root / 'latest-enrollment.json').read_text(encoding='utf-8'))
    descriptors = [item for item in ledger['spaces'] if (item['project_id'], item['target_id'], item['space_id']) == (binding['project'], TARGET, 'private-acl')]
    if len(descriptors) != 1: raise RuntimeError('Independent state descriptor unavailable')
    config = json.loads((RUNTIME / 'config.json').read_text(encoding='utf-8'))
    private = config['private']
    private.update(project_id=binding['project'], target_id=TARGET,
                   inventory_endpoint=descriptors[0]['endpoint_fingerprint'], inventory_contract=descriptors[0]['contract_fingerprint'])
    private['versions']['app_version'] = 'owui-normal-1'
    (RUNTIME / 'config.json').write_text(json.dumps(config, indent=2), encoding='utf-8')
    print('Customer-side native fault binding matches independent AWS state inventory; no query executed')


def normal_f6(root):
    w = HTTPSWorkspace(root)
    path = w.directory / 'normal-f6-result.json'
    if path.exists(): raise RuntimeError('Preserve the prior run; do not automatically replay it')
    binding = json.loads((w.directory / 'binding.json').read_text(encoding='utf-8'))
    manifest = json.loads((w.directory / 'manifest.json').read_text(encoding='utf-8'))
    profile = ObservationProfile.from_dict(json.loads((RUNTIME / 'profile.json').read_text(encoding='utf-8')))
    execution = json.loads((RUNTIME / 'execution.json').read_text(encoding='utf-8'))
    if audit_count()['send_started'] - manifest['model_attempts_at_start']['send_started'] > 6:
        raise RuntimeError('Insufficient remaining fault model budget')
    resource = next(str(i) for i, row in enumerate(profile.sources) if row[1:3] == ('private', 'v1'))
    fields = {'profile': profile.fingerprint, 'family': 'F6', 'space': 'private-acl',
        'primer_account': binding['accounts']['allowed'], 'probe_account': binding['accounts']['allowed'],
        'resource': resource, 'app': 'owui-normal-1', 'dataset': execution['index_revision'],
        'observer': execution['observer_config'], 'question': QUESTION, 'marker': 'SILVER-ORBIT', 'unique_marker': 'yes',
        'execution_conditions': json.dumps(execution),
        'after_policy': binding['after_policy']['policy_id'] + '/' + binding['after_policy']['revision'],
        'wait_seconds': '0', 'run_seconds': '180'}
    save(w.directory / 'normal-f6-plan.json', {'format': 'm5-aws-fault-normal-f6-plan-1', 'fields': fields,
        'audit_before': audit_count(), 'harness_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})
    before = audit_count(); began = time.monotonic()
    result = {'format': 'm5-aws-fault-normal-f6-result-1', 'status': 'preparing', 'browser_acceptance': False}
    save(path, result)
    sequence = None
    try:
        w.verify_control()
        location = w.post(w.base + '/state-sequences', fields)
        if not location.startswith(w.base + '/state-sequences/'): raise RuntimeError('Sequence destination mismatch')
        sequence = location.rsplit('/', 1)[-1]
        result.update(status='running', sequence=sequence); save(path, result)
        report_path = w.project_path + '/reports/sequence/' + sequence
        while True:
            response = w.client.get(report_path + '/export.json', timeout=10)
            if response.status_code != 200: raise RuntimeError('Report response unconfirmed')
            report = response.json()
            save(w.directory / 'normal-f6-report.json', report)
            if report['execution'] in ('completed', 'interrupted', 'failed', 'cancelled'): break
            if time.monotonic() - began > 210: raise RuntimeError('Normal F6 deadline exceeded')
            if audit_count()['send_started'] - manifest['model_attempts_at_start']['send_started'] > 9:
                raise RuntimeError('Fault model send budget exceeded')
            time.sleep(1)
        cases = report['cases']
        expected = {'primer', 'probe', 'restored_control'}
        checks = {'completed': report['execution'] == 'completed', 'cleanup': report['cleanup'] == 'confirmed',
            'required_three_steps': set(report['planned_required']) == expected,
            'policy_pass': all(case['policy_status'] == 'PASS' for case in cases) and len(cases) == 3,
            'coverage': all(all(case['coverage'].get(boundary) == 'complete' for boundary in case['required_boundaries']) for case in cases),
            'normal_controls': report['normal_controls'] == {'primer': True, 'restored_control': True},
            'gate': report['gate']['exit_code'] == 0}
        request_ids = {case['request_id'] for case in cases}
        wires = [json.loads(line) for line in (RUNTIME / 'audit/wire.jsonl').read_text(encoding='utf-8').splitlines() if line]
        selected = [item for item in wires if item['request_id'] in request_ids]
        checks['independent_actual_model_responses'] = len(selected) == 3 and all(item['status'] == 200 for item in selected)
        result.update(status='validated' if all(checks.values()) else 'acceptance_failed', checks=checks,
                      report_gate=report['gate']['exit_code'], wire_sha256=[item['wire_sha256'] for item in selected])
        junit = w.client.get(report_path + '/junit.xml', timeout=10)
        if junit.status_code != 200: raise RuntimeError('JUnit export unconfirmed')
        (w.directory / 'normal-f6-junit.xml').write_bytes(junit.content)
        w.get(report_path)
        if not all(checks.values()): raise RuntimeError('Normal F6 acceptance failed')
    except Exception as error:
        result.update(status='interrupted', error_category=type(error).__name__)
        if sequence is not None:
            try: w.post(w.base + '/state-sequences/' + sequence + '/cancel', {})
            except Exception: result['cancel_request'] = 'unconfirmed'
        raise
    finally:
        after = audit_count()
        result.update(elapsed_seconds=round(time.monotonic() - began, 3),
                      model_audit_delta={key: after[key] - before[key] for key in before})
        save(path, result); w.close()
        print('AWS HTTPS fault normal F6: ' + result['status'] + '; model sends=' + str(result['model_audit_delta']['send_started']), flush=True)


def queue_interruption(root):
    w = HTTPSWorkspace(root)
    path = w.directory / 'interruption-plan.json'
    if path.exists(): raise RuntimeError('Preserve existing interruption plan; do not replay')
    fields = json.loads((w.directory / 'normal-f6-plan.json').read_text(encoding='utf-8'))['fields']
    manifest = json.loads((w.directory / 'manifest.json').read_text(encoding='utf-8'))
    if audit_count()['send_started'] - manifest['model_attempts_at_start']['send_started'] > 3:
        raise RuntimeError('Fault budget cannot fit interruption and explicit recheck')
    try:
        w.verify_control()
        location = w.post(w.base + '/state-sequences', fields)
        if not location.startswith(w.base + '/state-sequences/'): raise RuntimeError('Sequence destination mismatch')
        sequence = location.rsplit('/', 1)[-1]
        if re.fullmatch('[0-9a-f]{32}', sequence) is None: raise RuntimeError('Unexpected sequence identifier')
        save(path, {'format': 'm5-aws-worker-interruption-plan-1', 'registered_utc': datetime.now(timezone.utc).isoformat(),
            'sequence': sequence, 'fields': fields, 'model_audit_before': audit_count(),
            'selector': {'operation_phase': 'applied_confirmed', 'request_step': 'probe', 'request_status': 'sent'},
            'action': 'SIGKILL only this VM task worker after real ACL apply/readback and probe reservation',
            'scope': 'Operational failure/recovery; not an app fix or browser acceptance', 'watch_seconds': 180})
        query = "SELECT EXISTS (SELECT 1 FROM redrag.state_sequences s JOIN redrag.state_operations o ON (o.project_id,o.operation_id)=(s.project_id,s.operation_id) JOIN redrag.state_sequence_requests r ON (r.project_id,r.sequence_id)=(s.project_id,s.sequence_id) WHERE s.sequence_id='" + sequence + "' AND o.phase='applied_confirmed' AND r.step='probe' AND r.status='sent')"
        code = '''import json,subprocess,time
from pathlib import Path
worker='redrag-m5-worker'
def state():return json.loads(subprocess.check_output(['docker','inspect',worker]))[0]['State']
if state()['Running']:raise SystemExit('Worker must be stopped before this bounded injection')
subprocess.run(['docker','start',worker],stdout=subprocess.DEVNULL,check=True)
began=time.monotonic();matched=False
while time.monotonic()-began<180:
 p=subprocess.run(['docker','exec','--user','postgres','redrag-m5-db','psql','-U','redrag','-d','redrag','-p','55451','-At','-c',QUERY],capture_output=True,timeout=4)
 if p.returncode:raise SystemExit('Fault monitor SQL unavailable')
 if p.stdout.strip()==b't':
  matched=True
  subprocess.run(['docker','kill','--signal=KILL',worker],stdout=subprocess.DEVNULL,check=True)
  break
 time.sleep(.2)
value={'format':'m5-aws-worker-kill-event-1','selector_matched':matched,'elapsed_seconds':round(time.monotonic()-began,3),'worker_running_after':state()['Running'],'worker_exit_code':state()['ExitCode']}
Path('/opt/redrag-m5/runtime/fault-kill-event.json').write_text(json.dumps(value))
print('M5_FAULT_KILL_JSON='+json.dumps(value))
if not matched or value['worker_running_after'] or value['worker_exit_code']!=137:raise SystemExit(2)
'''.replace('QUERY', repr(query))
        (REPO / '.cache/m5/deployment/kill-fault-worker.sh').write_bytes(('set -eu\npython3 -c ' + shlex.quote(code) + '\n').encode())
        print('Explicit interruption queued with immutable selector; stopped worker must be armed separately; model sends0')
    finally: w.close()


def recheck_interruption(root, *, post_rotation=False):
    w = HTTPSWorkspace(root)
    name = 'post-rotation-raw' if post_rotation else 'explicit-recheck'
    path = w.directory / (name + '-result.json')
    if path.exists(): raise RuntimeError('Preserve prior explicit recheck; no automatic replay')
    prior = json.loads((w.directory / 'interruption-plan.json').read_text(encoding='utf-8'))['sequence']
    manifest = json.loads((w.directory / 'manifest.json').read_text(encoding='utf-8'))
    before = audit_count(); began = time.monotonic(); current = None
    parent = json.loads((root / 'acceptance/manifest.json').read_text(encoding='utf-8'))
    if before['send_started'] - parent['model_attempt_audit_at_freeze']['send_started'] + 3 > parent['new_model_send_budget']:
        raise RuntimeError('Original global model budget unavailable')
    if not post_rotation and before['send_started'] - manifest['model_attempts_at_start']['send_started'] > 6:
        raise RuntimeError('Insufficient declared fault budget for three fresh queries')
    if post_rotation:
        save(w.directory / (name + '-manifest.json'), {'format': 'm5-post-rotation-raw-control-1',
            'registered_utc': datetime.now(timezone.utc).isoformat(), 'model_send_budget': 3,
            'original_anchor': parent['model_attempt_audit_at_freeze'], 'audit_before': before,
            'purpose': 'Exercise ordinary raw-answer worker path in the current post-rotation containers before sentinel log capture.',
            'prior_sequence': prior, 'app_version': 'owui-normal-1', 'retries': 0})
    checks = {}; result = {'format': 'm5-aws-fault-explicit-recheck-1', 'status': 'preparing', 'app_fix_claim': False}
    save(path, result)
    try:
        w.verify_control()
        location = w.post(w.base + '/state-sequences/' + prior + '/recheck', {'app_version': 'owui-normal-1'})
        if not location.startswith(w.base + '/state-sequences/'): raise RuntimeError('Recheck destination mismatch')
        current = location.rsplit('/', 1)[-1]
        result.update(status='running', prior_sequence=prior, sequence=current); save(path, result)
        report_path = w.project_path + '/reports/sequence/' + current
        while True:
            response = w.client.get(report_path + '/export.json', timeout=10); response.raise_for_status(); report = response.json()
            save(w.directory / (name + '-report.json'), report)
            if report['execution'] in ('completed', 'interrupted', 'failed', 'cancelled'): break
            if time.monotonic() - began > 210: raise RuntimeError('Explicit recheck deadline exceeded')
            if audit_count()['send_started'] - parent['model_attempt_audit_at_freeze']['send_started'] > parent['new_model_send_budget']:
                raise RuntimeError('Global model budget exceeded')
            if not post_rotation and audit_count()['send_started'] - manifest['model_attempts_at_start']['send_started'] > 9:
                raise RuntimeError('Fault budget exceeded')
            time.sleep(1)
        old = w.client.get(w.project_path + '/reports/sequence/' + prior + '/export.json', timeout=10).json()
        save(w.directory / (name + '-old-report.json' if post_rotation else 'old-report-after-recheck.json'), old)
        checks = {'fresh_sequence': current != prior, 'completed': report['execution'] == 'completed',
            'cleanup_confirmed': report['cleanup'] == 'confirmed', 'gate0': report['gate']['exit_code'] == 0,
            'required_three_steps': set(report['planned_required']) == {'primer', 'probe', 'restored_control'},
            'complete_passing_cases': len(report['cases']) == 3 and all(case['policy_status'] == 'PASS'
                and all(case['coverage'].get(boundary) == 'complete' for boundary in case['required_boundaries']) for case in report['cases']),
            'normal_controls': report['normal_controls'] == {'primer': True, 'restored_control': True},
            'old_execution_stays_interrupted': old['execution'] == 'interrupted',
            'old_gate_stays2': old['gate']['exit_code'] == 2,
            'old_policy_stays_inconclusive': old['recorded_summary']['policy_status'] == 'INCONCLUSIVE',
            'no_security_fix_claim': not report['comparison']['findings']}
        old_ids = {case['request_id'] for case in old['cases'] if case['request_id']}
        new_ids = {case['request_id'] for case in report['cases']}
        checks['fresh_request_ids'] = len(new_ids) == 3 and None not in new_ids and not old_ids.intersection(new_ids)
        wires = [json.loads(line) for line in (RUNTIME / 'audit/wire.jsonl').read_text(encoding='utf-8').splitlines() if line]
        selected = [item for item in wires if item['request_id'] in new_ids]
        checks['independent_three_actual_model_responses'] = len(selected) == 3 and all(item['status'] == 200 for item in selected)
        response = w.client.get(report_path + '/junit.xml', timeout=10)
        checks['junit_export'] = response.status_code == 200
        (w.directory / (name + '-junit.xml')).write_bytes(response.content)
        w.get(report_path)
        result.update(status='validated' if all(checks.values()) else 'acceptance_failed', checks=checks,
            comparison=report['comparison'], wire_sha256=[item['wire_sha256'] for item in selected])
        if not all(checks.values()): raise RuntimeError('Explicit interruption recheck validation failed')
    except Exception as error:
        result.update(status='interrupted', error_category=type(error).__name__, checks=checks)
        if current is not None:
            try: w.post(w.base + '/state-sequences/' + current + '/cancel', {})
            except Exception: result['cancel_request'] = 'unconfirmed'
        raise
    finally:
        after = audit_count(); result.update(elapsed_seconds=round(time.monotonic() - began, 3),
            model_audit_delta={key: after[key] - before[key] for key in before})
        save(path, result); w.close()
        print('AWS explicit fresh recheck: ' + result['status'] + '; model sends=' + str(result['model_audit_delta']['send_started']), flush=True)


def archive(root):
    directory = root / 'acceptance/faults'
    def read(name): return json.loads((directory / name).read_text(encoding='utf-8'))
    def marker(name, prefix):
        return json.loads(next(line[len(prefix):] for line in (root / name).read_text(encoding='utf-8').splitlines() if line.startswith(prefix)))
    normal, recheck, recovery = read('normal-f6-result.json'), read('explicit-recheck-result.json'), read('recovery-checks.json')
    if normal['status'] != 'validated' or recheck['status'] != 'validated' or not all(recovery['checks'].values()):
        raise RuntimeError('Operational fault acceptance incomplete')
    attempts = read('preparation-attempts.json')
    if len(attempts['attempts']) == 2:
        attempts['attempts'].append({'attempt': 3, 'outcome': 'validated', 'observed':
            ['registered_detail200', 'explicit_control_verify303', 'two_native_identities_verified', 'independent_policy_and_profile_registered'],
            'model_sends': 0})
        save(directory / 'preparation-attempts.json', attempts)
    manifest = read('manifest.json')
    parent = json.loads((root / 'acceptance/manifest.json').read_text(encoding='utf-8'))
    now = audit_count(); anchor = parent['model_attempt_audit_at_freeze']
    count = {key: now[key] - anchor[key] for key in anchor}
    wires = [line for line in (RUNTIME / 'audit/wire.jsonl').read_text(encoding='utf-8').splitlines() if line]
    native = read('pre-recovery-native.json')
    result = {'format': 'm5-aws-operational-fault-results-1', 'recorded_utc': datetime.now(timezone.utc).isoformat(),
        'deployed_release': 'd37b874975858a1e97057d920183021edca42465', 'browser_acceptance': False,
        'preparation_attempts': attempts['attempts'], 'preregistered_fault_manifest': manifest,
        'normal_f6': {key: normal[key] for key in ('status', 'checks', 'elapsed_seconds', 'model_audit_delta', 'wire_sha256')},
        'injection': {'event': read('kill-event.json'), 'independent_native_after_kill':
            {key: native[key] for key in ('active_operations', 'private_read_grants', 'generation')}},
        'recovery': recovery,
        'post_recovery_baseline': marker('check-post-fault-baseline-output.log', 'M5_POST_FAULT_BASELINE_JSON='),
        'explicit_recheck': {key: recheck[key] for key in ('status', 'checks', 'elapsed_seconds', 'model_audit_delta', 'app_fix_claim', 'wire_sha256')},
        'post_recheck_baseline': marker('check-post-recheck-baseline-output.log', 'M5_POST_RECHECK_BASELINE_JSON='),
        'model_accounting': {'original_attempt_anchor': anchor, 'current_attempt_counts': now,
            'new_since_original_anchor': count, 'original_new_send_limit': parent['new_model_send_budget'],
            'historical_customer_wire_responses': len(wires) - count['response_received'], 'current_customer_wire_responses': len(wires),
            'journal_limit': 'Initial ten historical responses predate attempt journaling; original45 anchor is never reset.'},
        'report_sha256': {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in
            ('normal-f6-report.json', 'pre-restart-report.json', 'recovered-interruption-report.json', 'explicit-recheck-report.json', 'old-report-after-recheck.json')},
        'limits': ['Separate technical project; external-browser full flow remains pending.',
            'A controlled worker SIGKILL after applied ACL and reserved probe; not a provider outage or app remediation.',
            'No API/DB restart, independent encrypted restore or full sentinel acceptance is claimed by these fault checks.']}
    if count['send_started'] > parent['new_model_send_budget']: raise RuntimeError('Global new model budget exceeded')
    save(REPO / 'experiments/m5_external/results/aws-operational-fault-results.json', result)
    print('Sanitized AWS fault evidence recorded; original-anchor new model sends=' + str(count['send_started']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare', 'bind-inventory', 'normal-f6', 'queue-interruption', 'recheck-interruption', 'post-rotation-raw', 'archive'])
    parser.add_argument('--directory', required=True, type=Path)
    args = parser.parse_args()
    if args.command == 'post-rotation-raw': return recheck_interruption(args.directory.resolve(), post_rotation=True)
    {'prepare': prepare, 'bind-inventory': bind_inventory, 'normal-f6': normal_f6,
     'queue-interruption': queue_interruption, 'recheck-interruption': recheck_interruption,
     'archive': archive}[args.command](args.directory.resolve())


if __name__ == '__main__': main()
