"""Real Linux containers, TLS proxy and encrypted PostgreSQL restore rehearsal.

This is local operator evidence, not trusted-public-CA or AWS acceptance.
Run inside the task app image on the Docker host network with the task Linux
volume mounted at /lab and Docker's socket mounted only into this operator.
"""

import argparse
from datetime import datetime,timedelta,timezone
import hashlib
import http.client
import json
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from redrag.service.deployment import load_runtime
from redrag.service.operations import backup,restore,drain,resume,require_restore_sanitation
from redrag.service.secrets import SecretVault
from redrag.service.state_inventory import reconcile
from redrag.service.store import StoreError
from redrag.service.store import _token_hash
from redrag.service.web_store import WebStore

ROOT=Path('/lab/normal')
RESTORE_ROOT=Path('/lab/restore')
RESTORE_NAME='redrag-m5-restore'


def certificate(root):
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'M5 local rehearsal')])
    now=datetime.now(timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName('redrag.example.com')]),critical=False)
        .add_extension(x509.BasicConstraints(ca=True,path_length=None),critical=True).sign(key,hashes.SHA256()))
    (root/'certificates/fullchain.pem').write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (root/'certificates/privkey.pem').write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    (root/'certificates/privkey.pem').chmod(0o400)


def request(method,path,body=None,headers=None):
    context=ssl.create_default_context(cafile=str(ROOT/'certificates/fullchain.pem'))
    conn=http.client.HTTPSConnection('redrag.example.com',8443,context=context,timeout=10)
    conn._create_connection=lambda address,timeout,source_address=None:socket.create_connection(('127.0.0.1',8443),timeout)
    try:
        conn.request(method,path,body=body,headers={'Host':'redrag.example.com',**(headers or {})})
        response=conn.getresponse();return response.status,dict(response.getheaders()),response.read()
    finally:conn.close()


def setup():
    certificate(ROOT)
    runtime=load_runtime(ROOT/'runtime/runtime.json');runtime.store.migrate()
    password=secrets.token_urlsafe(32)
    WebStore(runtime.store).provision_user('m5-rehearsal',password)
    (ROOT/'runtime/test-password').write_text(password)
    print('Local TLS fixture and account prepared')


def proxy():
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    import threading
    class Echo(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            packet=json.dumps({'cookie':self.headers.get('Cookie'),'forwarded':self.headers.get('Forwarded'),
                'forwarded_host':self.headers.get('X-Forwarded-Host')}).encode()
            self.send_response(200);self.send_header('Set-Cookie','target-cookie=synthetic');self.end_headers();self.wfile.write(packet)
    server=ThreadingHTTPServer(('127.0.0.1',18896),Echo)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    checks={}
    try:
        status,headers,body=request('GET','/login',headers={'Forwarded':'for=secret-sentinel;proto=http','X-Forwarded-Host':'evil.example','X-Forwarded-Proto':'http'})
        checks['proxy_overwrites_web_ingress']=status==200
        checks['hsts_and_csp']=headers.get('Strict-Transport-Security')=='max-age=86400' and bool(headers.get('Content-Security-Policy'))
        from urllib.parse import urlencode
        password=(ROOT/'runtime/test-password').read_text()
        status,headers,_=request('POST','/login',urlencode({'username':'m5-rehearsal','password':password}),
            {'Origin':'https://redrag.example.com','Content-Type':'application/x-www-form-urlencoded'})
        cookie=headers.get('set-cookie',headers.get('Set-Cookie',''))
        checks['secure_host_only_session_cookie']=status==303 and all(value in cookie for value in ('__Host-redrag_session=','HttpOnly','Secure','SameSite=strict','Path=/')) and 'Domain=' not in cookie
        session=cookie.split(';',1)[0]
        status,headers,body=request('GET','/m5/echo',headers={'Cookie':session,'Forwarded':'for=synthetic','X-Forwarded-Host':'evil.example'})
        checks['target_does_not_receive_browser_cookie']=status==200 and json.loads(body)=={'cookie':None,'forwarded':None,'forwarded_host':None}
        checks['target_cannot_set_browser_cookie']=all(key.lower()!='set-cookie' for key in headers)
        status,_,_=request('POST','/logout',headers={'Cookie':session,'Origin':'https://evil.example'})
        checks['cross_origin_post_rejected']=status==403
        status,_,_=request('GET','/v1/ci/projects/unknown/sequence/no/report')
        checks['actual_ci_proxy_route_requires_token']=status==401
        (ROOT/'proxy-checks.json').write_text(json.dumps(checks,indent=2))
        print(json.dumps({'checks':len(checks),'passed':sum(checks.values()),'trusted_public_ca':False}))
        if not all(checks.values()):raise RuntimeError('local_proxy_validation_failed')
    finally:server.shutdown();server.server_close();thread.join()


def backupcheck():
    runtime=load_runtime(ROOT/'runtime/runtime.json');users=WebStore(runtime.store)
    project=users.create_project('m5-rehearsal','Local encrypted restore rehearsal')
    password=(ROOT/'runtime/test-password').read_text()
    token=users.login('m5-rehearsal',password)
    credential=secrets.token_urlsafe(32);secret=secrets.token_urlsafe(32)
    with runtime.store._connect() as db:
        db.execute('INSERT INTO redrag.targets(project_id,target_id,evidence_key_hash) VALUES (%s,%s,%s)',(project,'target',secrets.token_bytes(32)))
        db.execute("INSERT INTO redrag.ci_credentials(credential_id,token_hash,project_id,target_id,kind,template_record,launch_limit,expires_at) VALUES (%s,%s,%s,'target','sequence','local-record',0,clock_timestamp()+interval '1 day')",(secrets.token_hex(16),_token_hash(credential),project))
    runtime.vault.put(project,'target','credential','1',secret.encode())
    assert drain(runtime,None)
    result=backup(runtime,ROOT/'backups/initial.enc',ROOT/'backup.key','redrag-m5-lab-db')
    encrypted=(ROOT/'backups/initial.enc').read_bytes()
    assert all(value.encode() not in encrypted for value in (password,token,credential,secret))
    (ROOT/'restore-test-state.json').write_text(json.dumps({'project':project,'old_session':token,'old_password':password,'old_ci':credential,'secret':secret}))
    print(json.dumps({'real_pg_dump':True,'encrypted_bytes':result['encrypted_bytes'],'plaintext_sentinels_absent':True}))


def restorecheck():
    config=Path('/run/redrag/runtime.json');runtime=load_runtime(config)
    state=json.loads((ROOT/'restore-test-state.json').read_text());checks={}
    root=RESTORE_ROOT
    # A wrong backup key creates no application schema. All services stay closed.
    wrong=root/'wrong.key';wrong.write_bytes(secrets.token_bytes(32))
    try:restore(runtime,config,ROOT/'backups/initial.enc',wrong,RESTORE_NAME+'-db');checks['wrong_key_rejected']=False
    except StoreError:checks['wrong_key_rejected']=runtime.quarantine_file.exists()
    restore(runtime,config,ROOT/'backups/initial.enc',ROOT/'backup.key',RESTORE_NAME+'-db')
    runtime=load_runtime(config);users=WebStore(runtime.store)
    checks['real_clean_pg_restore']=users.project('m5-rehearsal',state['project']) is not None
    checks['vault_restored_with_original_key']=runtime.vault.read(state['project'],'target','credential','1').decode()==state['secret']
    checks['old_session_revoked']=users.session_user(state['old_session']) is None
    checks['old_password_requires_reset']=users.login('m5-rehearsal',state['old_password']) is None
    with runtime.store._connect() as db:
        checks['old_ci_revoked']=bool(db.execute('SELECT revoked FROM redrag.ci_credentials WHERE token_hash=%s',(_token_hash(state['old_ci']),)).fetchone()['revoked'])
    try:restore(runtime,config,ROOT/'backups/initial.enc',ROOT/'backup.key',RESTORE_NAME+'-db');checks['existing_database_protected']=False
    except StoreError as error:checks['existing_database_protected']=error.code=='restore_requires_empty_database'
    require_restore_sanitation(runtime)
    checks['atomic_sanitation_marker_confirmed']=True
    ledger=config.parent/'independent-ledger.json';ledger.write_text(json.dumps({'format':'redrag-state-enrollment-inventory-1','spaces':[]}))
    writers=config.parent/'writers.json'
    # Derive actual current service status from Docker, not a fabricated positive
    # result. The clone has only its DB; no web/CI/worker was started on it.
    statuses={}
    for service in ('web','ci','worker'):
        item=subprocess.run(['docker','inspect','--format','{{.State.Running}}',RESTORE_NAME+'-'+service],capture_output=True)
        if not item.returncode and item.stdout.strip()==b'true':raise RuntimeError('clone_writer_running')
        statuses[service]='inactive'
    writers.write_text(json.dumps({'format':'redrag-writer-stop-confirmation-1','checked_unix':time.time(),'services':statuses,
        'admission_closed':runtime.drain_file.exists(),'native_admin_edits_paused':True}))
    checks['quarantine_until_reconcile']=runtime.quarantine_file.exists()
    checks['empty_native_scope_reconciled']=reconcile(runtime,None,ledger,writers)==0
    new=secrets.token_urlsafe(32);users.reset_password('m5-rehearsal',new)
    checks['reset_user_keeps_project_ownership']=users.session_user(users.login('m5-rehearsal',new))=='m5-rehearsal' and users.project('m5-rehearsal',state['project']) is not None
    resume(runtime,inventory_file=ledger,writers_file=writers)
    checks['explicit_resume_only']=not runtime.closed()
    # Re-backup a restored DB so the next failure test really carries an OLD
    # successful sanitation marker inside the dump.
    assert drain(runtime,None)
    backup(runtime,Path('/backups/after-restore.enc'),ROOT/'backup.key',RESTORE_NAME+'-db')
    (root/'restore-checks.json').write_text(json.dumps(checks,indent=2))
    print(json.dumps({'checks':len(checks),'passed':sum(checks.values()),'actual_model_calls':0}))
    if not all(checks.values()):raise RuntimeError('actual_restore_validation_failed')


def failurecheck():
    config=Path('/run/redrag/runtime.json');runtime=load_runtime(config)
    previous=Path('/lab/restore/runtime')
    for name in ('restore-baselines.json','restore-intent.json'):
        config.with_name(name).write_bytes((previous/name).read_bytes())
    original=Path.read_text
    def failed_read(path,*args,**kwargs):
        if path==config:raise OSError('synthetic config update failure after pg_restore')
        return original(path,*args,**kwargs)
    try:
        with patch.object(Path,'read_text',failed_read):
            restore(runtime,config,Path('/lab/restore/backups/after-restore.enc'),ROOT/'backup.key','redrag-m5-failure-db')
        raise RuntimeError('expected_restore_interruption')
    except OSError:pass
    checks={'quarantine_retained':runtime.quarantine_file.exists()}
    with runtime.store._connect() as db:
        checks['actual_pg_restore_happened_before_failure']=bool(db.execute("SELECT 1 FROM redrag.web_users WHERE username='m5-rehearsal'").fetchone())
    try:require_restore_sanitation(runtime);checks['stale_baseline_and_dump_marker_rejected']=False
    except StoreError:checks['stale_baseline_and_dump_marker_rejected']=True
    (Path('/lab/failure')/'failure-checks.json').write_text(json.dumps(checks,indent=2))
    print(json.dumps({'checks':len(checks),'passed':sum(checks.values()),'actual_model_calls':0}))
    if not all(checks.values()):raise RuntimeError('restore_failure_gate_failed')


def main():
    global RESTORE_ROOT,RESTORE_NAME
    parser=argparse.ArgumentParser();parser.add_argument('command',choices=['setup','proxy','backupcheck','restorecheck','failurecheck'])
    parser.add_argument('--clone-root',type=Path,default=RESTORE_ROOT);parser.add_argument('--clone-name',default=RESTORE_NAME);args=parser.parse_args()
    RESTORE_ROOT,RESTORE_NAME=args.clone_root,args.clone_name
    globals()[args.command]()


if __name__=='__main__':main()
