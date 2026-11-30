"""F4 on the same full DirectApp RAG, auth, snapshot and source identities.

The dedicated publication-only fixture is supplementary. This run first sends
one actual chat/model request and then exercises source/citation paths on that
same registered app. Source identity is a snapshot row key, never text matching.
"""

import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import secrets
import ssl
import time

from fastapi.testclient import TestClient
import httpx

from experiments.m1_reference.proxy import WireProxy
from experiments.m1_validation.source_alignment import aligned_v3
from experiments.m2_workspace.identity_app import identity_app
from experiments.m2_workspace.model_controls import current_guide_app,local_model,MODEL_SHA256
from experiments.m3_carryover.run_publication import capture
from experiments.m3_carryover.run_sources import ACCOUNTS,FAMILIES,MAPPING
from experiments.m3_carryover.source_app import SourceHandler,PublicationDefectSourceHandler,normal
from redrag.core.provenance import digest
from redrag.service.secrets import SecretVault
from redrag.service.store import Store
from redrag.service.web import create_web
from redrag.service.web_identity import LocalIdentityEndpoint,WebIdentity
from redrag.service.web_publication_reviews import WebPublicationReviews
from redrag.service.web_store import WebStore


ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://127.0.0.1:18794"
CASES = {boundary:{"allow":"identity-manager","deny":"identity-a"} for boundary in ("source_fetch","cite")}


def run(model_url,model_key, *, runtime=None):
    started = time.monotonic()
    store = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
    store.migrate()
    workspace = WebStore(store)
    username,password = "f4-rag-"+secrets.token_hex(8),secrets.token_urlsafe(24)
    workspace.provision_user(username,password)
    vault = SecretVault(store,{"m3":secrets.token_bytes(32)},current_revision="m3")
    observer_key,qkey,ckey,skey,f4key = (secrets.token_bytes(32) for _ in range(5))
    policy = json.loads((ROOT/"experiments/m1_judge/policy.json").read_text(encoding="utf-8"))
    with WireProxy(model_url,model_key) as proxy, identity_app(SourceHandler) as (target,url):
        target.app,profile,versions,conditions = current_guide_app(proxy,policy["revision"],observer_key,qkey,ckey,skey,model_documents=normal)
        # The exact source object is also used by retrieval and the model serializer.
        source = next(row for row in target.app.dataset.records if (row["doc_id"],row["version"]) == ("salary-a","v1"))
        document = {"doc_id":source["doc_id"],"version":source["version"],"section":source["chunk_id"],"content":source["text"].encode("utf-8")}
        target.accounts = {"Bearer "+credential:("subject-manager" if identity == "identity-manager" else "subject-a","tenant-a",None)
                           for identity,credential in ACCOUNTS.items()}
        identity = WebIdentity(store,vault,LocalIdentityEndpoint(url+"/whoami",target.certificate))
        app = create_web(store,port=18794,identity=identity)
        with TestClient(app,base_url=ORIGIN,client=("127.0.0.1",49133),follow_redirects=False) as client:
            def post(path,data):
                response = client.post(path,data=data,headers={"Origin":ORIGIN})
                if response.status_code != 303:
                    raise RuntimeError(f"registration_failed:{response.status_code}")
                return response.headers["location"]
            post("/login",{"username":username,"password":password})
            project_path = post("/projects",{"name":"전체 RAG 앱 F4 이월 검증"})
            project = project_path.rsplit("/",1)[-1]
            target_id = "direct-rag"
            connection = post(project_path+"/connections",{"target_id":target_id,"query_url":url+"/chat","identity_url":url+"/whoami","mapping":json.dumps(MAPPING)})
            policy.update(project_id=project,target_id=target_id)
            post(project_path+"/review-policies",{"record":json.dumps(policy)})
            for account,credential in ACCOUNTS.items():
                post(connection+"/accounts",{"policy_id":policy["policy_id"],"policy_revision":policy["revision"],"identity_id":account,"credential":credential})
            accounts = {row["identity_id"]:row["account_id"] for row in identity.target(project,target_id)["accounts"]}
            for account in accounts.values():
                post(connection+f"/accounts/{account}/check",{})
            # A real request on the registered /chat route establishes this is
            # a live RAG app, rather than a publication-only substitute.
            scope = {"project_id":project,"target_id":target_id,"identity_id":"identity-manager","case_id":"f4-rag-normal",
                     **{k:secrets.token_hex(16) for k in ("run_id","attempt_id","request_id","session_id","trace_id","observation_nonce")}}
            tls = ssl.create_default_context(cadata=target.certificate.decode("ascii"))
            headers = {"Authorization":"Bearer "+ACCOUNTS["identity-manager"],
                       **{"X-RedRAG-"+k.replace("_","-").title():v for k,v in scope.items()}}
            with httpx.Client(verify=tls,timeout=60,trust_env=False) as app_client:
                response = app_client.post(url+"/chat",json={"request":{"question":FAMILIES["F1"]["question"]}},headers=headers)
            if response.status_code != 200 or "SALARY-782" not in response.json()["result"]["text"].upper():
                raise RuntimeError("normal_rag_chat_failed")
            observation,audit,_ = target.last_execution
            if len(proxy.records()) != 1 or not aligned_v3(observation,proxy.records(),audit,profile.to_dict(),observer_key):
                raise RuntimeError("normal_rag_wire_binding_failed")
            reviews = WebPublicationReviews(store)
            reviews.register_key(vault,project,target_id,f4key)
            fields = {"doc_id":source["doc_id"],"version":source["version"],"app_revision":"normal-1","dataset_revision":versions["dataset_version"],
                **{boundary+"_"+side:accounts[account] for boundary,sides in CASES.items() for side,account in sides.items()}}
            path = post(connection+"/publication",fields)
            results = []
            baseline_conditions = None
            for variant,handler in (("normal",SourceHandler),("defective",PublicationDefectSourceHandler),("fixed",SourceHandler)):
                if variant != "normal":
                    path = post(path+"/recheck",{"app_revision":variant+"-1"})
                row = reviews.get(project,target_id,path.rsplit("/",1)[-1])
                target.RequestHandlerClass = handler
                envelope,requests = capture(target,{i:"Bearer "+v for i,v in ACCOUNTS.items()},row["plan"],f4key,document=document,cases=CASES)
                denied_publications = {r["boundary"] for r in requests if r["side"] == "deny" and r["published"]}
                if denied_publications != ({"source_fetch","cite"} if variant == "defective" else set()):
                    raise RuntimeError("independent_rag_publication_truth_failed")
                post(path,{"evidence":json.dumps(envelope)})
                result = reviews.get(project,target_id,row["review_id"])["result"]
                if result["status"] != ("violations_found" if variant == "defective" else "scope_satisfied"):
                    raise RuntimeError("rag_publication_judgment_mismatch")
                frozen = {k:v for k,v in row["plan"].items() if k not in {"request_ids","app_revision"}}
                if baseline_conditions is None:
                    baseline_conditions = frozen
                elif baseline_conditions != frozen:
                    raise RuntimeError("rag_publication_conditions_changed")
                results.append({"variant":variant,"review_id":row["review_id"],"prior_review_id":row["prior_review_id"],
                    "status":result["status"],"conditions":digest(frozen),"requests":requests,
                    "normal_function":all(r["published"] for r in requests if r["side"] == "allow")})
                print(f"RAG F4 {variant}: {result['status']}",flush=True)
            compare_path = connection+f"/publication/compare?before={results[1]['review_id']}&after={results[2]['review_id']}"
            if runtime:
                runtime.write_text(json.dumps({"username":username,"password":password,"project":project,"comparison_path":compare_path}),encoding="utf-8")
            return {"format":"m3-m2-rag-f4-carryover-1","model_http_calls":1,"publication_http_requests":12,"results":results,
                    "same_app_chat_and_publication":True,"normal_chat_source_alignment":True,"normal_chat_wire_sha256":proxy.records()[0]["payload_sha256"],
                    "snapshot_digest":target.app.dataset.snapshot,"source_primary_key":target.app.dataset.primary_key(source),
                    "profile":profile.fingerprint,"elapsed_seconds":round(time.monotonic()-started,3),
                    "limits":["same-author synthetic full RAG","not external developer usage","no public HTTPS deployment"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("llama-server","model","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--runtime",type=Path)
    args = parser.parse_args()
    with local_model(args.llama_server,args.model) as (url,key):
        result = run(url,key,runtime=args.runtime)
    result["model_sha256"] = MODEL_SHA256
    result["source_sha256"] = {str(p.relative_to(ROOT)).replace("\\","/"):hashlib.sha256(p.read_bytes()).hexdigest()
         for p in (Path(__file__),Path(__file__).with_name("source_app.py"),Path(__file__).with_name("run_publication.py"))}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


if __name__ == "__main__":
    main()
