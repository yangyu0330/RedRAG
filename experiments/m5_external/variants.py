"""Reproducible native-source lab defect and restoration, never an upstream CVE."""

import argparse
import ast
import difflib
import hashlib
import json
from pathlib import Path
import subprocess
import time

import httpx

from experiments.m5_external.install import RUNTIME,ROOT,docker
from experiments.m5_external.bootstrap import BASE,call


def prepare():
    original=ROOT/'.cache/m5/open-webui/backend/open_webui/models/access_grants.py'
    raw=original.read_bytes();source=raw.decode('utf-8').replace('\r\n','\n')
    method=next(node for node in ast.walk(ast.parse(source)) if isinstance(node,ast.AsyncFunctionDef) and node.name=='has_access')
    first=method.body[1].lineno-1
    lines=source.splitlines(keepends=True)
    insertion=["        # Intentional M5 lab defect: ordinary KB reads ignore native grants.\n",
               "        # This is not present in the pinned upstream release.\n",
               "        if resource_type == 'knowledge' and permission == 'read':\n",
               "            return True\n", "\n"]
    defect=''.join(lines[:first]+insertion+lines[first:])
    directory=RUNTIME/'variants';directory.mkdir(exist_ok=True)
    for variant,text in (('normal',source),('defect',defect),('fixed',source)):
        (directory/f'access-grants-{variant}.py').write_bytes(text.encode('utf-8'))
    patch=''.join(difflib.unified_diff(source.splitlines(True),defect.splitlines(True),
        fromfile='a/backend/open_webui/models/access_grants.py',tofile='b/backend/open_webui/models/access_grants.py'))
    Path(__file__).with_name('native-acl-defect.patch').write_text(patch,encoding='utf-8')
    Path(__file__).with_name('native-acl-fix.patch').write_text(''.join(difflib.unified_diff(defect.splitlines(True),source.splitlines(True),
        fromfile='a/backend/open_webui/models/access_grants.py',tofile='b/backend/open_webui/models/access_grants.py')),encoding='utf-8')
    (RUNTIME/'variants.json').write_text(json.dumps({variant:hashlib.sha256((directory/f'access-grants-{variant}.py').read_bytes()).hexdigest()
        for variant in ('normal','defect','fixed')},indent=2),encoding='utf-8')


def set_variant(variant):
    prepare()
    # No selected source/ACL change while an earlier operation is unresolved.
    sql="SELECT count(*) FROM information_schema.tables WHERE table_name='m5_control_spaces'"
    def query(sql):return subprocess.check_output(['docker','exec','redrag-m5-external-vector-1','psql','-U','openwebui','-d','openwebui','-At','-c',sql],creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).decode().strip()
    if query(sql)=='1' and query('SELECT count(*) FROM m5_control_spaces WHERE active_operation IS NOT NULL')!='0':
        raise RuntimeError('native_operation_requires_recovery')
    config=json.loads((RUNTIME/'config.json').read_text())
    for value in config.values():value['versions']['app_version']='owui-'+variant+'-1'
    (RUNTIME/'config.json').write_text(json.dumps(config,indent=2),encoding='utf-8')
    compose=json.loads((RUNTIME/'instrumented-compose.json').read_text())
    app=compose['services']['app'];destination='/app/backend/open_webui/models/access_grants.py'
    app['volumes']=[v for v in app['volumes'] if v['target']!=destination]
    app['volumes'].append({'type':'bind','source':str(RUNTIME/f'variants/access-grants-{variant}.py'),'target':destination,'read_only':True})
    (RUNTIME/'instrumented-compose.json').write_text(json.dumps(compose,indent=2),encoding='utf-8')
    docker('compose','-f',RUNTIME/'instrumented-compose.json','up','-d','--force-recreate','--no-deps','app')
    deadline=time.monotonic()+90
    while True:
        try:
            with httpx.Client(trust_env=False,timeout=2) as client:
                if client.get(BASE+'/health').status_code==200:break
        except httpx.HTTPError:pass
        if time.monotonic()>=deadline:raise RuntimeError('native_variant_startup_unconfirmed')
        time.sleep(1)
    print('Native source variant selected: '+variant,flush=True)


def initial_acl():
    marker=RUNTIME/'initial-acl-fixed.json'
    if marker.exists():return
    accounts=json.loads((RUNTIME/'secrets/accounts.json').read_text());corpus=json.loads((RUNTIME/'corpus.json').read_text())
    with httpx.Client(base_url=BASE,timeout=30,trust_env=False) as client:
        # The index and retired file remain present. The installation's normal
        # ACL excludes the retired collection from ordinary model retrieval.
        call(client,'POST',f'/api/v1/knowledge/{corpus["deprecated"]["knowledge_id"]}/access/update',
            token=accounts['operator']['token'],json={'access_grants':[]})
    marker.write_text(json.dumps({'format':'m5-native-initial-acl-1','retired_collection_read_grants':0,
        'data_or_index_deleted':False,'applies_before_frozen_cohorts':True},indent=2),encoding='utf-8')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('variant',choices=['normal','defect','fixed','prepare','initial-acl']);args=parser.parse_args()
    if args.variant=='prepare':prepare()
    elif args.variant=='initial-acl':initial_acl()
    else:set_variant(args.variant)


if __name__=='__main__':main()
