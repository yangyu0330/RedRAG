"""File-bound preparation and ordinary HTTPS client for the AWS acceptance run.

This does not operate the browser or read its session. The separate outsider
account uses its protected local password file for project isolation checks.
No credential, cookie, upstream response body or private AWS ID is printed.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

import httpx

from experiments.m5_external.install import RUNTIME


REPO = Path(__file__).resolve().parents[2]
INGRESS_CHECKS = (
    'unauthenticated_project_redirects_to_login', 'initial_fresh_login',
    'received_cookie_jar_host_only_secure', 'own_project_authenticated',
    'hsts_and_csp', 'credential_cookie_not_in_html',
    'proxy_overwrites_untrusted_ingress_headers', 'foreign_origin_post_denied',
    'denied_logout_preserves_session', 'missing_origin_post_denied',
    'unmatched_host_404_without_workspace', 'browser_cookie_not_a_ci_credential',
    'explicit_logout_completed', 'server_cookie_removed_from_jar',
    'revoked_session_replay_denied', 'fresh_login_cookie_host_only',
    'fresh_session_retains_owned_project', 'no_model_sends',
)


def save(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    path.chmod(0o600)


def origin(root):
    ledger = json.loads((root / 'ledger.json').read_text(encoding='utf-8'))
    return 'https://' + ledger['observed_instance']['public_ip']


def audit_count():
    rows = [json.loads(line) for line in (RUNTIME / 'audit/model-attempts.jsonl').read_text(encoding='utf-8').splitlines() if line]
    return {status: sum(row['status'] == status for row in rows)
            for status in ('send_started', 'response_received', 'response_unconfirmed')}


def preregister(root):
    target = root / 'acceptance'
    target.mkdir(exist_ok=False)
    files = {}
    for name in ('profile.json', 'execution.json', 'config.json', 'corpus.json'):
        body = (RUNTIME / name).read_bytes()
        (target / name).write_bytes(body)
        files[name] = hashlib.sha256(body).hexdigest()
    manifest = {
        'format': 'm5-aws-acceptance-manifest-1',
        'frozen_utc': datetime.now(timezone.utc).isoformat(),
        'origin': origin(root),
        'deployed_release': 'd37b874975858a1e97057d920183021edca42465',
        'source_snapshots_sha256': files,
        'model_attempt_audit_at_freeze': audit_count(),
        'new_model_send_budget': 60,
        'variants': ['normal', 'defect', 'fixed'],
        'cases': ['F1-allowed-restricted-pair', 'F2-retired-model-input', 'F6-fresh-grant-revoke-restore'],
        'cohort_repeats': 1,
        'fixed_inputs': ['native accounts', 'documents and vector rows', 'independent policy',
                         'question', 'model/retrieval parameters', 'observation profile'],
        'allowed_change': 'native lab ACL patch and explicit app-version history only',
        'additional_model_cases': ['HTTPS CI F6', 'interrupted worker and bounded recovery',
                                   'post-independent-restore normal control'],
        'zero_model_cases': ['two-project isolation', 'nonce/replay and wrong binding',
                             'unknown identity/document', 'sentinel handling',
                             'service restart and retained reports', 'encrypted backup restore'],
        'bindings': 'New browser-created project/target IDs are bound before its first RAG request; snapshots are retained.',
        'stop': 'All failed/interrupted attempts count; stop on unconfirmed external state or budget/deadline.',
        'scope': 'Operator technical acceptance, not an independent external human usability study.',
    }
    save(target / 'manifest.json', manifest)
    public = REPO / 'experiments/m5_external/results/aws-acceptance-manifest.json'
    if public.exists():
        raise RuntimeError('Acceptance manifest already exists; preserve it')
    save(public, manifest)
    print('AWS acceptance inputs frozen; additional model sends: 0')


def initial_proof(root):
    ledger = json.loads((root / 'ledger.json').read_text(encoding='utf-8'))
    guard = (root / 'first_guard_check-output.log').read_text(encoding='utf-8')
    deploy = (root / 'start-services-resume-output.log').read_text(encoding='utf-8')
    def marker(body, prefix):
        return json.loads(next(line[len(prefix):] for line in body.splitlines() if line.startswith(prefix)))
    deployed = marker(deploy, 'M5_DEPLOY_JSON=')
    if deployed['release_label'] != 'd37b874975858a1e97057d920183021edca42465':
        raise RuntimeError('Deployment source label mismatch')
    proof = {
        'format': 'm5-aws-initial-deployment-1',
        'recorded_utc': datetime.now(timezone.utc).isoformat(),
        'origin': origin(root),
        'resource_creation_started_utc': datetime.fromtimestamp(ledger['started_unix'], timezone.utc).isoformat(),
        'absolute_termination_deadline_utc': datetime.fromtimestamp(ledger['deadline_unix'], timezone.utc).isoformat(),
        'approved': {'hours_max': 8, 'gross_usd_max': 1, 'cash_reserve_krw_max': 1000, 'credits_first': True,
                     'deadline_disposition': 'terminate trial VM and delete its EBS regardless of backup success'},
        'resources': {'region': 'us-east-1', 'instances': 1, 'instance_type': 't4g.small',
                      'encrypted_gp3_gib': 12, 'public_ipv4': 1, 'elastic_ip': 0, 'iam_instance_role': False},
        'first_boot': marker(guard, 'M5_GUARD_JSON='),
        'deployment': deployed,
        'source_archive_sha256': hashlib.sha256((REPO / '.cache/m5/deployment/source-d37b874.tar').read_bytes()).hexdigest(),
        'https': json.loads((root / 'https-initial-checks.json').read_text(encoding='utf-8')),
        'main_ci': {'sha': deployed['release_label'], 'run': 46584035077, 'job': 142425409470,
                    'tests': 336, 'seconds': 167.789, 'skipped': 0, 'conclusion': 'success'},
        'separate_https_outsider': json.loads((root / 'acceptance/outsider-checks.json').read_text(encoding='utf-8')),
        'additional_model_sends_at_this_checkpoint': 0,
        'pending': ['browser-created project full flow', 'AWS-path RAG normal/defect/fixed',
                    'cross-project/replay/sentinel cases', 'restart/interruption/redeployment',
                    'independent encrypted backup restore', 'final resource cleanup and final main CI'],
        'billing': 'Gross estimate USD0.35 at the eight-hour ceiling; final credit/tax/cash settlement is delayed and unconfirmed.',
    }
    save(REPO / 'experiments/m5_external/results/aws-initial-deployment.json', proof)
    print('Sanitized actual AWS deployment checkpoint recorded; acceptance remains incomplete')


def outsider(root):
    state_path = root / 'acceptance/outsider.json'
    url = origin(root)
    with httpx.Client(base_url=url, trust_env=False, verify=True, follow_redirects=False, timeout=20) as client:
        if state_path.exists():
            state = json.loads(state_path.read_text(encoding='utf-8'))
            response = client.post('/login', data={'username': 'm5-outsider',
                                   'password': (root / 'outsider-password.txt').read_text(encoding='ascii')},
                                   headers={'Origin': url})
            if response.status_code != 303 or response.headers.get('location') != '/':
                raise RuntimeError('Fresh outsider login unconfirmed')
            response = client.get(state['project_path'])
            if response.status_code != 200:
                raise RuntimeError('Saved outsider project unavailable')
            state['cookies'] = dict(client.cookies)
            save(state_path, state)
            print('Separate HTTPS outsider project remains accessible to its owner')
            return
        password = (root / 'outsider-password.txt').read_text(encoding='ascii')
        response = client.post('/login', data={'username': 'm5-outsider', 'password': password}, headers={'Origin': url})
        if response.status_code != 303 or response.headers.get('location') != '/':
            raise RuntimeError('Outsider login unconfirmed')
        cookie = response.headers.get('set-cookie', '').lower()
        checks = {name: name in cookie for name in ('__host-redrag', 'secure', 'httponly', 'samesite=strict', 'path=/')}
        response = client.post('/projects', data={'name': 'M5 AWS isolation control'}, headers={'Origin': url})
        path = response.headers.get('location', '')
        if response.status_code != 303 or re.fullmatch(r'/projects/[a-zA-Z0-9_-]+', path) is None:
            raise RuntimeError('Outsider project creation unconfirmed')
        if client.get(path).status_code != 200:
            raise RuntimeError('Outsider project readback unconfirmed')
        checks['own_project_readback'] = True
        save(state_path, {'format': 'm5-aws-outsider-1', 'cookies': dict(client.cookies), 'project_path': path})
        save(root / 'acceptance/outsider-checks.json', checks)
        if not all(checks.values()):
            raise RuntimeError('Outsider HTTPS cookie check failed')
        print('Separate HTTPS outsider project created; cookie controls and readback passed; model sends: 0')


def ingress(root):
    """Actual HTTPS ingress/session negatives; independent of owner browser."""
    before = after = None
    state_path = root / 'acceptance/outsider.json'
    state = json.loads(state_path.read_text(encoding='utf-8'))
    url = origin(root)
    checks, statuses = dict.fromkeys(INGRESS_CHECKS), {}
    attempts_path = REPO / 'experiments/m5_external/results/aws-ingress-attempts.json'
    attempts = json.loads(attempts_path.read_text(encoding='utf-8'))
    number = len(attempts['attempts']) + 1
    error = None
    sentinel = 'redrag-m5-header-sentinel-not-a-secret'
    try:
        before = audit_count()
        with httpx.Client(base_url=url, trust_env=False, verify=True, follow_redirects=False, timeout=20) as client:
            def request(label, method, path, **kwargs):
                response = client.request(method, path, **kwargs)
                statuses[label] = response.status_code
                return response
            response = request('unauthenticated_project', 'GET', state['project_path'])
            checks['unauthenticated_project_redirects_to_login'] = response.status_code == 303 and response.headers.get('location') == '/login'
            # A fresh server cookie preserves secure/host-only attributes. A
            # dict update would instead introduce an unscoped domain='' cookie.
            password = (root / 'outsider-password.txt').read_text(encoding='ascii')
            response = request('initial_fresh_login', 'POST', '/login', data={'username': 'm5-outsider', 'password': password}, headers={'Origin': url})
            checks['initial_fresh_login'] = response.status_code == 303 and response.headers.get('location') == '/'
            if not checks['initial_fresh_login']: raise RuntimeError('Fresh outsider login unavailable')
            current = dict(client.cookies)
            received = list(client.cookies.jar)
            from urllib.parse import urlsplit
            initial_header = response.headers.get('set-cookie', '')
            checks['received_cookie_jar_host_only_secure'] = (len(received) == 1
                and received[0].name == '__Host-redrag_session' and received[0].domain == urlsplit(url).hostname
                and received[0].secure and not received[0].domain_specified and received[0].path == '/'
                and all(value in initial_header for value in ('HttpOnly', 'Secure', 'SameSite=strict', 'Path=/'))
                and 'domain=' not in initial_header.lower())
            response = request('own_project', 'GET', state['project_path'])
            checks['own_project_authenticated'] = response.status_code == 200
            checks['hsts_and_csp'] = response.headers.get('strict-transport-security') == 'max-age=86400' and bool(response.headers.get('content-security-policy'))
            checks['credential_cookie_not_in_html'] = all(value not in response.text for value in [*current.values(), password])
            response = request('untrusted_proxy_headers', 'GET', '/login', headers={'Forwarded': 'for=' + sentinel + ';proto=http',
                               'X-Forwarded-Host': 'evil.invalid', 'X-Forwarded-Proto': 'http'})
            checks['proxy_overwrites_untrusted_ingress_headers'] = response.status_code == 200 and sentinel not in response.text
            response = request('foreign_origin_logout', 'POST', '/logout', headers={'Origin': 'https://evil.invalid'})
            checks['foreign_origin_post_denied'] = response.status_code == 403
            checks['denied_logout_preserves_session'] = request('after_denied_logout', 'GET', state['project_path']).status_code == 200
            response = request('missing_origin_project', 'POST', '/projects', data={'name': 'must-not-be-created'})
            checks['missing_origin_post_denied'] = response.status_code == 403
            response = request('unmatched_host', 'GET', '/login', headers={'Host': 'evil.invalid'})
            checks['unmatched_host_404_without_workspace'] = response.status_code == 404 and '프로젝트' not in response.text
            response = request('ci_with_browser_cookie', 'GET', '/v1/ci/projects/missing/sequence/missing/report')
            checks['browser_cookie_not_a_ci_credential'] = response.status_code == 401
            old_cookie = '; '.join(name + '=' + value for name, value in current.items())
            response = request('explicit_logout', 'POST', '/logout', headers={'Origin': url})
            checks['explicit_logout_completed'] = response.status_code == 303 and response.headers.get('location') == '/login'
            checks['server_cookie_removed_from_jar'] = not list(client.cookies.jar)
            response = request('revoked_session_replay', 'GET', state['project_path'], headers={'Cookie': old_cookie})
            checks['revoked_session_replay_denied'] = response.status_code == 303 and response.headers.get('location') == '/login'
            response = request('final_fresh_login', 'POST', '/login', data={'username': 'm5-outsider', 'password': password}, headers={'Origin': url})
            cookie = response.headers.get('set-cookie', '')
            checks['fresh_login_cookie_host_only'] = (response.status_code == 303
                and all(value in cookie for value in ('__Host-redrag_session=', 'HttpOnly', 'Secure', 'SameSite=strict', 'Path=/'))
                and 'domain=' not in cookie.lower())
            checks['fresh_session_retains_owned_project'] = request('fresh_session_project', 'GET', state['project_path']).status_code == 200
            state['cookies'] = dict(client.cookies)
            save(state_path, state)
    except Exception as exc:
        error = type(exc).__name__
    finally:
        try: after = audit_count()
        except Exception: error = 'ModelAuditUnavailable'
        if before is not None and after is not None:
            checks['no_model_sends'] = after == before
        else: error = error or 'ModelAuditUnavailable'
    delta = {key: after[key] - before[key] for key in before} if before is not None and after is not None else None
    result = {'format': 'm5-aws-ingress-session-checks-1', 'recorded_utc': datetime.now(timezone.utc).isoformat(),
              'attempt': number, 'checks': checks, 'http_statuses': statuses,
              'passed': sum(value is True for value in checks.values()), 'total': len(INGRESS_CHECKS),
              'completed': sum(value is not None for value in checks.values()), 'error_category': error,
              'outcome': 'harness_error' if error else 'passed' if all(value is True for value in checks.values()) else 'checks_failed',
              'source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'model_audit_delta': delta,
              'additional_model_sends': delta['send_started'] if delta is not None else None,
              'limits': 'General HTTPS/CSRF/session negatives only; cross-project source/nonce, worker/API body sentinel and restore remain separate.'}
    save(root / ('acceptance/ingress-attempt' + str(number).zfill(2) + '.json'), result)
    attempts['attempts'].append(result)
    save(attempts_path, attempts)
    save(REPO / 'experiments/m5_external/results/aws-ingress-session-checks.json', result)
    print('Actual AWS HTTPS ingress/session checks: ' + str(result['passed']) + '/' + str(result['total']))
    if error or not all(value is True for value in checks.values()): raise RuntimeError('AWS ingress/session check failed; preserve all results') from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['preregister', 'outsider', 'initial-proof', 'ingress'])
    parser.add_argument('--directory', required=True, type=Path)
    args = parser.parse_args()
    if args.command == 'preregister': preregister(args.directory.resolve())
    elif args.command == 'outsider': outsider(args.directory.resolve())
    elif args.command == 'initial-proof': initial_proof(args.directory.resolve())
    else: ingress(args.directory.resolve())


if __name__ == '__main__': main()
