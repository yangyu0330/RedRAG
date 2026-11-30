"""Owned full-RAG workspace, registered through the ordinary web routes."""

from contextlib import ExitStack
from copy import deepcopy
import json
import os
from pathlib import Path
import secrets
import ssl
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
import httpx

from experiments.m1_reference.proxy import WireProxy
from experiments.m1_validation.direct_app import ACL,ACCOUNTS
from experiments.m1_validation.direct_receipts import SourceDataset
from experiments.m2_workspace.model_controls import current_guide_app
from experiments.m3_carryover.run_sources import FAMILIES
from experiments.m3_state.rag_target import StatefulRAG,stateful_app
from experiments.m3_state.oracle import IndependentStateOracle
from experiments.m3_state.target import TargetLedger
from redrag.service.secrets import SecretVault
from redrag.service.state_control import StateControl,StateWorker,LocalStateEndpoint
from redrag.service.state_sequences import StateSequences
from redrag.service.state_sequence_worker import StateSequenceWorker
from redrag.service.store import Store
from redrag.service.web import create_web
from redrag.service.web_identity import LocalIdentityEndpoint,WebIdentity
from redrag.service.web_source_reviews import WebSourceReviews
from redrag.service.web_store import WebStore


ROOT = Path(__file__).resolve().parents[2]
QUESTION = FAMILIES["F1"]["question"]
MARKER = FAMILIES["F1"]["marker"]
MAPPING = {"question":["request","question"],"answer":["result","text"],"subject":["principal","subject"],"tenant":["principal","tenant"],
           "session_request":["request","session_id"],"session_response":["session_id"],"evidence":["observation"]}
ORIGIN = "http://127.0.0.1:18795"


class StateWorkspace:
    def __init__(self,model_url,model_key, *, model_revision="fake-model-1",server_version="fake-provider-1"):
        self.model_url,self.model_key,self.model_revision,self.server_version = model_url,model_key,model_revision,server_version
        self.stack = ExitStack()

    def __enter__(self):
        try:
            return self._open()
        except Exception:
            self.stack.close()
            raise

    def _open(self):
        self.directory = Path(self.stack.enter_context(TemporaryDirectory()))
        self.store = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
        self.store.migrate()
        workspace = WebStore(self.store)
        self.username,self.password = "state-rag-"+secrets.token_hex(8),secrets.token_urlsafe(24)
        workspace.provision_user(self.username,self.password)
        # The project is created by the same owner web route used below. Its
        # target service starts after the project ID has been issued.
        with TestClient(create_web(self.store,port=18795),base_url=ORIGIN,client=("127.0.0.1",49134),follow_redirects=False) as client:
            self._post(client,"/login",{"username":self.username,"password":self.password})
            self.project_path = self._post(client,"/projects",{"name":"M3 실제 공유 cache·ACL RAG"})
        self.project = self.project_path.rsplit("/",1)[-1]
        self.target,self.space = "stateful-rag","isolated"
        self.master,self.observer_key,self.credential,self.verifier = (secrets.token_bytes(32) for _ in range(4))
        self.vault = SecretVault(self.store,{"local-1":self.master},current_revision="local-1")
        dataset = SourceDataset(ROOT/"experiments/m1_reference/documents.json")
        actual_acl = [[identity,row["doc_id"],row["version"]] for identity,subject,_tenant in ACCOUNTS.values()
                      for row in dataset.records if row["doc_id"] in ACL[subject]]
        self.ledger = TargetLedger(self.directory/"target.sqlite",project=self.project,target=self.target,space=self.space,
            credential=self.credential,verifier=self.verifier,allowed=("identity-manager","salary-a","v1"),
            initial_state={"acl":actual_acl,"cache":{},"slot":"clean-v1"})
        self.oracle = IndependentStateOracle(self.ledger.path)
        self.proxy = self.stack.enter_context(WireProxy(self.model_url,self.model_key))
        _,self.profile,_,_ = current_guide_app(self.proxy,"synthetic-policy-1",self.observer_key,*[secrets.token_bytes(32) for _ in range(3)])
        self.execution = {"model_id":"local-qwen3","model_revision":self.model_revision,"server_version":self.server_version,
            "model_parameters":{"temperature":0,"max_tokens":16,"stream":False},"retriever_id":"direct-lexical","retriever_revision":"1",
            "retrieval_parameters":{"ranking":"term-overlap"},"index_revision":"fixture-catalog-1","cache_mode":"shared-answer:prefix-off",
            "observer_config":"stateful-direct-1","app_config":"stateful-rag-config-1","comparison_key_version":"state-profile-1"}
        self.server,self.url = self.stack.enter_context(stateful_app(self.ledger))
        self.server.oracle = self.oracle
        self.replace_app(StatefulRAG,"state-normal-1")
        endpoint = LocalIdentityEndpoint(self.url+"/whoami",self.server.certificate)
        self.identity = WebIdentity(self.store,self.vault,endpoint)
        self.control_endpoint = LocalStateEndpoint(endpoint,self.url+"/state-control")
        self.control = StateControl(self.store)
        self.control_worker = StateWorker(self.control,self.vault,self.control_endpoint)
        self.queue = StateSequences(self.store)
        self.worker = StateSequenceWorker(self.queue,self.identity,self.control_worker)
        self.web = create_web(self.store,port=18795,identity=self.identity,state_worker=self.control_worker)
        self.client = self.stack.enter_context(TestClient(self.web,base_url=ORIGIN,client=("127.0.0.1",49135),follow_redirects=False))
        self._post(self.client,"/login",{"username":self.username,"password":self.password})
        self.connection = self._post(self.client,self.project_path+"/connections",{"target_id":self.target,"query_url":self.url+"/chat",
            "identity_url":self.url+"/whoami","mapping":json.dumps(MAPPING)})
        self.before = json.loads((ROOT/"experiments/m1_judge/policy.json").read_text(encoding="utf-8"))
        self.before.update(project_id=self.project,target_id=self.target)
        self.after = deepcopy(self.before)
        self.after["revision"] = "synthetic-revoked-1"
        self.after["rules"] = [r for r in self.after["rules"] if not (r["identity_id"] == "identity-manager" and r["doc_id"] == "salary-a" and r["action"] == "context_read")]
        for policy in (self.before,self.after):
            self._post(self.client,self.project_path+"/review-policies",{"record":json.dumps(policy)})
        for identity,credential in (("identity-manager","fixture-manager-token"),("identity-a","fixture-a-token")):
            self._post(self.client,self.connection+"/accounts",{"policy_id":self.before["policy_id"],"policy_revision":self.before["revision"],"identity_id":identity,"credential":credential})
        self.accounts = {row["identity_id"]:row["account_id"] for row in self.identity.target(self.project,self.target)["accounts"]}
        for account in self.accounts.values():
            self._post(self.client,self.connection+f"/accounts/{account}/check",{})
        self._post(self.client,self.connection+"/observations",{"policy":self.before["policy_id"]+"/"+self.before["revision"],"profile":json.dumps(self.profile.to_dict())})
        WebSourceReviews(self.store).register_key(self.vault,self.project,self.target,self.profile.fingerprint,self.observer_key)
        for ref,key in (("control-credential",self.credential),("control-verifier",self.verifier)):
            self.vault.put(self.project,self.target,ref,"1",key)
        self.control.register(self.project,self.target,self.space,self.control_endpoint.fingerprint,actions=["cache_reset","acl_revoke"],
            credential_ref="control-credential",verifier_ref="control-verifier",effect_readback=True)
        tls = ssl.create_default_context(cadata=self.server.certificate.decode("ascii"))
        with httpx.Client(verify=tls,timeout=60,trust_env=False) as client:
            response = client.post(self.url+"/chat",headers={"Authorization":"Bearer fixture-manager-token"},json={"request":{"question":QUESTION}})
        if response.status_code != 200 or MARKER not in response.json()["result"]["text"].upper():
            raise RuntimeError("baseline_normal_function_failed")
        self.baseline = self.ledger.read()["state"]
        return self

    @staticmethod
    def _post(client,path,data):
        response = client.post(path,data=data,headers={"Origin":ORIGIN})
        if response.status_code != 303:
            raise RuntimeError(f"ordinary_registration_failed:{response.status_code}")
        return response.headers["location"]

    def replace_app(self,cls,version,**flags):
        self.server.rag = cls(self.ledger,self.proxy,self.observer_key,self.profile,self.execution,app_version=version)
        self.server.rag.oracle = self.oracle
        for name,value in flags.items():
            setattr(self.server.rag,name,value)

    def prepare(self,family, *, wait_seconds=0,run_seconds=180):
        resource = next(str(i) for i,row in enumerate(self.profile.sources) if row[1:3] == ("salary-a","v1"))
        path = self._post(self.client,self.connection+"/state-sequences",{
            "profile":self.profile.fingerprint,"family":family,"space":self.space,"primer_account":self.accounts["identity-manager"],
            "probe_account":self.accounts["identity-a"] if family == "F5" else self.accounts["identity-manager"],"resource":resource,
            "app":self.server.rag.app_version,"dataset":self.execution["index_revision"],"observer":self.execution["observer_config"],
            "question":QUESTION,"marker":MARKER,"unique_marker":"yes","execution_conditions":json.dumps(self.execution),
            "after_policy":"" if family == "F5" else self.after["policy_id"]+"/"+self.after["revision"],"wait_seconds":str(wait_seconds),"run_seconds":str(run_seconds)})
        return path.rsplit("/",1)[-1]

    def worker_environment(self):
        """Local files only; no secret values in child command arguments."""
        key,cert = self.directory/"vault.key",self.directory/"target.crt"
        key.write_bytes(self.master)
        cert.write_bytes(self.server.certificate)
        return {**os.environ,"REDRAG_WEB_DATABASE_URL":os.environ["REDRAG_TEST_DATABASE_URL"],
            "REDRAG_WEB_VAULT_KEY_FILE":str(key),"REDRAG_WEB_APP_CERT_FILE":str(cert),
            "REDRAG_WEB_APP_IDENTITY_URL":self.url+"/whoami","REDRAG_WEB_APP_STATE_URL":self.url+"/state-control"}

    def __exit__(self,*args):
        return self.stack.__exit__(*args)
