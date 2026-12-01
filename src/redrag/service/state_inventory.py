"""Operator reconciliation of a fixed, independently inventoried deployment.

This proves current declared baselines, not executions lost after a backup.
The operator must stop old writers and preserve the latest enrollment ledger
outside the failed DB, including tombstones. Unknown targets are not discovered.
"""

import hashlib
import hmac
import json
from pathlib import Path
import secrets
import time

from redrag.core.provenance import canonical
from redrag.service.store import StoreError,_id
from redrag.service.state_control import fingerprint

FORMAT='redrag-state-inventory-1'


def enrollment(store):
    with store._connect() as db:
        rows=db.execute('SELECT project_id,target_id,space_id,endpoint_fingerprint,contract FROM redrag.state_spaces ORDER BY project_id,target_id,space_id').fetchall()
    if len(rows)>32:raise StoreError('inventory_scope_unsupported')
    return [{key:row[key] for key in ('project_id','target_id','space_id','endpoint_fingerprint')}|
            {'contract_fingerprint':fingerprint(row['contract'])} for row in rows]


def check_enrollment(store,path):
    try:
        raw=Path(path).read_bytes()
        if len(raw)>65536:raise ValueError
        record=json.loads(raw)
        if set(record)!={'format','spaces'} or record['format']!='redrag-state-enrollment-inventory-1':raise ValueError
        if record['spaces']!=enrollment(store):raise ValueError
        return record['spaces']
    except Exception:raise StoreError('independent_enrollment_required') from None


def check_writers(path):
    try:
        raw=Path(path).read_bytes()
        if len(raw)>8192:raise ValueError
        record=json.loads(raw)
        if (record['format']!='redrag-writer-stop-confirmation-1' or record['admission_closed'] is not True
                or record['native_admin_edits_paused'] is not True
                or record['services']!={'web':'inactive','ci':'inactive','worker':'inactive'}
                or type(record['checked_unix']) not in (int,float) or not -30<=time.time()-record['checked_unix']<=300):raise ValueError
    except Exception:raise StoreError('writer_stop_confirmation_required') from None


def collect(runtime,connections,descriptors,*,action):
    results=[];verified=set()
    journal=runtime.drain_file.with_name('inventory-operations.jsonl')
    def audit(value):
        with journal.open('a',encoding='utf-8') as stream:
            stream.write(json.dumps(value)+'\n');stream.flush()
    for item in descriptors:
        project,target,space=(item[key] for key in ('project_id','target_id','space_id'))
        for value in (project,target,space):_id(value)
        identity=(project,target)
        if identity not in verified:
            # An explicit operator operation, one proof check per target; no
            # query/worker silently refreshes permission on its own.
            connections.verify(project,target);verified.add(identity)
        state=connections.state_for(project,target)
        with runtime.store._connect() as db:
            row=db.execute('SELECT contract,endpoint_fingerprint FROM redrag.state_spaces WHERE (project_id,target_id,space_id)=(%s,%s,%s)',
                (project,target,space)).fetchone()
        if (row is None or state.endpoint.fingerprint!=item['endpoint_fingerprint']
                or row['endpoint_fingerprint']!=item['endpoint_fingerprint'] or fingerprint(row['contract'])!=item['contract_fingerprint']):
            raise StoreError('inventory_binding_changed')
        credential=runtime.vault.read(project,target,row['contract']['credential_ref'],'1')
        key=runtime.vault.read(project,target,row['contract']['verifier_ref'],'1')
        if len(credential)!=32 or len(key)!=32 or credential==key:raise StoreError('key_unavailable')
        request={'format':FORMAT,'scope':{'project_id':project,'target_id':target,'space_id':space},
            'nonce':secrets.token_hex(32),'endpoint_fingerprint':item['endpoint_fingerprint'],'contract_fingerprint':item['contract_fingerprint']}
        attempt=secrets.token_hex(16)
        audit({'attempt':attempt,'action':action,'descriptor':item,'nonce_fingerprint':hashlib.sha256(request['nonce'].encode()).hexdigest(),'status':'sent','max_calls':1,'timeout_seconds':10})
        try:
            packet=state.endpoint.exchange(request,credential)
            if type(packet) is not dict or set(packet)!={'body','mac'}:raise ValueError
            body=packet['body']
            if (type(body) is not dict or set(body)!={*request,'binding','generation','active_operation','current_digest','effect'}
                    or any(body[key]!=value for key,value in request.items())
                    or type(body['generation']) is not int or not 0<=body['generation']<2**62
                    or body['active_operation'] is not None
                    or any(type(body[key]) is not str or len(body[key])!=64 or any(ch not in '0123456789abcdef' for ch in body[key]) for key in ('binding','current_digest'))
                    or type(body['effect']) is not dict or set(body['effect'])!={'identity_id','doc_id','version','allowed'}
                    or type(body['effect']['allowed']) is not bool):raise ValueError
            for name in ('identity_id','doc_id','version'):_id(body['effect'][name])
            wanted=hmac.new(key,b'redrag-state-inventory-1\0'+canonical(body),hashlib.sha256).hexdigest()
            if type(packet['mac']) is not str or not hmac.compare_digest(packet['mac'],wanted):raise ValueError
            audit({'attempt':attempt,'status':'confirmed','response_digest':fingerprint(body)})
            results.append({'descriptor':item,'packet':packet})
        except Exception:
            audit({'attempt':attempt,'status':'unconfirmed'})
            raise StoreError('inventory_unconfirmed') from None
    return results


def reconcile(runtime,connections,inventory_file,writers_file):
    from redrag.service.operations import require_restore_sanitation
    require_restore_sanitation(runtime)
    check_writers(writers_file)
    descriptors=check_enrollment(runtime.store,inventory_file)
    try:saved=json.loads(runtime.drain_file.with_name('restore-baselines.json').read_text())['state_baselines']
    except Exception:raise StoreError('restore_baseline_unavailable') from None
    if [row['descriptor'] for row in saved]!=descriptors:raise StoreError('independent_enrollment_required')
    current=collect(runtime,connections,descriptors,action='restore-reconcile')
    for before,after in zip(saved,current):
        old,new=before['packet']['body'],after['packet']['body']
        if new['generation']<old['generation'] or any(new[key]!=old[key] for key in ('binding','current_digest','effect')):
            raise StoreError('restore_external_baseline_unconfirmed')
    check_writers(writers_file)
    with runtime.drain_file.with_name('restore-reconciliation.json').open('w',encoding='utf-8') as stream:
        json.dump({'format':'redrag-restore-reconciliation-1','checked_unix':time.time(),'spaces':len(current),
            'baselines_digest':fingerprint(current),'lost_execution_interval':'unknown; no lost execution receives PASS'},stream)
    runtime.quarantine_file.unlink()
    # DB/file admission remains closed. Reset login credentials, then explicitly
    # resume against the same independent ledger while old writers stay stopped.
    return len(current)
