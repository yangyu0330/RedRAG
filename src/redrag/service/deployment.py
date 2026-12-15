"""Single-host public deployment entry points with file-only secret inputs."""

import argparse
from dataclasses import dataclass, field
import getpass
import json
from pathlib import Path
import threading
import signal
import warnings

from psycopg.conninfo import conninfo_to_dict
import uvicorn

from redrag.service.ingress import LoopbackProxy, WebIngress
from redrag.service.public_connections import PublicConnections
from redrag.service.public_worker import PublicDispatcher
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, StoreError
from redrag.service.web_store import WebStore


@dataclass(repr=False)
class Runtime:
    store: Store
    vault: SecretVault
    ingress: WebIngress | LoopbackProxy | None
    web_port: int
    ci_port: int
    drain_file: Path
    quarantine_file: Path
    loopback_ca: str | None = None

    def closed(self):return self.drain_file.exists() or self.quarantine_file.exists()


def _loopback_ca(raw):
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding
    try:
        cert = x509.load_pem_x509_certificate(raw)
        if cert.public_bytes(Encoding.PEM) != raw or not cert.extensions.get_extension_for_class(
                x509.BasicConstraints).value.ca:
            raise ValueError
        return raw.decode("ascii")
    except (ValueError, x509.ExtensionNotFound):
        raise StoreError('invalid_configuration') from None


def load_runtime(path):
    path=Path(path)
    raw=path.read_bytes()
    if len(raw)>16384:raise StoreError('invalid_configuration')
    config=json.loads(raw)
    if type(config) is not dict:raise StoreError('invalid_configuration')
    local=config.get('format')=='redrag-local-deployment-1'
    proxy=config.get('format')=='redrag-loopback-proxy-1'
    required={'format','web_port','ci_port','database_url_file','vault_keys','current_key'}
    if proxy:required.add('loopback_port')
    elif not local:required.add('public_origin')
    if set(config)!=required or not (local or proxy or config['format']=='redrag-deployment-1'):
        raise StoreError('invalid_configuration')
    for name in ('web_port','ci_port'):
        if type(config[name]) is not int or not 1024<=config[name]<=65535:raise StoreError('invalid_configuration')
    if config['web_port']==config['ci_port']:raise StoreError('invalid_configuration')
    def local_file(name,limit):
        value=Path(name)
        if not value.is_absolute():value=path.parent/value
        body=value.read_bytes()
        if len(body)>limit:raise StoreError('invalid_configuration')
        return body
    conninfo=local_file(config['database_url_file'],8192).decode('utf-8').strip()
    db=conninfo_to_dict(conninfo)
    if db.get('host')!='127.0.0.1' or db.get('hostaddr','127.0.0.1')!='127.0.0.1' or 'service' in db:
        raise StoreError('local_database_required')
    store=Store(conninfo)
    if type(config['vault_keys']) is not dict:raise StoreError('invalid_configuration')
    keys={revision:local_file(filename,32) for revision,filename in config['vault_keys'].items()}
    vault=SecretVault(store,keys,current_revision=config['current_key'])
    ca=None
    if proxy:
        ingress=LoopbackProxy(config['loopback_port'])
        ca=_loopback_ca(local_file('workspace-ca.pem',16384))
    else:
        ingress=None if local else WebIngress(config['public_origin'])
    return Runtime(store,vault,ingress,config['web_port'],config['ci_port'],path.parent/'draining',path.parent/'restore-quarantine',ca)


def web_application(runtime, connections, wheel=None):
    from redrag.service.web import create_web
    if runtime.ingress is None:
        if wheel is not None:
            raise StoreError("sdk_https_required")
        return create_web(runtime.store, port=runtime.web_port, public_connections=connections,
                          draining=runtime.closed)
    from redrag.service.web_linked import SetupBundle
    if wheel is None:
        candidates = list(Path("/app/sdk").glob("redrag-*-py3-none-any.whl"))
        if len(candidates) != 1:
            raise StoreError("sdk_wheel_required")
        wheel = candidates[0]
    ca = runtime.loopback_ca if type(runtime.ingress) is LoopbackProxy else None
    return create_web(runtime.store, port=runtime.web_port, ingress=runtime.ingress,
                      linked_bundle=SetupBundle(wheel, ca), draining=runtime.closed)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True,type=Path)
    parser.add_argument('command',choices=['migrate','serve-web','serve-ci','worker','add-user','reset-user','readiness','backup','restore','drain','resume','rewrap','reconcile',
        'register-observer','register-answer','register-state'])
    parser.add_argument('--username')
    parser.add_argument('--sdk-wheel', type=Path)
    for name in ('project','target','profile','key-file','backup-file','document','version','check','space','verifier-file','inventory-file','writers-file','password-file'):
        parser.add_argument('--'+name)
    parser.add_argument('--database-container',default='redrag-m5-db')
    args=parser.parse_args()
    try:
        runtime=load_runtime(args.config)
        if args.command!='restore':runtime.store.migrate()
        if runtime.quarantine_file.exists() and args.command in {'serve-web','serve-ci','worker','readiness'}:
            raise StoreError('restore_reconciliation_required')
        if args.command in {'serve-web','serve-ci','worker','readiness'}:
            from redrag.service.operations import require_restore_sanitation
            require_restore_sanitation(runtime)
        connections=PublicConnections(runtime.store,runtime.vault)
        if args.command=='migrate':print('Deployment schema ready')
        elif args.command in {'add-user','reset-user'}:
            if not args.username:raise StoreError('invalid_configuration')
            if args.password_file:password=Path(args.password_file).read_text(encoding='utf-8').strip()
            else:
                with warnings.catch_warnings():
                    warnings.simplefilter('error',getpass.GetPassWarning)
                    password=getpass.getpass('New workspace password: ')
            users=WebStore(runtime.store)
            if args.command=='add-user':users.provision_user(args.username,password)
            else:users.reset_password(args.username,password)
            print('Workspace account created')
        elif args.command=='readiness':
            with runtime.store._connect() as db:db.execute('SELECT 1').fetchone()
            print('Deployment database ready')
        elif args.command=='backup':
            from redrag.service.operations import backup
            result=backup(runtime,args.backup_file,args.key_file,args.database_container,connections=connections,inventory_file=args.inventory_file)
            print(json.dumps(result))
        elif args.command=='restore':
            from redrag.service.operations import restore
            print(json.dumps(restore(runtime,args.config,args.backup_file,args.key_file,args.database_container)))
        elif args.command=='rewrap':
            from redrag.service.operations import rotate_vault
            if not runtime.drain_file.exists():raise StoreError('rotation_requires_drain')
            total=0
            while True:
                changed=rotate_vault(runtime.vault,project_id=args.project);total+=changed
                if not changed:break
            print('Vault entries rewrapped: '+str(total))
        elif args.command=='drain':
            from redrag.service.operations import drain
            if not drain(runtime,connections):raise StoreError('state_cleanup_required')
            print('New work closed; declared external operations restored')
        elif args.command=='resume':
            from redrag.service.operations import resume
            resume(runtime,inventory_file=args.inventory_file,writers_file=args.writers_file)
            print('Admission opened; restart the configured worker')
        elif args.command=='reconcile':
            from redrag.service.state_inventory import reconcile
            print('Current external baselines confirmed: '+str(reconcile(runtime,connections,args.inventory_file,args.writers_file)))
        elif args.command in {'register-observer','register-answer'}:
            from redrag.service.web_source_reviews import WebSourceReviews
            reviews=WebSourceReviews(runtime.store)
            key=Path(args.key_file).read_bytes()
            if args.command=='register-observer':reviews.register_key(runtime.vault,args.project,args.target,args.profile,key)
            else:reviews.register_answer_check(runtime.vault,args.project,args.target,args.profile,args.document,args.version,args.check,key)
            print('Observation verifier registered')
        elif args.command=='register-state':
            from redrag.service.state_control import StateControl
            with runtime.store._connect() as db:
                if not db.execute('SELECT draining FROM redrag.deployment_control WHERE singleton').fetchone()['draining']:
                    raise StoreError('state_registration_requires_drain')
            credential=(Path(args.key_file).read_bytes());verifier=Path(args.verifier_file).read_bytes()
            if len(credential)!=32 or len(verifier)!=32 or credential==verifier:raise StoreError('invalid_configuration')
            refs=['state-'+args.space+'-'+suffix for suffix in ('credential','verifier')]
            for ref,key in zip(refs,(credential,verifier)):runtime.vault.put(args.project,args.target,ref,'1',key)
            StateControl(runtime.store).register(args.project,args.target,args.space,connections.state_for(args.project,args.target).endpoint.fingerprint,
                actions=['acl_revoke'],credential_ref=refs[0],verifier_ref=refs[1],effect_readback=True)
            from redrag.service.state_inventory import enrollment
            print(json.dumps({'format':'redrag-state-enrollment-inventory-1','spaces':enrollment(runtime.store)}))
        elif args.command=='worker':
            stop=threading.Event()
            for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,lambda *_:stop.set())
            def watch():
                while not stop.wait(.2):
                    if runtime.closed():stop.set()
            threading.Thread(target=watch,daemon=True).start()
            if not runtime.closed():PublicDispatcher(connections).serve(stop)
        elif args.command=='serve-web':
            app=web_application(runtime,connections,args.sdk_wheel)
            uvicorn.run(app,host='127.0.0.1',port=runtime.web_port,proxy_headers=False,access_log=False,log_level='warning')
        else:
            from redrag.service.api import create_api
            uvicorn.run(create_api(runtime.store,ingress=runtime.ingress,draining=runtime.closed),host='127.0.0.1',port=runtime.ci_port,proxy_headers=False,access_log=False,log_level='warning')
    except KeyboardInterrupt:pass
    except StoreError as error:
        raise SystemExit('Deployment operation unconfirmed: '+error.code) from None
    except Exception:
        # DB URLs, credentials, source data and upstream exception text are not
        # diagnostic output. The caller sees a fixed unavailable category.
        raise SystemExit('Deployment unavailable; check local configuration and readiness') from None


if __name__=='__main__':main()
