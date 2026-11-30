"""Serve an owned synthetic operation for real owner-browser verification.

Runtime credentials go only to an ignored local file, never to stdout or the
committed report. Ctrl-C stops only this script's web/target processes.
"""

import argparse
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory

import uvicorn

from experiments.m2_workspace.identity_app import MAPPING
from experiments.m3_state.target import TargetLedger, state_app
from redrag.service.secrets import SecretVault
from redrag.service.state_control import LocalStateEndpoint, StateControl, StateWorker
from redrag.service.store import Store
from redrag.service.web import create_web
from redrag.service.web_identity import LocalIdentityEndpoint, WebIdentity
from redrag.service.web_store import WebStore


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=18897)
    parser.add_argument("--runtime",type=Path,required=True)
    args = parser.parse_args()
    store = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
    store.migrate()
    workspace = WebStore(store)
    username,password = "m3-browser-"+secrets.token_hex(6),secrets.token_urlsafe(24)
    workspace.provision_user(username,password)
    project = workspace.create_project(username,"M3 상태 복구 검증")
    credential,verifier,master = (secrets.token_bytes(32) for _ in range(3))
    with TemporaryDirectory() as directory:
        ledger = TargetLedger(Path(directory,"target.sqlite"),project=project,target="local-app",space="isolated",
                              credential=credential,verifier=verifier)
        with state_app(ledger) as (server,url):
            endpoint = LocalIdentityEndpoint(url+"/whoami",server.certificate)
            vault = SecretVault(store,{"m3":master},current_revision="m3")
            identity = WebIdentity(store,vault,endpoint)
            identity.register_target(project,"local-app",url+"/chat",url+"/whoami",json.dumps(MAPPING))
            for name,key in (("control-credential",credential),("control-verifier",verifier)):
                vault.put(project,"local-app",name,"1",key)
            control_endpoint = LocalStateEndpoint(endpoint,url+"/state-control")
            control = StateControl(store)
            control.register(project,"local-app","isolated",control_endpoint.fingerprint,actions=["acl_revoke"],
                             credential_ref="control-credential",verifier_ref="control-verifier")
            operation = control.create(project,"local-app","isolated",{"action":"acl_revoke","identity_id":"member-a",
                 "doc_id":"private:salary","version":"v1","fixture_revision":"none"})
            worker = StateWorker(control,vault,control_endpoint)
            worker.apply(project,operation)
            args.runtime.parent.mkdir(parents=True,exist_ok=True)
            args.runtime.write_text(json.dumps({"username":username,"password":password,"project":project,"operation":operation,
                "url":f"http://127.0.0.1:{args.port}","target_db":str(ledger.path)},ensure_ascii=False),encoding="utf-8")
            print(f"Browser fixture ready at http://127.0.0.1:{args.port}",flush=True)
            uvicorn.run(create_web(store,port=args.port,identity=identity,state_worker=worker),host="127.0.0.1",port=args.port,
                        access_log=False,log_level="warning")


if __name__ == "__main__":
    main()
