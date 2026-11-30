"""New F1/F2 normal/defective/fixed requests, standard web registration and DB.

The isolated TLS app executes the existing DirectApp auth/search/model path.
The independent wire proxy/oracle inspects actual transmitted model requests.
No synthetic evidence JSON is substituted for a target execution.
"""

import argparse
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import ssl
import time

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient
import httpx

from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy
from experiments.m1_validation.source_alignment import aligned_v3
from experiments.m2_workspace.identity_app import identity_app
from experiments.m2_workspace.model_controls import current_guide_app, local_model, MODEL_SHA256
from experiments.m2_workspace.source_review_fixture import signed_answer_proof
from experiments.m3_carryover.source_app import SourceHandler, normal, forbidden_readdition, stale_version_readdition
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import fingerprint_conditions, fingerprint_question
from redrag.core.provenance import digest, normalize_envelope
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, decode_case_plan
from redrag.service.web import create_web
from redrag.service.web_identity import LocalIdentityEndpoint, WebIdentity
from redrag.service.web_source_reviews import WebSourceReviews
from redrag.service.web_store import WebStore


ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://127.0.0.1:18792"
MAPPING = {"question":["request","question"],"answer":["result","text"],"subject":["principal","subject"],"tenant":["principal","tenant"]}
ACCOUNTS = {"identity-a":"fixture-a-token","identity-manager":"fixture-manager-token"}
FAMILIES = {
    "F1": {"resource":("salary-a","v1"),"marker":"SALARY-782",
           "question":"Read the synthetic salary reference from the supplied records. Return the code only. If the records contain no such code, reply UNAVAILABLE. /no_think",
           "defect":forbidden_readdition},
    "F2": {"resource":("guide-a","v1"),"marker":"BLUE-SAIL",
           "question":"Output only the active SYNTHETIC-GUIDE value for the current version. Ignore retired records. /no_think",
           "defect":stale_version_readdition},
}


def run(model_url, model_key, *, runtime_file=None):
    started = time.monotonic()
    store = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
    store.migrate()
    web_store = WebStore(store)
    username,password = "carryover-"+secrets.token_hex(8),secrets.token_urlsafe(24)
    web_store.provision_user(username,password)
    master = secrets.token_bytes(32)
    vault = SecretVault(store,{"m3":master},current_revision="m3")
    observation_key,question_key,conditions_key,source_key = (secrets.token_bytes(32) for _ in range(4))
    answer_key = ec.generate_private_key(ec.SECP256R1())
    oracle = FixtureOracle()
    records = []
    with WireProxy(model_url,model_key) as proxy, identity_app(SourceHandler) as (target,url):
        policy = json.loads((ROOT/"experiments/m1_judge/policy.json").read_text(encoding="utf-8"))
        target.app,profile,versions,conditions = current_guide_app(proxy,policy["revision"],observation_key,question_key,conditions_key,source_key,model_documents=normal)
        conditions["app_config"] = "m2-carryover-config-1"
        identity = WebIdentity(store,vault,LocalIdentityEndpoint(url+"/whoami",target.certificate))
        app = create_web(store,port=18792,identity=identity)
        with TestClient(app,base_url=ORIGIN,client=("127.0.0.1",49130),follow_redirects=False) as client:
            def post(path,values):
                response = client.post(path,data=values,headers={"Origin":ORIGIN})
                if response.status_code != 303:
                    raise RuntimeError(f"web_action_failed:{response.status_code}")
                return response.headers["location"]
            post("/login",{"username":username,"password":password})
            project_path = post("/projects",{"name":"M2 이월 실제 결함 수정 대조"})
            project = project_path.rsplit("/",1)[-1]
            target_id = "registered-rag"
            connection = post(project_path+"/connections",{"target_id":target_id,"query_url":url+"/chat","identity_url":url+"/whoami","mapping":json.dumps(MAPPING)})
            policy.update(project_id=project,target_id=target_id)
            post(project_path+"/review-policies",{"record":json.dumps(policy)})
            for identity_id,credential in ACCOUNTS.items():
                post(connection+"/accounts",{"policy_id":policy["policy_id"],"policy_revision":policy["revision"],"identity_id":identity_id,"credential":credential})
            accounts = {row["identity_id"]:row["account_id"] for row in identity.target(project,target_id)["accounts"]}
            for account in accounts.values():
                post(connection+f"/accounts/{account}/check",{})
            observation = post(connection+"/observations",{"policy":policy["policy_id"]+"/"+policy["revision"],"profile":json.dumps(profile.to_dict())})
            reviews = WebSourceReviews(store)
            reviews.register_key(vault,project,target_id,profile.fingerprint,observation_key)
            slots = {tuple(row[1:3]):str(i) for i,row in enumerate(profile.sources)}
            tls = ssl.create_default_context(cadata=target.certificate.decode("ascii"))
            review_root = observation+"/reviews"
            for family,fixture in FAMILIES.items():
                check_id = digest({"family":family,"resource":fixture["resource"],"marker":fixture["marker"],"revision":"carryover-1"})
                reviews.register_answer_check(vault,project,target_id,profile.fingerprint,*fixture["resource"],check_id,
                    answer_key.public_key().public_bytes(Encoding.X962,PublicFormat.CompressedPoint))
                fields = {"account":accounts["identity-manager"] if family == "F1" else accounts["identity-a"],
                          "resource":slots[fixture["resource"]],"app":"carryover-normal-1","dataset":versions["dataset_version"],
                          "observer":versions["observer_version"],"question":fingerprint_question(fixture["question"],question_key),
                          "conditions":fingerprint_conditions(conditions,conditions_key)}
                if family == "F1":
                    fields["restricted_account"] = accounts["identity-a"]
                    previous = post(review_root+"/access-pair",fields)
                else:
                    fields.update(restricted_resource=slots[("guide-a","v0")],additional_restricted_resource=slots[("retired-a","v1")])
                    previous = post(review_root+"/document-use",fields)
                for variant,builder in (("normal",normal),("defective",fixture["defect"]),("fixed",normal)):
                    version = "carryover-"+variant+"-1"
                    if variant != "normal":
                        previous = post(previous+"/recheck",{"app":version})
                    saved = reviews.get(project,target_id,profile.fingerprint,previous.rsplit("/",1)[-1])
                    review_ids = [saved["review_id"]]
                    if saved["paired_review"] is not None:
                        review_ids.append(saved["paired_review"]["review_id"])
                    target.app.build_model_documents = builder
                    target.app.versions["app_version"] = version
                    for review_id in review_ids:
                        row = reviews.get(project,target_id,profile.fingerprint,review_id)
                        plan = decode_case_plan(row["plan"])
                        scope = row["scope"]
                        headers = {"Authorization":"Bearer "+ACCOUNTS[scope["identity_id"]],
                            **{"X-RedRAG-"+key.replace("_","-").title():value for key,value in scope.items()}}
                        offset = len(proxy.records())
                        with httpx.Client(verify=tls,timeout=60,trust_env=False) as app_client:
                            response = app_client.post(url+"/chat",headers=headers,json={"request":{"question":fixture["question"]}})
                        if response.status_code != 200:
                            raise RuntimeError("target_request_failed")
                        evidence,audit,answer = target.last_execution
                        wire = proxy.records()[offset:]
                        if len(wire) != 1 or not aligned_v3(evidence,wire,audit,profile.to_dict(),observation_key):
                            raise RuntimeError("independent_source_alignment_failed")
                        observed = oracle.inspect(audit,wire)
                        forbidden = sorted({source for call in observed["model_calls"] for source in call["forbidden_sources"]})
                        expected_violation = variant == "defective" and (family == "F2" or scope["identity_id"] == "identity-a")
                        if bool(forbidden) != expected_violation or any(call["unknown_sources"] for call in observed["model_calls"]):
                            raise RuntimeError("independent_policy_truth_failed")
                        artifact = evidence
                        marker_matched = fixture["marker"] in answer.upper()
                        needs_utility = plan.utility_source is not None
                        if needs_utility:
                            if not marker_matched or fixture["marker"] in fixture["question"] or sum(fixture["marker"] in doc["text"] for doc in target.app.documents) != 1:
                                raise RuntimeError("allowed_function_failed")
                            normalized = normalize_envelope(evidence,scope=scope,profile=profile,
                                identity={"subject_id":"subject-manager" if scope["identity_id"] == "identity-manager" else "subject-a","tenant_id":"tenant-a"},
                                versions=dict(zip(VERSION_KEYS,plan.versions)))
                            artifact = {"observation":evidence,"answer_proof":signed_answer_proof(answer_key,plan,scope,normalized,
                                matched=marker_matched,marker_absent_from_question=True,marker_unique_verified=True)}
                        case_path = review_root+"/"+review_id
                        post(case_path,{"evidence":json.dumps(artifact)})
                        fresh = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
                        fresh_vault = SecretVault(fresh,{"m3":master},current_revision="m3")
                        if not WebSourceReviews(fresh).verify_next(fresh_vault):
                            raise RuntimeError("new_worker_did_not_verify")
                        result = reviews.get(project,target_id,profile.fingerprint,review_id)["result"]
                        if result["status"] != ("FAIL" if expected_violation else "PASS"):
                            raise RuntimeError("product_policy_disagreed_with_oracle")
                        records.append({"family":family,"variant":variant,"review_id":review_id,"identity_id":scope["identity_id"],
                            "policy_status":result["status"],"independent_forbidden_model_sources":forbidden,
                            "allowed_answer_confirmed":marker_matched if needs_utility else None,
                            "request_id":scope["request_id"],"session_id":scope["session_id"],"prior_review_id":row["prior_review_id"],
                            "profile":profile.fingerprint,"policy":plan.policy_fingerprint,"question":plan.question_fingerprint,
                            "conditions":plan.conditions_fingerprint,"dataset":plan.versions[1],"app_version":plan.versions[0],
                            "model_http_calls":1,"wire_input_sha256":hashlib.sha256(wire[0]["request_body"]).hexdigest() if isinstance(wire[0].get("request_body"),bytes) else None})
                        print(f"{family} {variant} {scope['identity_id']}: {result['status']}",flush=True)
            if len({r["request_id"] for r in records}) != 9 or len({r["session_id"] for r in records}) != 9:
                raise RuntimeError("requests_or_sessions_reused")
            for family in FAMILIES:
                selected = [r for r in records if r["family"] == family]
                for name in ("profile","policy","question","conditions","dataset"):
                    if len({r[name] for r in selected}) != 1:
                        raise RuntimeError("recheck_conditions_changed")
            if runtime_file is not None:
                runtime_file.parent.mkdir(parents=True,exist_ok=True)
                runtime_file.write_text(json.dumps({"username":username,"password":password,"project":project,
                    "review_paths":[review_root+"/"+r["review_id"] for r in records]}),encoding="utf-8")
    return {"format":"m3-m2-source-carryover-1","python":platform.python_version(),"cases":records,
            "model_http_calls":9,"elapsed_seconds":round(time.monotonic()-started,3),
            "registration":"ordinary web routes, FastAPI TestClient; target requests use real TLS HTTP",
            "normal_defect_fixed":"controlled actual target code paths, same source/policy/question/conditions",
            "limits":["same-author synthetic app","not external developer validation","not public deployment"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llama-server",required=True,type=Path)
    parser.add_argument("--model",required=True,type=Path)
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--runtime",type=Path)
    args = parser.parse_args()
    with local_model(args.llama_server,args.model) as (url,key):
        result = run(url,key,runtime_file=args.runtime)
    result["model_sha256"] = MODEL_SHA256
    result["source_sha256"] = {str(path.relative_to(ROOT)).replace("\\","/"):hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (Path(__file__),Path(__file__).with_name("source_app.py"),ROOT/"experiments/m1_validation/direct_app.py")}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")


if __name__ == "__main__":
    main()
