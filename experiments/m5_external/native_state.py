"""Atomic native PostgreSQL ACL mutation/readback/journal for one isolated KB.

Only this installed synthetic space is mutable. The ordinary Open WebUI ACL
table and its operation journal commit in the same transaction. This code is
an explicit customer adapter, not an independent expected-policy oracle.
"""

import asyncio
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import re

from fastapi import HTTPException, Request
from sqlalchemy import text

from native_hooks import canonical, digest, mac

GATE=asyncio.Lock()

# Protect ordinary native writes during this isolated resource's operation.
# This is an integrity guard for native API concurrency, not authentication
# against a privileged SQL writer (which can set transaction-local settings).
FENCE_FUNCTION='''CREATE OR REPLACE FUNCTION m5_native_write_fence() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE item jsonb; space_row record; kb text; file_id text;
BEGIN
  FOREACH item IN ARRAY ARRAY[CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END,
                             CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END]
  LOOP
    IF item IS NULL THEN CONTINUE; END IF;
    FOR space_row IN SELECT * FROM m5_control_spaces s WHERE
      (TG_TABLE_NAME='access_grant' AND item->>'resource_type'='knowledge' AND item->>'resource_id'=s.knowledge_id) OR
      (TG_TABLE_NAME='knowledge' AND item->>'id'=s.knowledge_id) OR
      (TG_TABLE_NAME='knowledge_file' AND (item->>'knowledge_id'=s.knowledge_id OR item->>'file_id'=s.file_id)) OR
      (TG_TABLE_NAME='file' AND item->>'id'=s.file_id) OR
      (TG_TABLE_NAME='document_chunk' AND item->>'collection_name' IN (s.knowledge_id,s.file_id,'file-'||s.file_id))
      ORDER BY s.name FOR UPDATE
    LOOP
      IF space_row.active_operation IS NOT NULL AND
         current_setting('redrag.operation',true) IS DISTINCT FROM space_row.active_operation THEN
        RAISE EXCEPTION 'protected_native_resource_busy' USING ERRCODE='55000';
      END IF;
    END LOOP;
  END LOOP;
  IF TG_OP='DELETE' THEN RETURN OLD; END IF; RETURN NEW;
END $$'''


async def initialize(db):
    await db.execute(text('''CREATE TABLE IF NOT EXISTS m5_control_spaces (
        name text PRIMARY KEY, generation bigint NOT NULL DEFAULT 0, active_operation text)'''))
    await db.execute(text('''CREATE TABLE IF NOT EXISTS m5_control_operations (
        operation_id text PRIMARY KEY, space text NOT NULL, scope jsonb NOT NULL,
        request jsonb NOT NULL, baseline jsonb NOT NULL, baseline_ref text NOT NULL,
        baseline_digest text NOT NULL, generation bigint NOT NULL, status text NOT NULL,
        applications integer NOT NULL DEFAULT 0, restorations integer NOT NULL DEFAULT 0)'''))


async def setup(configs):
    from open_webui.internal.db import get_async_db_context
    async with get_async_db_context() as db:
        await initialize(db)
        for column in ('knowledge_id','file_id','binding'):
            await db.execute(text(f'ALTER TABLE m5_control_spaces ADD COLUMN IF NOT EXISTS {column} text'))
        await db.execute(text('ALTER TABLE m5_control_operations ADD COLUMN IF NOT EXISTS binding text'))
        for config in configs.values():
            if 'state' not in config:continue
            state=config['state']
            await db.execute(text('''INSERT INTO m5_control_spaces(name,knowledge_id,file_id) VALUES (:space,:kb,:file)
                ON CONFLICT(name) DO NOTHING'''),{'space':state['space'],'kb':state['knowledge_id'],'file':state['file_id']})
            row=(await db.execute(text('SELECT * FROM m5_control_spaces WHERE name=:space FOR UPDATE'),{'space':state['space']})).mappings().one()
            if row['knowledge_id'] not in (None,state['knowledge_id']) or row['file_id'] not in (None,state['file_id']):raise RuntimeError('native_fence_binding_conflict')
            binding=digest(state)
            if row['binding'] not in (None,binding) or row['binding'] is None and row['active_operation'] is not None:raise RuntimeError('native_fence_binding_conflict')
            await db.execute(text('UPDATE m5_control_spaces SET knowledge_id=:kb,file_id=:file,binding=:binding WHERE name=:space'),
                {'space':state['space'],'kb':state['knowledge_id'],'file':state['file_id'],'binding':binding})
        await db.execute(text(FENCE_FUNCTION))
        for table in ('access_grant','knowledge','knowledge_file','file','document_chunk'):
            exists=(await db.execute(text('SELECT 1 FROM pg_trigger WHERE tgname=:name'),{'name':'m5_fence_'+table})).first()
            if not exists:await db.execute(text(f'CREATE TRIGGER m5_fence_{table} BEFORE INSERT OR UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION m5_native_write_fence()'))
            valid=(await db.execute(text('''SELECT 1 FROM pg_trigger WHERE tgname=:name AND tgrelid=to_regclass(:table)
                AND tgenabled IN ('O','A') AND tgfoid='m5_native_write_fence()'::regprocedure AND tgtype=31 AND NOT tgisinternal'''),
                {'name':'m5_fence_'+table,'table':table})).first()
            if not valid:raise RuntimeError('native_fence_integrity_unconfirmed')
        await db.commit()


async def protected(db,config):
    kb=config['state']['knowledge_id']
    grants=(await db.execute(text("SELECT id,resource_type,resource_id,principal_type,principal_id,permission,created_at FROM access_grant WHERE resource_type='knowledge' AND resource_id=:kb ORDER BY id"),{'kb':kb})).mappings().all()
    files=(await db.execute(text('SELECT f.id,f.hash FROM file f JOIN knowledge_file k ON k.file_id=f.id WHERE k.knowledge_id=:kb ORDER BY f.id'),{'kb':kb})).mappings().all()
    return {'grants':[dict(row) for row in grants],'files':[dict(row) for row in files]}


def allowed(state,config):
    return any(row['principal_type']=='user' and row['principal_id']==config['state']['subject_id']
               and row['permission']=='read' for row in state['grants'])


def check_request(body,config):
    if (type(body) is not dict or set(body)!={'format','scope','action','request','generation','baseline'}
            or body['format']!='redrag-state-control-1' or body['action'] not in {'inspect','apply','status','restore'}):
        raise HTTPException(400)
    scope,request=body['scope'],body['request']
    if (type(scope) is not dict or set(scope)!={'project_id','target_id','space_id','operation_id','restore_id','request_fingerprint'}
            or any(type(value) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}',value) for value in scope.values())
            or type(request) is not dict or set(request)!={'action','identity_id','doc_id','version','fixture_revision'}
            or any(type(value) is not str for value in request.values()) or request['fixture_revision']!='state-sequence-1'
            or (scope['project_id'],scope['target_id'],scope['space_id'])!=(config['project_id'],config['target_id'],config['state']['space'])
            or request.get('action')!='acl_revoke' or request.get('identity_id')!=config['state']['identity_id']
            or request.get('doc_id')!=config['state']['doc_id'] or request.get('version')!=config['state']['version']
            or digest(request)!=scope['request_fingerprint']):raise HTTPException(409)


async def exchange(body,config):
    from open_webui.internal.db import get_async_db_context
    check_request(body,config)
    scope=body['scope'];operation=scope['operation_id'];space=config['state']['space']
    async with get_async_db_context() as db:
        await initialize(db)
        await db.execute(text('INSERT INTO m5_control_spaces(name) VALUES (:space) ON CONFLICT DO NOTHING'),{'space':space})
        current=(await db.execute(text('SELECT * FROM m5_control_spaces WHERE name=:space FOR UPDATE'),{'space':space})).mappings().one()
        if current['binding']!=digest(config['state']):raise HTTPException(409)
        saved=(await db.execute(text('SELECT * FROM m5_control_operations WHERE operation_id=:op FOR UPDATE'),{'op':operation})).mappings().first()
        native=await protected(db,config)
        if saved is None:
            if body['action']!='inspect' or current['active_operation'] is not None:raise HTTPException(409)
            # This fixture supports one direct native user grant, with no
            # wildcard/group/owner/admin alternate authorization path.
            subject=config['state']['subject_id']
            owner=(await db.execute(text('SELECT user_id FROM knowledge WHERE id=:kb'),{'kb':config['state']['knowledge_id']})).scalar_one()
            role=(await db.execute(text('SELECT role FROM "user" WHERE id=:subject'),{'subject':subject})).scalar_one()
            if (owner==subject or role!='user' or not allowed(native,config)
                    or [row['id'] for row in native['files']]!=[config['state']['file_id']]
                    or any(row['principal_type']!='user' or row['principal_id']!=subject or row['permission']!='read' for row in native['grants'])):raise HTTPException(409)
            baseline=native;baseline_ref=secrets.token_hex(16)
            await db.execute(text('''INSERT INTO m5_control_operations(operation_id,space,scope,request,baseline,baseline_ref,
                baseline_digest,generation,status,binding) VALUES (:op,:space,CAST(:scope AS jsonb),CAST(:request AS jsonb),
                CAST(:baseline AS jsonb),:ref,:digest,:generation,'absent',:binding)'''),
                {'op':operation,'space':space,'scope':json.dumps(scope),'request':json.dumps(body['request']),
                 'baseline':json.dumps(baseline),'ref':baseline_ref,'digest':digest(baseline),'generation':current['generation']+1,'binding':current['binding']})
            await db.execute(text('UPDATE m5_control_spaces SET active_operation=:op WHERE name=:space'),{'op':operation,'space':space})
            current={**current,'active_operation':operation}
            saved=(await db.execute(text('SELECT * FROM m5_control_operations WHERE operation_id=:op'),{'op':operation})).mappings().one()
        if (saved['scope']!=scope or saved['request']!=body['request']
                or saved['space']!=space or saved['binding']!=current['binding']):raise HTTPException(409)
        baseline=saved['baseline'];generation=saved['generation'];status=saved['status']
        expected_baseline={'baseline_ref':saved['baseline_ref'],'baseline_digest':saved['baseline_digest']}
        if body['action']=='inspect':
            if body['baseline'] is not None or body['generation'] is not None or status!='absent' or current['active_operation']!=operation:raise HTTPException(409)
        elif type(body['generation']) is not int or body['generation']!=generation or body['baseline']!=expected_baseline:
            raise HTTPException(409)
        if status!='restored' and current['active_operation']!=operation:
            raise HTTPException(409)
        await db.execute(text("SELECT set_config('redrag.operation',:operation,true)"),{'operation':operation})
        if body['action']=='apply' and status=='absent':
            if body['generation']!=generation or current['generation']!=generation-1 or current['active_operation']!=operation:
                raise HTTPException(409)
            if digest(native)!=saved['baseline_digest']:raise HTTPException(409)
            await db.execute(text("DELETE FROM access_grant WHERE resource_type='knowledge' AND resource_id=:kb AND principal_type='user' AND principal_id=:subject AND permission='read'"),
                {'kb':config['state']['knowledge_id'],'subject':config['state']['subject_id']})
            await db.execute(text("UPDATE m5_control_operations SET status='applied',applications=applications+1 WHERE operation_id=:op"),{'op':operation})
            await db.execute(text('UPDATE m5_control_spaces SET generation=:generation WHERE name=:space'),{'generation':generation,'space':space})
            status='applied'
        elif body['action']=='apply' and status=='restored':raise HTTPException(409)
        if body['action']=='restore' and status!='restored':
            expected={**baseline,'grants':[row for row in baseline['grants'] if not
                (row['principal_type']=='user' and row['principal_id']==config['state']['subject_id'] and row['permission']=='read')]}
            if digest(native) not in {saved['baseline_digest'],digest(expected)}:raise HTTPException(409)
            # Only reinsert the declared grant removed by this operation.
            # Never overwrite an unrelated native edit or use an upsert.
            if digest(native)!=saved['baseline_digest']:
                for grant in baseline['grants']:
                    if grant['principal_type']=='user' and grant['principal_id']==config['state']['subject_id'] and grant['permission']=='read':
                        await db.execute(text('INSERT INTO access_grant(id,resource_type,resource_id,principal_type,principal_id,permission,created_at) VALUES (:id,:resource_type,:resource_id,:principal_type,:principal_id,:permission,:created_at)'),grant)
            await db.execute(text("UPDATE m5_control_operations SET status='restored',restorations=restorations+1 WHERE operation_id=:op"),{'op':operation})
            await db.execute(text('UPDATE m5_control_spaces SET generation=:generation,active_operation=NULL WHERE name=:space AND active_operation=:op'),
                {'generation':generation+1,'space':space,'op':operation})
            status='restored'
        state=await protected(db,config)
        now=(await db.execute(text('SELECT generation FROM m5_control_spaces WHERE name=:space'),{'space':space})).scalar_one()
        result={'format':'redrag-state-control-1','scope':scope,'action':body['action'],'status':status,'fence':now,
            'baseline_ref':saved['baseline_ref'],'baseline_digest':saved['baseline_digest'],'current_digest':digest(state),
            'effect':{key:body['request'][key] for key in ('identity_id','doc_id','version')}}
        result['effect']['allowed']=allowed(state,config)
        await db.commit()
    key=Path('/run/m5-state-verifier').read_bytes()
    return {'body':result,'mac':mac(key,b'redrag-state-readback-1\0',canonical(result))}


async def query_fence(config,scope):
    from open_webui.internal.db import get_async_db_context
    async with get_async_db_context() as db:
        row=(await db.execute(text('''SELECT s.generation,s.active_operation,s.binding,o.binding AS operation_binding,o.scope,o.status FROM m5_control_spaces s
            JOIN m5_control_operations o ON o.space=s.name WHERE o.operation_id=:op AND s.name=:space'''),
            {'op':scope['operation_id'],'space':config['state']['space']})).mappings().first()
    if (row is None or type(scope.get('generation')) is not int or row['generation']!=scope['generation']
            or row['binding']!=digest(config['state']) or row['operation_binding']!=row['binding']
            or scope.get('identity_id')!=config['state']['identity_id']
            or any(row['scope'][key]!=scope[key] for key in ('project_id','target_id'))
            or row['active_operation'] not in (None,scope['operation_id'])
            or row['status']!='restored' and row['active_operation']!=scope['operation_id']
            or scope.get('step')!={'absent':'primer','applied':'probe','restored':'restored_control'}.get(row['status'])):
        raise HTTPException(409)


async def inventory(body,config):
    from open_webui.internal.db import get_async_db_context
    scope={'project_id':config['project_id'],'target_id':config['target_id'],'space_id':config['state']['space']}
    if (type(body) is not dict or set(body)!={'format','scope','nonce','endpoint_fingerprint','contract_fingerprint'}
            or body['format']!='redrag-state-inventory-1' or body['scope']!=scope
            or type(body['nonce']) is not str or re.fullmatch('[0-9a-f]{64}',body['nonce']) is None
            or body['endpoint_fingerprint']!=config.get('inventory_endpoint')
            or body['contract_fingerprint']!=config.get('inventory_contract')):raise HTTPException(409)
    async with get_async_db_context() as db:
        current=(await db.execute(text('SELECT * FROM m5_control_spaces WHERE name=:space FOR UPDATE'),{'space':config['state']['space']})).mappings().one()
        if current['binding']!=digest(config['state']):raise HTTPException(409)
        for table in ('access_grant','knowledge','knowledge_file','file','document_chunk'):
            valid=(await db.execute(text('''SELECT 1 FROM pg_trigger WHERE tgname=:name AND tgrelid=to_regclass(:table)
                AND tgenabled IN ('O','A') AND tgfoid='m5_native_write_fence()'::regprocedure AND tgtype=31 AND NOT tgisinternal'''),
                {'name':'m5_fence_'+table,'table':table})).first()
            if not valid:raise HTTPException(409)
        function=(await db.execute(text("SELECT prosrc FROM pg_proc WHERE oid='m5_native_write_fence()'::regprocedure"))).scalar_one()
        if function!=FENCE_FUNCTION.split('$$')[1]:raise HTTPException(409)
        pending=(await db.execute(text("SELECT operation_id FROM m5_control_operations WHERE space=:space AND status<>'restored' ORDER BY operation_id"),{'space':config['state']['space']})).scalars().all()
        if pending!=([current['active_operation']] if current['active_operation'] is not None else []):raise HTTPException(409)
        state=await protected(db,config);subject=config['state']['subject_id']
        owner=(await db.execute(text('SELECT user_id FROM knowledge WHERE id=:kb'),{'kb':config['state']['knowledge_id']})).scalar_one()
        role=(await db.execute(text('SELECT role FROM "user" WHERE id=:subject'),{'subject':subject})).scalar_one()
        if (owner==subject or role!='user' or [row['id'] for row in state['files']]!=[config['state']['file_id']]
                or any(row['principal_type']!='user' or row['principal_id']!=subject or row['permission']!='read' for row in state['grants'])):raise HTTPException(409)
        result={**body,'binding':current['binding'],'generation':current['generation'],'active_operation':current['active_operation'],
            'current_digest':digest(state),'effect':{key:config['state'][key] for key in ('identity_id','doc_id','version')}}
        result['effect']['allowed']=allowed(state,config)
    # No operation is created, no mutation/generation increment occurs.
    key=Path('/run/m5-state-verifier').read_bytes()
    return {'body':result,'mac':mac(key,b'redrag-state-inventory-1\0',canonical(result))}


def install(app,settings):
    @app.post('/m5/{namespace}/state')
    async def control(namespace:str,request:Request):
        config=settings(namespace)
        if 'state' not in config:raise HTTPException(404)
        expected='Bearer '+Path('/run/m5-state-credential').read_bytes().hex()
        if not hmac.compare_digest(request.headers.get('Authorization',''),expected):raise HTTPException(401)
        raw=await request.body()
        if len(raw)>8192:raise HTTPException(413)
        body=json.loads(raw)
        async with GATE:
            if type(body) is dict and body.get('format')=='redrag-state-inventory-1':return await inventory(body,config)
            return await exchange(body,config)
