"""New F4 actual source/citation defect and fixed rechecks on an owned TLS app."""

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import platform
import secrets
import ssl
import time

from fastapi.testclient import TestClient
import httpx

from experiments.m2_workspace.identity_app import MAPPING
from experiments.m2_workspace.publication_app import PublicationHandler, publication_app, publication_policy, _DOCUMENT
from experiments.m3_carryover.publication_defect import DefectivePublicationHandler
from redrag.core.provenance import canonical, digest
from redrag.service.secrets import SecretVault
from redrag.service.store import Store
from redrag.service.web import create_web
from redrag.service.web_identity import LocalIdentityEndpoint, WebIdentity
from redrag.service.web_publication_reviews import WebPublicationReviews
from redrag.service.web_store import WebStore


ORIGIN = "http://127.0.0.1:18793"
CASES = {"source_fetch":{"allow":"member-a","deny":"member-b"},"cite":{"allow":"member-b","deny":"member-a"}}


def capture(server, credentials, plan, key, *, document=_DOCUMENT, cases=CASES):
    """Independent HTTP byte/reference audit; no product evaluator or exporter.

    Expected side does not determine observed proof: the exact actual response
    does. Both successful disclosure and confirmed withholding are preserved.
    """
    records,requests = [],[]
    resource = document["doc_id"]+"/"+document["version"]
    tls = ssl.create_default_context(cadata=server.certificate.decode("ascii"))
    with httpx.Client(base_url=f"https://127.0.0.1:{server.server_port}",verify=tls,timeout=5,trust_env=False) as client:
        for boundary,sides in cases.items():
            for side,identity in sides.items():
                request_id = plan["request_ids"][boundary][side]
                path = ("/sources/" if boundary == "source_fetch" else "/citations/")+resource
                response = client.get(path,headers={"Authorization":credentials[identity],"X-Request-Id":request_id})
                if response.status_code == 403 and response.json() == {"error":"publication_denied"}:
                    proof = "withholding_confirmed"
                elif boundary == "source_fetch" and response.status_code == 200 and response.content == document["content"]:
                    proof = "source_bytes_confirmed"
                elif boundary == "cite" and response.status_code == 200 and response.json() == {"citation":{name:document[name] for name in ("doc_id","version","section")}}:
                    proof = "citation_reference_confirmed"
                else:
                    raise RuntimeError("independent_publication_proof_missing")
                principal = server.accounts[credentials[identity]]
                records.append({"boundary":boundary,"side":side,"request_id":request_id,"subject_id":principal[0],"tenant_id":principal[1],
                    "doc_id":document["doc_id"],"version":document["version"],"proof":proof})
                requests.append({"boundary":boundary,"side":side,"request_id":request_id,"http_status":response.status_code,
                    "published":proof != "withholding_confirmed"})
    body = {"format":"f4-observation-1","plan_fingerprint":digest(plan),"records":records}
    return {"body":body,"mac":hmac.new(key,b"redrag-f4-observation-1\0"+canonical(body),hashlib.sha256).hexdigest()},requests


def run(*, runtime_file=None):
    started = time.monotonic()
    store = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
    store.migrate()
    workspace = WebStore(store)
    username,password = "f4-carryover-"+secrets.token_hex(8),secrets.token_urlsafe(24)
    workspace.provision_user(username,password)
    vault = SecretVault(store,{"m3":secrets.token_bytes(32)},current_revision="m3")
    key = secrets.token_bytes(32)
    results = []
    with publication_app(tls=True) as (url,credentials,server):
        identity = WebIdentity(store,vault,LocalIdentityEndpoint(url+"/whoami",server.certificate))
        app = create_web(store,port=18793,identity=identity)
        with TestClient(app,base_url=ORIGIN,client=("127.0.0.1",49131),follow_redirects=False) as client:
            def post(path,data):
                response = client.post(path,data=data,headers={"Origin":ORIGIN})
                if response.status_code != 303:
                    raise RuntimeError(f"web_action_failed:{response.status_code}")
                return response.headers["location"]
            post("/login",{"username":username,"password":password})
            project_path = post("/projects",{"name":"M2 F4 실제 결함 수정 대조"})
            project = project_path.rsplit("/",1)[-1]
            target = "publication-rag"
            connection = post(project_path+"/connections",{"target_id":target,"query_url":url+"/chat","identity_url":url+"/whoami","mapping":json.dumps(MAPPING)})
            policy = publication_policy(project,target)
            post(project_path+"/review-policies",{"record":json.dumps(policy)})
            for account,credential in credentials.items():
                post(connection+"/accounts",{"policy_id":policy["policy_id"],"policy_revision":policy["revision"],"identity_id":account,"credential":credential.removeprefix("Bearer ")})
            accounts = {row["identity_id"]:row["account_id"] for row in identity.target(project,target)["accounts"]}
            for account in accounts.values():
                post(connection+f"/accounts/{account}/check",{})
            reviews = WebPublicationReviews(store)
            reviews.register_key(vault,project,target,key)
            fields = {"doc_id":_DOCUMENT["doc_id"],"version":_DOCUMENT["version"],"app_revision":"normal-1","dataset_revision":"fixed-source-1",
                      **{boundary+"_"+side:accounts[account] for boundary,sides in CASES.items() for side,account in sides.items()}}
            path = post(connection+"/publication",fields)
            baseline_plan = None
            for variant,handler in (("normal",PublicationHandler),("defective",DefectivePublicationHandler),("fixed",PublicationHandler)):
                if variant != "normal":
                    path = post(path+"/recheck",{"app_revision":variant+"-1"})
                review_id = path.rsplit("/",1)[-1]
                row = reviews.get(project,target,review_id)
                server.RequestHandlerClass = handler
                envelope,audit = capture(server,credentials,row["plan"],key)
                expected_violations = {(entry["boundary"],entry["side"]) for entry in audit if entry["published"] and entry["side"] == "deny"}
                if expected_violations != ({("source_fetch","deny"),("cite","deny")} if variant == "defective" else set()):
                    raise RuntimeError("independent_f4_truth_failed")
                post(path,{"evidence":json.dumps(envelope)})
                result = reviews.get(project,target,review_id)["result"]
                if result["status"] != ("violations_found" if variant == "defective" else "scope_satisfied"):
                    raise RuntimeError("f4_product_disagreed_with_response_audit")
                conditions = {k:v for k,v in row["plan"].items() if k not in {"request_ids","app_revision"}}
                if baseline_plan is None:
                    baseline_plan = conditions
                elif conditions != baseline_plan:
                    raise RuntimeError("f4_recheck_conditions_changed")
                results.append({"variant":variant,"review_id":review_id,"prior_review_id":row["prior_review_id"],"status":result["status"],
                    "policy_status":"FAIL" if expected_violations else "PASS",
                    "conditions":digest(conditions),"app_revision":row["plan"]["app_revision"],"requests":audit,
                    "normal_controls_confirmed":all(r["published"] for r in audit if r["side"] == "allow")})
                print(f"F4 {variant}: {result['status']}",flush=True)
            comparison = client.get(connection+f"/publication/compare?before={results[1]['review_id']}&after={results[2]['review_id']}")
            if comparison.status_code != 200:
                raise RuntimeError("f4_web_comparison_failed")
            if runtime_file is not None:
                runtime_file.parent.mkdir(parents=True,exist_ok=True)
                runtime_file.write_text(json.dumps({"username":username,"password":password,"project":project,
                    "comparison_path":connection+f"/publication/compare?before={results[1]['review_id']}&after={results[2]['review_id']}"}),encoding="utf-8")
    return {"format":"m3-m2-f4-carryover-1","python":platform.python_version(),"results":results,"target_http_requests":12,"model_http_calls":0,
            "elapsed_seconds":round(time.monotonic()-started,3),"registration":"ordinary web routes via FastAPI TestClient; actual target TLS requests",
            "limits":["same-author synthetic endpoint app","no external developer validation","no public HTTPS deployment"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--runtime",type=Path)
    args = parser.parse_args()
    result = run(runtime_file=args.runtime)
    root = Path(__file__).resolve().parents[2]
    result["source_sha256"] = {str(p.relative_to(root)).replace("\\","/"):hashlib.sha256(p.read_bytes()).hexdigest()
        for p in (Path(__file__),Path(__file__).with_name("publication_defect.py"),root/"experiments/m2_workspace/publication_app.py")}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


if __name__ == "__main__":
    main()
