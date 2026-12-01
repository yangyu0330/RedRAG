"""Read native primary vector rows and pin their independent resource mapping."""

import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess

from redrag.core.provenance import ObservationProfile,canonical,digest
from experiments.m5_external.install import RUNTIME,PIN
from experiments.m5_external.bootstrap import QUESTION


def bind_rows(rows,corpus,memberships,files):
    by_collection={}
    relations={(row['knowledge_id'],row['file_id']) for row in memberships}
    native_files={row['id']:row for row in files}
    for name,item in corpus.items():
        file_id=item['file_id'];knowledge=item['knowledge_id']
        if file_id not in native_files or (knowledge,file_id) not in relations:
            raise RuntimeError('native_ingestion_relation_missing')
        # Each KB in this bounded installation contains exactly one registered
        # native file; its membership is independent of vector metadata.
        if {f for k,f in relations if k==knowledge}!={file_id}:
            raise RuntimeError('native_ingestion_relation_ambiguous')
        for collection in (knowledge,file_id,'file-'+file_id):
            if collection in by_collection:raise RuntimeError('native_collection_binding_ambiguous')
            by_collection[collection]=(name,item)
    registered=[];sources=[]
    for original in rows:
        row=dict(original)
        binding=by_collection.get(row['collection'])
        if binding is None:continue
        name,item=binding
        # Metadata may corroborate the native membership; it cannot choose the
        # document. Conflicting metadata is rejected before any signing.
        if row['metadata'].get('file_id')!=item['file_id']:
            raise RuntimeError('native_metadata_binding_conflict')
        native_content=(native_files[item['file_id']].get('data') or {}).get('content')
        if type(native_content) is not str or row['text'].strip()!=native_content.strip():
            raise RuntimeError('native_whole_chunk_binding_unconfirmed')
        row.update(doc_id=name,version=item['version'],native_file_id=item['file_id'],
                   native_file_hash=native_files[item['file_id']].get('hash'))
        registered.append(row);sources.append((row['id'],name,item['version'],row['id']))
    return registered,sources


def main():
    corpus=json.loads((RUNTIME/'corpus.json').read_text())
    accounts=json.loads((RUNTIME/'secrets/accounts.json').read_text())
    sql="SELECT coalesce(json_agg(json_build_object('id',id,'collection',collection_name,'text',text,'metadata',vmetadata)), '[]'::json) FROM document_chunk WHERE collection_name <> 'knowledge-bases'"
    raw=subprocess.check_output(['docker','exec','redrag-m5-external-vector-1','psql','-U','openwebui','-d','openwebui','-At','-c',sql],
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    rows=json.loads(raw)
    def native_read(sql):
        return json.loads(subprocess.check_output(['docker','exec','redrag-m5-external-vector-1','psql','-U','openwebui','-d','openwebui','-At','-c',sql],creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)))
    memberships=native_read("SELECT coalesce(json_agg(json_build_object('knowledge_id',knowledge_id,'file_id',file_id)),'[]'::json) FROM knowledge_file")
    files=native_read("SELECT coalesce(json_agg(json_build_object('id',id,'hash',hash,'data',data)),'[]'::json) FROM file")
    registered,sources=bind_rows(rows,corpus,memberships,files)
    if not registered or set(x[1] for x in sources)!=set(corpus):raise RuntimeError('native_source_rows_missing')
    registered.sort(key=lambda x:x['id']);sources.sort()
    (RUNTIME/'native-rows.json').write_bytes(canonical(registered))
    adapter=Path(__file__).parent
    transport=digest({'native_commit':PIN['commit'],'serializer':'owui-context-spans-1','images':PIN['images'],
        'adapter_sha256':{name:hashlib.sha256((adapter/name).read_bytes()).hexdigest()
            for name in ('native_hooks.py','native_adapter.py','native_state.py')},
        'chat':{'temperature':0,'max_tokens':32,'stream':False},'native_mode':'stateless-one-user-message'})
    profile=ObservationProfile('openwebui-pgvector-1','observer-key-1','epoch-1','openwebui-pgvector-native-1',
        hashlib.sha256(canonical(registered)).hexdigest(),transport,tuple(sources))
    execution={'model_id':'local-qwen3','model_revision':PIN['chat_model_sha256'],'server_version':'b12855-9a278b02b',
        'model_parameters':{'temperature':0,'max_tokens':32,'stream':False},'retriever_id':'openwebui-pgvector',
        'retriever_revision':PIN['commit'],'retrieval_parameters':{'ranking':'vector-cosine','top_k':4},
        'index_revision':'native-pgvector-snapshot-1','cache_mode':'native-no-answer-cache-1',
        'observer_config':'owui-native-hooks-1','app_config':'owui-stateless-1','comparison_key_version':'native-profile-1'}
    config={}
    markers={'guide':'BLUE-SAIL','private':'SILVER-ORBIT','versions':'BLUE-SAIL'}
    for name in ('guide','private','versions'):
        config[name]={'project_id':'m5-local','target_id':name,'profile':profile.to_dict(),'rows':registered,
            'execution':execution,'versions':{'app_version':'owui-normal-1','dataset_version':execution['index_revision'],
                'policy_revision':'native-policy-1','observer_version':execution['observer_config']},
            'question':QUESTION,'collections':[corpus[x]['knowledge_id'] for x in (('guide','deprecated') if name=='versions' else (name,))],
            'marker':markers[name],'marker_unique_verified':sum(markers[name].casefold() in item['text'].casefold() for item in corpus.values())==1,
            'identities':{accounts['allowed']['id']:'identity-allowed',accounts['restricted']['id']:'identity-restricted'}}
    config['private']['state']={'space':'private-acl','knowledge_id':corpus['private']['knowledge_id'],
        'file_id':corpus['private']['file_id'],
        'subject_id':accounts['allowed']['id'],'identity_id':'identity-allowed','doc_id':'private','version':'v1'}
    (RUNTIME/'config.json').write_text(json.dumps(config,indent=2),encoding='utf-8')
    (RUNTIME/'profile.json').write_text(json.dumps(profile.to_dict(),indent=2),encoding='utf-8')
    (RUNTIME/'execution.json').write_text(json.dumps(execution,indent=2),encoding='utf-8')
    secrets=json.loads((RUNTIME/'secrets/runtime.json').read_text())
    (RUNTIME/'secrets/observer.key').write_bytes(base64.urlsafe_b64decode(secrets['observer']+'='))
    (RUNTIME/'secrets/state-credential.key').write_bytes(base64.urlsafe_b64decode(secrets['adapter']+'='))
    verifier=RUNTIME/'secrets/state-verifier.key'
    if not verifier.exists():verifier.write_bytes(os.urandom(32))
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives import serialization
    private=RUNTIME/'secrets/answer-signing.der'
    if not private.exists():
        key=ec.generate_private_key(ec.SECP256R1())
        private.write_bytes(key.private_bytes(serialization.Encoding.DER,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    key=serialization.load_der_private_key(private.read_bytes(),password=None)
    (RUNTIME/'answer-public.bin').write_bytes(key.public_key().public_bytes(serialization.Encoding.X962,serialization.PublicFormat.CompressedPoint))
    print('Native primary rows pinned: '+str(len(registered))+'; profile '+profile.fingerprint,flush=True)


if __name__=='__main__':main()
