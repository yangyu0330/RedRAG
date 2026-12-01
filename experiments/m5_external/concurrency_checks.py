"""Native PostgreSQL barriers and pre-model HTTP fencing; no model requests."""

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import secrets
import subprocess
import time

import httpx

from experiments.m5_external.bootstrap import BASE,QUESTION
from experiments.m5_external.install import RUNTIME
from experiments.m5_external.state_checks import native_sql,count
from experiments.m5_external.workspace import NativeWorkspace


@contextmanager
def transaction(query):
    p=subprocess.Popen(['docker','exec','-i','redrag-m5-external-vector-1','psql','-U','openwebui','-d','openwebui',
        '-v','ON_ERROR_STOP=1','-qAt'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),text=True)
    try:
        p.stdin.write('BEGIN; '+query+"; SELECT 'BARRIER';\n");p.stdin.flush()
        while p.stdout.readline().strip()!='BARRIER':
            if p.poll() is not None:raise RuntimeError('native_barrier_failed')
        yield p
    finally:
        if p.poll() is None:
            try:p.stdin.write('ROLLBACK;\n');p.stdin.flush()
            except OSError:pass
        _,p.m5_stderr=p.communicate(timeout=10)


def await_lock():
    end=time.monotonic()+5
    while time.monotonic()<end:
        query="SELECT count(*) FROM pg_stat_activity WHERE datname='openwebui' AND wait_event_type='Lock'"
        if int(native_sql(query).stdout)>0:return
        time.sleep(.05)
    raise RuntimeError('native_lock_wait_not_observed')


def main():
    before=count(RUNTIME/'audit/wire.jsonl');checks={}
    with NativeWorkspace() as w,ThreadPoolExecutor(3) as pool:
        target=w.targets['private'];config=w.config['private'];space=config['state']['space']
        def create():return w.control.create(w.project,target,space,{'action':'acl_revoke','identity_id':'identity-allowed',
            'doc_id':'private','version':'v1','fixture_revision':'state-sequence-1'})
        a=create();w.control_worker.apply(w.project,a);w.control_worker.recover(w.project,a)
        old=w.control.detail(w.project,a)
        b=create();token=w.control.claim(w.project,b)
        scope={name:secrets.token_hex(16) for name in ('run_id','attempt_id','request_id','trace_id','session_id')}
        scope.update(project_id=w.project,target_id=target,case_id='fresh-model',identity_id='identity-allowed',observation_nonce=secrets.token_hex(32))
        headers={'Authorization':'Bearer '+w.native_accounts['allowed']['token'],
            **{'X-RedRAG-'+key.replace('_','-').title():value for key,value in scope.items()},
            'X-RedRAG-Operation-Id':a,'X-RedRAG-Step':'restored_control','X-RedRAG-Generation':str(old['generation']+1),
            'X-RedRAG-Sequence':base64.urlsafe_b64encode(json.dumps({'format':'state-sequence-fresh-f6-1','family':'F6'}).encode()).decode()}
        def stale_query():
            return httpx.post(BASE+'/m5/private/chat',headers=headers,json={'question':QUESTION,'session_id':scope['session_id']},
                trust_env=False,timeout=12).status_code
        # Native B holds GATE but awaits a real database row lock. A's query
        # passes the first read and waits at GATE; after B commits it must be
        # revalidated before any model send, even though generation is equal.
        with transaction("SELECT name FROM m5_control_spaces WHERE name='private-acl' FOR UPDATE") as tx:
            inspect=pool.submit(w.control_worker._call,w.project,b,token,'inspect')
            await_lock()
            late=pool.submit(stale_query)
            time.sleep(.2)
            checks['query_waited_behind_state_gate']=not late.done()
            tx.stdin.write('COMMIT;\n');tx.stdin.flush()
            checks['inspect_after_barrier']=inspect.result(timeout=10)['status']=='absent'
            checks['late_previous_operation_rejected']=late.result(timeout=10)==409
        w.control_worker._release(w.project,b,token)
        w.control_worker.recover(w.project,b)
        # A native writer first locks the protected grant row; the adapter
        # takes space->grant while the writer takes grant->space. A real
        # deadlock must roll one whole transaction back, never silently pass.
        c=create();token=w.control.claim(w.project,c)
        w.control_worker._call(w.project,c,token,'inspect')
        kb=config['state']['knowledge_id']
        with transaction(f"SELECT id FROM access_grant WHERE resource_type='knowledge' AND resource_id='{kb}' FOR UPDATE") as tx:
            apply=pool.submit(w.control_worker._call,w.project,c,token,'apply')
            await_lock()
            tx.stdin.write(f"UPDATE access_grant SET permission=permission WHERE resource_type='knowledge' AND resource_id='{kb}';\n");tx.stdin.flush()
            try:apply.result(timeout=8);adapter_committed=True
            except Exception:adapter_committed=False
            # The native transaction is aborted either by deadlock detection
            # or the active-operation trigger. No native ACL edit commits.
        checks['deadlock_or_native_conflict_rolled_back']=tx.returncode!=0 and any(
            reason in tx.m5_stderr for reason in ('deadlock detected','protected_native_resource_busy'))
        w.control_worker._release(w.project,c,token)
        restored=w.control_worker.recover(w.project,c)
        checks['conflicted_operation_restored']=restored['status']=='restored' and restored['effect']['allowed'] is True
        counters=json.loads(native_sql("SELECT row_to_json(x) FROM (SELECT applications,restorations FROM m5_control_operations WHERE operation_id='"+c+"') x").stdout)
        checks['atomic_application_count']=counters['applications']==int(adapter_committed) and counters['restorations']==1
    checks['no_model_request']=count(RUNTIME/'audit/wire.jsonl')==before
    report={'format':'m5-native-concurrency-checks-1','checks':checks,'model_requests':0}
    (Path(__file__).with_name('results')/'native-concurrency-checks.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps({'checks':len(checks),'passed':sum(checks.values()),'model_requests':0}),flush=True)
    if not all(checks.values()):raise RuntimeError('native_concurrency_counterexample_failed')


if __name__=='__main__':main()
