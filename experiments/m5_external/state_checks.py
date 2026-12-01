"""Actual native HTTP/PG state counterexamples; makes no model requests."""

import json
from pathlib import Path
import subprocess

import httpx

from redrag.service.state_control import StateWorker
from redrag.service.store import StoreError
from experiments.m5_external.install import RUNTIME
from experiments.m5_external.workspace import NativeWorkspace


def native_sql(statement,*,checked=True):
    result=subprocess.run(['docker','exec','redrag-m5-external-vector-1','psql','-U','openwebui','-d','openwebui',
        '-v','ON_ERROR_STOP=1','-At','-c',statement],capture_output=True,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if checked and result.returncode:raise RuntimeError('native_state_sql_check_failed')
    return result


def count(path):return len(path.read_text(encoding='utf-8').splitlines()) if path.exists() else 0


def main():
    before=count(RUNTIME/'audit/wire.jsonl');checks={}
    with NativeWorkspace() as w:
        target=w.targets['private'];config=w.config['private']
        operation=w.control.create(w.project,target,'private-acl',{'action':'acl_revoke','identity_id':'identity-allowed',
            'doc_id':'private','version':'v1','fixture_revision':'state-sequence-1'})
        class DropAppliedResponse:
            fingerprint=w.control_endpoint.fingerprint
            dropped=False
            def exchange(self,body,key):
                response=w.control_endpoint.exchange(body,key)
                if body['action']=='apply' and not self.dropped:
                    self.dropped=True
                    raise StoreError('state_transport_unknown')
                return response
        worker=StateWorker(w.control,w.vault,DropAppliedResponse())
        try:worker.apply(w.project,operation)
        except StoreError as error:checks['lost_apply_retained_unknown']=error.code=='state_readback_required'
        row=w.control.detail(w.project,operation)
        checks['unknown_phase']=row['phase']=='state_unknown'
        scope={key:row[key] for key in ('project_id','target_id','space_id','operation_id','restore_id','request_fingerprint')}
        body={'format':'redrag-state-control-1','scope':scope,'action':'apply','request':row['request'],
            'generation':row['generation'],'baseline':{key:row['baseline'][key] for key in ('baseline_ref','baseline_digest')}}
        credential=(RUNTIME/'secrets/state-credential.key').read_bytes()
        def status(value):
            return w.control_endpoint._endpoint._request('POST',w.control_endpoint._path,
                __import__('time').monotonic()+10,credential=credential.hex(),
                payload=json.dumps(value).encode(),limit=8192)[0]
        checks['same_id_apply_is_read']=status(body)==200
        checks['wrong_generation_rejected']=status({**body,'generation':row['generation']+7})==409
        checks['boolean_generation_rejected']=status({**body,'generation':True})==409
        checks['missing_baseline_rejected']=status({**body,'action':'restore','baseline':None})==409
        checks['additional_request_field_rejected']=status({**body,'request':{**body['request'],'extra':'bad'}})==409
        kb=config['state']['knowledge_id'];file=config['state']['file_id']
        edits={
            'knowledge':f"UPDATE knowledge SET name=name WHERE id='{kb}'",
            'membership':f"UPDATE knowledge_file SET knowledge_id=knowledge_id WHERE knowledge_id='{kb}'",
            'file':f"UPDATE file SET hash=hash WHERE id='{file}'",
            'source_move':f"UPDATE document_chunk SET collection_name='m5-disallowed-move' WHERE collection_name='{kb}'",
            'new_chunk':f"INSERT INTO document_chunk SELECT (jsonb_populate_record(NULL::document_chunk,to_jsonb(d)||jsonb_build_object('id',gen_random_uuid()))).* FROM document_chunk d WHERE collection_name='{kb}' LIMIT 1",
        }
        for name,sql in edits.items():
            result=native_sql("BEGIN; SET LOCAL lock_timeout='2s'; "+sql+'; ROLLBACK',checked=False)
            checks['native_'+name+'_write_blocked']=result.returncode!=0 and b'protected_native_resource_busy' in result.stderr
        recovered=worker.recover(w.project,operation)
        checks['lost_apply_restored']=recovered['status']=='restored' and recovered['effect']['allowed'] is True
        checks['late_apply_rejected']=status(body)==409
        checks['duplicate_restore_is_read']=status({**body,'action':'restore'})==200
        counters=json.loads(native_sql("SELECT row_to_json(x) FROM (SELECT applications,restorations FROM m5_control_operations WHERE operation_id='"+operation+"') x").stdout)
        checks['exactly_one_change_and_restore']=counters=={'applications':1,'restorations':1}
    checks['no_model_request']=count(RUNTIME/'audit/wire.jsonl')==before
    report={'format':'m5-native-state-checks-1','checks':checks,'model_requests':0}
    destination=Path(__file__).with_name('results')/'native-state-checks.json'
    destination.write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps({'checks':len(checks),'passed':sum(checks.values()),'model_requests':0}),flush=True)
    if not all(checks.values()):raise RuntimeError('native_state_counterexample_failed')


if __name__=='__main__':main()
