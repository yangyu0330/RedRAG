"""Actual native unknown-operation discovery plus corrupted inventory frames.

No model calls. Local pinned TLS proves the adapter/operational contract;
public CA/peer/control acceptance remains a separate AWS validation.
"""

from copy import deepcopy
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import subprocess
import time
from types import SimpleNamespace
from unittest.mock import patch

from psycopg.conninfo import conninfo_to_dict,make_conninfo

from redrag.core.provenance import canonical,digest
from redrag.service.state_inventory import collect,enrollment,reconcile
from redrag.service.operations import drain
from redrag.service.store import Store,StoreError
from experiments.m5_external.install import RUNTIME
from experiments.m5_external.state_checks import count
from experiments.m5_external.workspace import NativeWorkspace,local_store


def new_store():
    config=conninfo_to_dict(local_store()._conninfo)
    database='redrag_m5_inventory_'+secrets.token_hex(5)
    inspected=json.loads(subprocess.check_output(['docker','inspect','redrag-m3-postgres']))[0]
    env=dict(item.split('=',1) for item in inspected['Config']['Env'] if '=' in item)
    admin=env.get('POSTGRES_USER','postgres')
    subprocess.run(['docker','exec','redrag-m3-postgres','psql','-U',admin,'-d',env.get('POSTGRES_DB',admin),
        '-v','ON_ERROR_STOP=1','-c',f'CREATE DATABASE {database} OWNER {config["user"]}'],capture_output=True,check=True)
    config['dbname']=database
    url=make_conninfo(**config)
    (RUNTIME/'secrets/inventory-database-url.txt').write_text(url,encoding='utf-8')
    return Store(url)


def main():
    before=count(RUNTIME/'audit/wire.jsonl');checks={}
    directory=RUNTIME/('inventory-check-'+secrets.token_hex(8));directory.mkdir()
    with NativeWorkspace(new_store()) as w:
        runtime=SimpleNamespace(store=w.store,vault=w.vault,drain_file=directory/'draining',quarantine_file=directory/'restore-quarantine')
        runtime.drain_file.touch();runtime.quarantine_file.touch()
        class Connections:
            def verify(self,project,target):
                if (project,target)!=(w.project,w.targets['private']):raise StoreError('not_found')
            def state_for(self,project,target):self.verify(project,target);return w.control_worker
        connections=Connections();descriptors=enrollment(w.store)
        ledger=directory/'independent-enrollment.json'
        ledger.write_text(json.dumps({'format':'redrag-state-enrollment-inventory-1','spaces':descriptors}),encoding='utf-8')
        writers=directory/'writers.json'
        # The local harness has no autonomous worker; all calls are synchronous
        # and there are no native UI editors in this owned synthetic install.
        writers.write_text(json.dumps({'format':'redrag-writer-stop-confirmation-1','checked_unix':time.time(),
            'services':{'web':'inactive','ci':'inactive','worker':'inactive'},'admission_closed':True,'native_admin_edits_paused':True}),encoding='utf-8')
        baseline=collect(runtime,connections,descriptors,action='test-baseline')
        second=collect(runtime,connections,descriptors,action='test-repeat')
        checks['inventory_is_read_only']=baseline[0]['packet']['body']['generation']==second[0]['packet']['body']['generation']
        checks['fresh_nonce_each_read']=baseline[0]['packet']['body']['nonce']!=second[0]['packet']['body']['nonce']
        # This harness tests signed native inventory, not pg_restore itself.
        # Represent a completed auth sanitation transaction explicitly; the
        # separate deployment rehearsal exercises the real restore operation.
        attempt=secrets.token_hex(16);dump_digest=secrets.token_hex(32)
        with w.store._connect() as db:
            db.execute('UPDATE redrag.deployment_control SET restore_attempt=%s,restore_digest=%s,sanitized_at=clock_timestamp() WHERE singleton',(attempt,dump_digest))
        (directory/'restore-baselines.json').write_text(json.dumps({'attempt':attempt,'database_sha256':dump_digest,'state_baselines':baseline}),encoding='utf-8')
        (directory/'restore-intent.json').write_text(json.dumps({'attempt':attempt,'database_sha256':dump_digest}),encoding='utf-8')
        request={'action':'acl_revoke','identity_id':'identity-allowed','doc_id':'private','version':'v1','fixture_revision':'state-sequence-1'}
        scope={'project_id':w.project,'target_id':w.targets['private'],'space_id':'private-acl',
            'operation_id':secrets.token_hex(16),'restore_id':secrets.token_hex(16),'request_fingerprint':digest(request)}
        frame={'format':'redrag-state-control-1','scope':scope,'action':'inspect','request':request,'generation':None,'baseline':None}
        credential=(RUNTIME/'secrets/state-credential.key').read_bytes()
        inspected=w.control_endpoint.exchange(frame,credential)['body']
        mutate={**frame,'action':'apply','generation':inspected['fence']+1,
            'baseline':{key:inspected[key] for key in ('baseline_ref','baseline_digest')}}
        try:
            w.control_endpoint.exchange(mutate,credential)
            with w.store._connect() as db:
                checks['unknown_B_absent_from_restored_DB']=db.execute('SELECT 1 FROM redrag.state_operations WHERE operation_id=%s',(scope['operation_id'],)).fetchone() is None
            try:reconcile(runtime,connections,ledger,writers);checks['unknown_B_keeps_quarantine']=False
            except StoreError:checks['unknown_B_keeps_quarantine']=runtime.quarantine_file.exists()
            checks['empty_DB_is_not_cleanup_confirmation']=drain(runtime,connections,seconds=0) is False
        finally:w.control_endpoint.exchange({**mutate,'action':'restore'},credential)
        checks['B_restore_then_reconcile']=reconcile(runtime,connections,ledger,writers)==1 and not runtime.quarantine_file.exists()
        runtime.quarantine_file.touch()
        original=w.control_endpoint.exchange
        signing=(RUNTIME/'secrets/state-verifier.key').read_bytes()
        def rejected(name,transform):
            runtime.quarantine_file.touch()
            def exchange(body,key):
                packet=deepcopy(original(body,key));transform(packet)
                packet['mac']=hmac.new(signing,b'redrag-state-inventory-1\0'+canonical(packet['body']),hashlib.sha256).hexdigest()
                return packet
            with patch.object(w.control_endpoint,'exchange',side_effect=exchange):
                try:reconcile(runtime,connections,ledger,writers);checks[name]=False
                except StoreError:checks[name]=runtime.quarantine_file.exists()
        rejected('replayed_nonce_rejected',lambda p:p['body'].update(nonce=baseline[0]['packet']['body']['nonce']))
        rejected('signed_wrong_scope_rejected',lambda p:p['body']['scope'].update(target_id='other-target'))
        rejected('signed_binding_change_rejected',lambda p:p['body'].update(binding='0'*64))
        rejected('signed_generation_regression_rejected',lambda p:p['body'].update(generation=baseline[0]['packet']['body']['generation']-1))
        with patch.object(w.control_endpoint,'exchange',return_value={'body':baseline[0]['packet']['body'],'mac':'0'*64}):
            try:reconcile(runtime,connections,ledger,writers);checks['invalid_mac_rejected']=False
            except StoreError:checks['invalid_mac_rejected']=runtime.quarantine_file.exists()
        original_ledger=ledger.read_text()
        for name,spaces in (('missing_target_rejected',[]),('duplicate_target_rejected',descriptors+descriptors),
            ('additional_target_rejected',descriptors+[{**descriptors[0],'target_id':'extra-target'}])):
            ledger.write_text(json.dumps({'format':'redrag-state-enrollment-inventory-1','spaces':spaces}),encoding='utf-8')
            try:reconcile(runtime,connections,ledger,writers);checks[name]=False
            except StoreError:checks[name]=runtime.quarantine_file.exists()
        ledger.write_text(original_ledger)
        checks['valid_fresh_reconcile_after_failures']=reconcile(runtime,connections,ledger,writers)==1
    checks['no_model_request']=count(RUNTIME/'audit/wire.jsonl')==before
    result={'format':'m5-native-inventory-checks-1','checks':checks,'actual_model_calls':0,
        'limits':['one actual native space','local pinned TLS','corruption cases modify received test frames','fixed single-writer harness, no autonomous workers/editors']}
    (Path(__file__).with_name('results')/'native-inventory-checks.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps({'checks':len(checks),'passed':sum(checks.values()),'actual_model_calls':0}),flush=True)
    if not all(checks.values()):raise RuntimeError('native_inventory_validation_failed')


if __name__=='__main__':main()
