"""File-only deployment backup, key rotation and bounded drain operations."""

import base64
import hashlib
import io
import json
import os
import secrets
import re
from pathlib import Path
import subprocess
import time
import zipfile
from threading import Thread,Event

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from redrag.service.secrets import _aad,VAULT_ADMIN_LOCK
from redrag.service.store import StoreError
from psycopg.conninfo import conninfo_to_dict


MAGIC=b'REDRAG-BACKUP-1\0'
MAX_DUMP_BYTES=8*1024*1024
MAX_BACKUP_BYTES=16*1024*1024
LOCAL_DUMP_BYTES=64*1024*1024
LOCAL_BACKUP_BYTES=72*1024*1024


def bounded_dump(command, *, local=False):
    # Cap the pipe while reading, before allocating an arbitrary pg_dump output.
    # Keep the trial limits. A local operator may opt into the larger, still
    # bounded profile for multiple document inventories.
    limit=LOCAL_DUMP_BYTES if local else MAX_DUMP_BYTES
    process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    output=bytearray();oversize=Event()
    def consume():
        while True:
            chunk=process.stdout.read(65536)
            if not chunk:break
            if len(output)+len(chunk)>limit:
                oversize.set();process.kill();break
            output.extend(chunk)
    reader=Thread(target=consume,daemon=True);reader.start()
    try:code=process.wait(timeout=90)
    except subprocess.TimeoutExpired:
        process.kill();process.wait();raise StoreError('backup_unavailable') from None
    finally:
        reader.join(5);process.stdout.close()
    if code or oversize.is_set() or reader.is_alive():raise StoreError('backup_unavailable')
    return bytes(output)


def database_target(runtime,container):
    # The supported DB is the one exact loopback-published PostgreSQL listener.
    # Check the same target before its empty-DB gate, dump and restore. Inspect
    # only port mappings, never Docker environment variables or passwords.
    if type(container) is not str or not re.fullmatch(r'redrag-m5-[a-z0-9-]{1,64}',container):raise StoreError('database_target_mismatch')
    config=conninfo_to_dict(runtime.store._conninfo)
    if config.get('host')!='127.0.0.1' or config.get('hostaddr','127.0.0.1')!='127.0.0.1':raise StoreError('database_target_mismatch')
    database,user=config.get('dbname'),config.get('user')
    if any(type(value) is not str or re.fullmatch(r'[a-z][a-z0-9_]{0,62}',value) is None for value in (database,user)):
        raise StoreError('database_target_mismatch')
    port=config.get('port','5432')
    if not port.isdigit() or not 1<=int(port)<=65535:raise StoreError('database_target_mismatch')
    inspected=subprocess.run(['docker','inspect','--format',
        '{"ports":{{json .NetworkSettings.Ports}},"network_mode":{{json .HostConfig.NetworkMode}},"running":{{json .State.Running}}}',container],capture_output=True,timeout=10)
    try:details=json.loads(inspected.stdout)
    except Exception:raise StoreError('database_target_mismatch') from None
    if inspected.returncode or not details['running']:raise StoreError('database_target_mismatch')
    if details['network_mode']=='host':
        # Linux host networking is the deployment contract. A read-only cluster
        # identity grant and the exact local socket identify that same server.
        with runtime.store._connect() as db:
            row=db.execute("SELECT system_identifier::text AS identity,current_setting('port') AS port,current_setting('listen_addresses') AS addresses FROM pg_catalog.pg_control_system()").fetchone()
        if row['port']!=port or row['addresses']!='127.0.0.1':raise StoreError('database_target_mismatch')
        proof=subprocess.run(['docker','exec','--user','postgres',container,'psql','-U',user,'-d',database,'-p',port,'-At','-c',
            "SELECT system_identifier::text||'|'||current_database()||'|'||current_setting('port') FROM pg_catalog.pg_control_system()"],capture_output=True,timeout=10)
        if proof.returncode or proof.stdout.decode().strip()!=row['identity']+'|'+database+'|'+port:raise StoreError('database_target_mismatch')
    elif details['ports'].get('5432/tcp')!=[{'HostIp':'127.0.0.1','HostPort':port}]:raise StoreError('database_target_mismatch')
    return database,user,port if details['network_mode']=='host' else '5432'


def seal_backup(dump:bytes,keys:dict[str,bytes],current:str,key:bytes,*,state_baselines=None,local_archive=None)->bytes:
    limit=LOCAL_DUMP_BYTES if local_archive is not None else MAX_DUMP_BYTES
    if not dump.startswith(b'PGDMP') or len(dump)>limit or len(key)!=32:
        raise StoreError('invalid_backup')
    frame={'format':'redrag-backup-1','created_unix':int(time.time()),'database_sha256':hashlib.sha256(dump).hexdigest(),
        'vault_keys':{name:base64.b64encode(value).decode('ascii') for name,value in keys.items()},'current_key':current,
        'state_baselines':state_baselines or []}
    if local_archive is not None:
        frame['local_archive']=local_archive
    memory=io.BytesIO()
    with zipfile.ZipFile(memory,'w',compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('manifest.json',json.dumps(frame));archive.writestr('database.dump',dump)
    nonce=os.urandom(12)
    return MAGIC+nonce+AESGCM(key).encrypt(nonce,memory.getvalue(),MAGIC)


def open_backup(body:bytes,key:bytes,*,include_manifest=False,local=False):
    try:
        limit=LOCAL_BACKUP_BYTES if local else MAX_BACKUP_BYTES
        if not body.startswith(MAGIC) or len(body)>limit or len(key)!=32:raise ValueError
        nonce=body[len(MAGIC):len(MAGIC)+12]
        clear=AESGCM(key).decrypt(nonce,body[len(MAGIC)+12:],MAGIC)
        with zipfile.ZipFile(io.BytesIO(clear)) as archive:
            if (len(archive.infolist())!=2 or set(archive.namelist())!={'manifest.json','database.dump'}
                    or sum(x.file_size for x in archive.infolist())>limit
                    or archive.getinfo('database.dump').file_size>(LOCAL_DUMP_BYTES if local else MAX_DUMP_BYTES)):
                raise ValueError
            manifest=json.loads(archive.read('manifest.json'));dump=archive.read('database.dump')
        if local and not isinstance(manifest.get('local_archive'),dict):raise ValueError
        if (manifest['format']!='redrag-backup-1' or not dump.startswith(b'PGDMP')
                or hashlib.sha256(dump).hexdigest()!=manifest['database_sha256']):raise ValueError
        keys={name:base64.b64decode(value,validate=True) for name,value in manifest['vault_keys'].items()}
        if not keys or any(len(value)!=32 for value in keys.values()) or manifest['current_key'] not in keys:raise ValueError
        from redrag.service.store import _id
        for name in keys:_id(name)
        if type(manifest.get('state_baselines',[])) is not list or len(manifest.get('state_baselines',[]))>32:raise ValueError
        result=(dump,keys,manifest['current_key'])
        return (*result,manifest) if include_manifest else result
    except Exception:raise StoreError('backup_unavailable') from None


def backup(runtime,path,key_file,container='redrag-m5-db',*,connections=None,inventory_file=None):
    # PG's task-owned local socket authenticates this administrative command.
    # No database password appears in argv, stderr or diagnostic output.
    database,user,port=database_target(runtime,container)
    if not runtime.drain_file.exists() or runtime.quarantine_file.exists():raise StoreError('backup_requires_confirmed_drain')
    with runtime.store._connect(autocommit=True) as db:
        from redrag.service.admission import LOCK
        db.execute('SELECT pg_advisory_lock(%s)',(LOCK,))
        db.execute('SELECT pg_advisory_lock(%s)',(VAULT_ADMIN_LOCK,))
        try:
            if not db.execute('SELECT draining FROM redrag.deployment_control WHERE singleton').fetchone()['draining']:
                raise StoreError('backup_requires_confirmed_drain')
            if db.execute("SELECT 1 FROM redrag.state_operations WHERE phase<>'restored' LIMIT 1").fetchone():raise StoreError('state_cleanup_required')
            if db.execute("SELECT 1 FROM redrag.suite_runs WHERE status IN ('running','blocked') LIMIT 1").fetchone():raise StoreError('state_cleanup_required')
            for row in db.execute('SELECT DISTINCT key_revision,key_fingerprint FROM redrag.vault_entries').fetchall():
                key=runtime.vault._keys.get(row['key_revision'])
                if key is None or hashlib.sha256(b'redrag-vault-key-v1\0'+key).digest()!=bytes(row['key_fingerprint']):raise StoreError('key_unavailable')
            from redrag.service.state_inventory import enrollment,check_enrollment,collect
            descriptors=enrollment(runtime.store)
            if descriptors:check_enrollment(runtime.store,inventory_file)
            baselines=collect(runtime,connections,descriptors,action='backup-baseline') if descriptors else []
            dump=bounded_dump(['docker','exec','--user','postgres',container,'pg_dump','-U',user,'-p',port,
                '--no-owner','--no-privileges','--format=custom',database])
        finally:
            db.execute('SELECT pg_advisory_unlock(%s)',(VAULT_ADMIN_LOCK,))
            db.execute('SELECT pg_advisory_unlock(%s)',(LOCK,))
    encrypted=seal_backup(dump,runtime.vault._keys,runtime.vault._current,Path(key_file).read_bytes(),state_baselines=baselines)
    with Path(path).open('xb') as stream:stream.write(encrypted)
    return {'encrypted_bytes':len(encrypted),'sha256':hashlib.sha256(encrypted).hexdigest()}


def rotate_vault(vault,limit=100,*,project_id=None,require_draining=True):
    if type(limit) is not int or not 1<=limit<=1000:raise StoreError('invalid_configuration')
    new=vault._current;key=vault._keys[new]
    fingerprint=hashlib.sha256(b'redrag-vault-key-v1\0'+key).digest()
    if project_id is not None:
        from redrag.service.store import _id
        _id(project_id)
    with vault._store._connect() as db:
        from redrag.service.admission import LOCK
        db.execute('SELECT pg_advisory_xact_lock(%s)',(LOCK,))
        db.execute('SELECT pg_advisory_xact_lock(%s)',(VAULT_ADMIN_LOCK,))
        if require_draining and not db.execute('SELECT draining FROM redrag.deployment_control WHERE singleton').fetchone()['draining']:
            raise StoreError('rotation_requires_drain')
        scope='' if project_id is None else ' AND project_id=%s'
        current_parameters=(new,) if project_id is None else (new,project_id)
        current_rows=db.execute('SELECT DISTINCT key_fingerprint FROM redrag.vault_entries WHERE key_revision=%s'+scope,current_parameters).fetchall()
        if any(bytes(row['key_fingerprint'])!=fingerprint for row in current_rows):raise StoreError('key_unavailable')
        parameters=(new,limit) if project_id is None else (new,project_id,limit)
        rows=db.execute('SELECT * FROM redrag.vault_entries WHERE key_revision<>%s'+scope+' ORDER BY project_id,target_id,secret_id,revision LIMIT %s FOR UPDATE',
            parameters).fetchall()
        for row in rows:
            old=vault._keys.get(row['key_revision'])
            if old is None or hashlib.sha256(b'redrag-vault-key-v1\0'+old).digest()!=bytes(row['key_fingerprint']):raise StoreError('key_unavailable')
            ids=tuple(row[name] for name in ('project_id','target_id','secret_id','revision'))
            plaintext=AESGCM(old).decrypt(bytes(row['nonce']),bytes(row['ciphertext']),_aad(*ids,row['key_revision']))
            nonce=os.urandom(12)
            db.execute('INSERT INTO redrag.vault_nonces(key_fingerprint,nonce) VALUES (%s,%s)',(fingerprint,nonce))
            cipher=AESGCM(key).encrypt(nonce,plaintext,_aad(*ids,new))
            db.execute('UPDATE redrag.vault_entries SET key_revision=%s,key_fingerprint=%s,nonce=%s,ciphertext=%s WHERE (project_id,target_id,secret_id,revision)=(%s,%s,%s,%s)',
                (new,fingerprint,nonce,cipher,*ids))
    return len(rows)


def restore(runtime,config_file,path,key_file,container='redrag-m5-db'):
    # A restore is deliberately refused against an initialized application DB.
    # Run it on a new task container while all ingress/workers remain stopped.
    database,user,port=database_target(runtime,container)
    with runtime.store._connect() as db:
        if db.execute("SELECT 1 FROM pg_namespace WHERE nspname='redrag'").fetchone() is not None:
            raise StoreError('restore_requires_empty_database')
    runtime.drain_file.touch(exist_ok=True)
    runtime.quarantine_file.touch(exist_ok=True)
    attempt=secrets.token_hex(16)
    dump,keys,current,manifest=open_backup(Path(path).read_bytes(),Path(key_file).read_bytes(),include_manifest=True)
    if 'local_archive' in manifest:raise StoreError('local_archive_requires_local_restore')
    # Persist the NEW attempt before any DB change. An old baseline file plus
    # an old marker carried inside the dump must never stand in for this run.
    intent=runtime.drain_file.with_name('restore-intent.json')
    temporary_intent=intent.with_name(intent.name+'.tmp-'+secrets.token_hex(8))
    with temporary_intent.open('x',encoding='utf-8') as stream:
        json.dump({'attempt':attempt,'database_sha256':manifest['database_sha256']},stream)
        stream.flush();os.fsync(stream.fileno())
    config_permissions=Path(config_file).stat()
    if hasattr(os,'chown'):os.chown(temporary_intent,config_permissions.st_uid,config_permissions.st_gid)
    temporary_intent.chmod(0o440);temporary_intent.replace(intent)
    # A file fsync does not durably publish its rename. Finish the parent
    # directory barrier before pg_restore may commit anything to PostgreSQL.
    directory_fd=os.open(intent.parent,os.O_RDONLY|getattr(os,'O_DIRECTORY',0))
    try:os.fsync(directory_fd)
    finally:os.close(directory_fd)
    completed=subprocess.run(['docker','exec','-i','--user','postgres',container,'pg_restore','-U',user,'-d',database,'-p',port,
        '--single-transaction','--exit-on-error','--no-owner','--no-privileges'],input=dump,capture_output=True,timeout=90)
    if completed.returncode:raise StoreError('backup_unavailable')
    # A backup may predate the SDK tables. Bring it forward before invalidating
    # all sessions and device approvals while the restored DB is quarantined.
    runtime.store.migrate()
    config_path=Path(config_file);config=json.loads(config_path.read_text());permissions=config_path.stat()
    key_directory=config_path.parent/('restored-keys-'+secrets.token_hex(8));key_directory.mkdir(mode=0o700)
    if hasattr(os,'chown'):os.chown(key_directory,permissions.st_uid,permissions.st_gid)
    key_directory.chmod(0o750)
    restored={}
    from redrag.service.store import _id
    for revision,key in keys.items():
        _id(revision)
        target=key_directory/(revision+'.key')
        with target.open('xb') as stream:stream.write(key)
        if hasattr(os,'chown'):os.chown(target,permissions.st_uid,permissions.st_gid)
        target.chmod(0o440);restored[revision]=str(target.resolve())
    config['vault_keys']=restored;config['current_key']=current
    temporary=config_path.with_name(config_path.name+'.restore-tmp-'+secrets.token_hex(8))
    with temporary.open('x',encoding='utf-8') as stream:stream.write(json.dumps(config,indent=2));stream.flush();os.fsync(stream.fileno())
    if hasattr(os,'chown'):os.chown(temporary,permissions.st_uid,permissions.st_gid)
    temporary.chmod(permissions.st_mode & 0o777)
    temporary.replace(config_path)
    runtime.drain_file.with_name('restore-baselines.json').write_text(json.dumps({'attempt':attempt,'state_baselines':manifest.get('state_baselines',[]),
        'database_sha256':manifest['database_sha256'],'lost_execution_interval':'unknown'}),encoding='utf-8')
    # Revocation after the backup must not be undone by restoring old sessions,
    # CI tokens or short-lived target control proofs. Re-enroll these explicitly.
    with runtime.store._connect() as db:
        sanitize_restore(db,attempt,manifest['database_sha256'])
    return {'database_sha256':hashlib.sha256(dump).hexdigest(),'vault_key_revisions':len(keys),'draining':True}


def sanitize_restore(db, attempt, checksum):
        """Invalidate every restored credential and bind the acknowledgement to this restore."""
        from redrag.service.admission import close_admission
        close_admission(db)
        db.execute('DELETE FROM redrag.web_sessions')
        db.execute("DELETE FROM redrag.web_user_recovery")
        from redrag.service.suite_team import revoke_access
        revoke_access(db)
        # Later refunds and pending transfers are unknown. Require a fresh reconciliation.
        db.execute("UPDATE redrag.suite_config SET plan_until=NULL,sandbox_until=NULL")
        db.execute("UPDATE redrag.suite_orders SET status='void' WHERE status='pending'")
        db.execute("UPDATE redrag.guided_devices SET state='revoked',token_hash=NULL")
        db.execute("UPDATE redrag.guided_runs SET status='cancelled',updated_at=clock_timestamp() WHERE status='waiting'")
        # Password and legacy owner-token revocations after T0 are unknown.
        # Preserve users/ownership but require an explicit operator reset.
        for user in db.execute('SELECT username FROM redrag.web_users').fetchall():
            db.execute('UPDATE redrag.web_users SET password_salt=%s,password_hash=%s WHERE username=%s',
                (os.urandom(16),os.urandom(32),user['username']))
        for project in db.execute('SELECT project_id FROM redrag.projects').fetchall():
            db.execute('UPDATE redrag.projects SET owner_key_hash=%s WHERE project_id=%s',(os.urandom(32),project['project_id']))
        db.execute('UPDATE redrag.ci_credentials SET revoked=true')
        db.execute('UPDATE redrag.web_public_connections SET verified_until=NULL')
        db.execute("UPDATE redrag.state_operations SET cancelled=true WHERE phase<>'restored'")
        db.execute("UPDATE redrag.state_sequences SET reason='cancelled',status=CASE WHEN status='queued' THEN 'interrupted' ELSE status END WHERE status NOT IN ('completed','interrupted')")
        # This marker commits atomically with every authentication revocation.
        # A baseline file alone cannot authorize leaving quarantine after a
        # failure here, nor can a marker copied from an earlier restore.
        db.execute('UPDATE redrag.deployment_control SET restore_attempt=%s,restore_digest=%s,sanitized_at=clock_timestamp() WHERE singleton',
            (attempt,checksum))


def drain(runtime,connections,seconds=60):
    runtime.drain_file.touch(exist_ok=True)
    # No new work; persist cancellation and preserve every existing scope.
    with runtime.store._connect() as db:
        from redrag.service.admission import close_admission
        close_admission(db)
        db.execute("UPDATE redrag.state_sequences SET reason='cancelled',status=CASE WHEN status='queued' THEN 'interrupted' ELSE status END WHERE status NOT IN ('completed','interrupted')")
        db.execute("UPDATE redrag.state_operations SET cancelled=true WHERE phase<>'restored'")
    deadline=time.monotonic()+seconds
    verification_attempted=set()
    while True:
        with runtime.store._connect() as db:
            targets=db.execute("SELECT DISTINCT project_id,target_id FROM redrag.state_operations WHERE phase<>'restored'").fetchall()
        if not targets:return not runtime.quarantine_file.exists()
        for target in targets:
            project,name=target['project_id'],target['target_id']
            try:
                if (project,name) not in verification_attempted:
                    verification_attempted.add((project,name));connections.verify(project,name)
                connections.require_proof(project,name)
                connections.state_for(project,name).recover_expired()
            except StoreError:pass
        if time.monotonic()>=deadline:return False
        time.sleep(.5)


def resume(runtime,*,inventory_file=None,writers_file=None):
    from redrag.service.admission import LOCK
    if runtime.quarantine_file.exists():raise StoreError('restore_reconciliation_required')
    require_restore_sanitation(runtime)
    from redrag.service.state_inventory import enrollment,check_enrollment,check_writers
    if enrollment(runtime.store):
        check_enrollment(runtime.store,inventory_file)
        # After restoration a fresh confirmation is required through resume.
        if runtime.drain_file.with_name('restore-baselines.json').exists():check_writers(writers_file)
    with runtime.store._connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(%s)',(LOCK,))
        db.execute('SELECT pg_advisory_xact_lock(%s)',(VAULT_ADMIN_LOCK,))
        if (runtime.quarantine_file.exists()
                or db.execute("SELECT 1 FROM redrag.state_operations WHERE phase<>'restored' LIMIT 1").fetchone()
                or db.execute('SELECT 1 FROM redrag.state_spaces WHERE active_operation IS NOT NULL LIMIT 1').fetchone()):
            raise StoreError('state_cleanup_required')
        for row in db.execute('SELECT DISTINCT key_revision,key_fingerprint FROM redrag.vault_entries').fetchall():
            key=runtime.vault._keys.get(row['key_revision'])
            if key is None or hashlib.sha256(b'redrag-vault-key-v1\0'+key).digest()!=bytes(row['key_fingerprint']):raise StoreError('key_unavailable')
        db.execute('UPDATE redrag.deployment_control SET draining=false WHERE singleton')
        runtime.drain_file.unlink(missing_ok=True)


def require_restore_sanitation(runtime):
    baseline=runtime.drain_file.with_name('restore-baselines.json')
    intent=runtime.drain_file.with_name('restore-intent.json')
    if not baseline.exists() and not intent.exists():return
    try:
        record=json.loads(intent.read_text())
        if not re.fullmatch(r'[0-9a-f]{32}',record['attempt']):raise ValueError
        saved=json.loads(baseline.read_text())
        if any(record[key]!=saved[key] for key in ('attempt','database_sha256')):raise ValueError
        with runtime.store._connect() as db:
            row=db.execute('SELECT restore_attempt,restore_digest,sanitized_at FROM redrag.deployment_control WHERE singleton').fetchone()
        if (row is None or row['sanitized_at'] is None or row['restore_attempt']!=record['attempt']
                or row['restore_digest']!=record['database_sha256']):raise ValueError
    except Exception:raise StoreError('restore_sanitation_unconfirmed') from None
