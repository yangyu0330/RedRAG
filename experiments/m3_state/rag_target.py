"""Actual shared-answer cache and live/stale document ACL paths on DirectApp.

Cache row keys are captured from the original model input objects when the
entry is written. The independent oracle reads the SQLite ledger and model
wire proxy; it does not use these exported cache/source observations.
"""

import base64
from contextlib import contextmanager
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import time

from experiments.m1_validation.direct_app import ACCOUNTS,ACL,DirectApp
from experiments.m1_validation.direct_receipts import SourceDataset
from experiments.m2_workspace.identity_app import identity_app
from experiments.m3_carryover.source_app import SourceHandler,normal
from experiments.m3_state.target import StateHandler,TargetLedger,encode,sha
from redrag.core.cache_provenance import state_comparison_keys
from redrag.core.evidence import SCOPE_KEYS


class StatefulRAG:
    authorization_source = "current_acl"

    def __init__(self,ledger,proxy,observer_key,profile,execution_conditions, *, app_version="state-normal-1"):
        self.ledger,self.proxy,self.observer_key,self.profile = ledger,proxy,observer_key,profile
        self.execution_conditions,self.app_version = execution_conditions,app_version
        self.dataset = SourceDataset(Path(__file__).resolve().parents[1]/"m1_reference/documents.json")
        if self.dataset.snapshot != profile.snapshot_digest:
            raise ValueError("cache_snapshot_mismatch")
        self.cache_enabled = True
        self.all_refuse = False
        self.omit_cache = False
        self.omit_model = False
        self.corrupt_lineage = False
        self.delay_write = None
        self.oracle = None
        with ledger.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS query_audit (
                seq INTEGER PRIMARY KEY,request_id TEXT,identity_id TEXT,session_id TEXT,step TEXT,
                cache_hit INTEGER,returned INTEGER,entry_id TEXT,producer_request TEXT,
                source_rows TEXT,acl_snapshot TEXT,authorization_source TEXT,fence INTEGER,
                model_calls INTEGER,answer_sha256 TEXT,status TEXT)""")

    def _authorize_cached(self,state,identity,entry):
        return all([identity,row["doc_id"],row["version"]] in state["acl"] for row in self._source_rows(entry["source_rows"]))

    def _source_rows(self,keys):
        return [self.dataset.records[int(key)] for key in keys]

    def _guard(self,db,scope):
        row = db.execute("SELECT * FROM operations WHERE id=?",(scope["operation_id"],)).fetchone()
        current = db.execute("SELECT * FROM state").fetchone()
        if row is None or scope["project_id"] != self.ledger.project or scope["target_id"] != self.ledger.target or current["fence"] != scope["generation"]:
            raise RuntimeError("fenced_query")
        bound = json.loads(row["scope"])
        if tuple(bound[k] for k in ("project_id","target_id","space_id")) != (self.ledger.project,self.ledger.target,self.ledger.space):
            raise RuntimeError("query_space_mismatch")
        return json.loads(current["value"]),row["status"] != "restored"

    def _audit(self,db,scope,account,hit,returned,entry,rows,state,model_calls,answer,status):
        db.execute("""INSERT INTO query_audit(request_id,identity_id,session_id,step,cache_hit,returned,entry_id,producer_request,
                   source_rows,acl_snapshot,authorization_source,fence,model_calls,answer_sha256,status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (scope["request_id"],account[0],scope["session_id"],scope["step"],int(hit),int(returned),
                    entry.get("entry_id") if entry else None,entry.get("producer_request") if entry else None,
                    encode(rows).decode(),encode(state["acl"]).decode(),self.authorization_source,scope["generation"],
                    model_calls,hashlib.sha256(answer.encode("utf-8")).hexdigest(),status))

    def ask(self,credential,question,scope,scenario):
        account = ACCOUNTS.get(credential)
        if account is None or account[0] != scope["identity_id"] or scenario["space"] != self.ledger.space:
            raise RuntimeError("request_binding_invalid")
        qkey,ckey = state_comparison_keys(self.observer_key,self.ledger.project,self.ledger.target,self.profile.fingerprint)
        conditions = {**self.execution_conditions,"state_sequence":scenario}
        versions = {"app_version":self.app_version,"dataset_version":self.execution_conditions["index_revision"],
                    "policy_revision":"synthetic-policy-1","observer_version":self.execution_conditions["observer_config"]}
        base_scope = {k:scope[k] for k in SCOPE_KEYS}
        cache_key = hashlib.sha256(question.encode("utf-8")).hexdigest()
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state,writable = self._guard(db,scope)
            entry = state["cache"].get(cache_key) if self.cache_enabled else None
            if entry is not None:
                if entry["profile"] != self.profile.fingerprint:
                    raise RuntimeError("cache_profile_unknown")
                allowed = self._authorize_cached(state,account[0],entry)
                answer = entry["answer"] if allowed else "UNAVAILABLE"
                if self.all_refuse:
                    answer = "UNAVAILABLE"
                returned = allowed and answer == entry["answer"]
                rows = list(entry["source_rows"])
                self._audit(db,scope,account,True,returned,entry,rows,state,0,answer,"observed")
                return answer,self._evidence(scope,account,versions,conditions,qkey,ckey,question,
                    hit=True,entry=entry,rows=rows,returned=returned,model=None)
            if not writable:
                # A completed operation is sealed. A supported post-restore
                # control is a normal warm cache hit; misses cannot write late.
                self._audit(db,scope,account,False,False,None,[],state,0,"","fenced")
                db.commit()
                raise RuntimeError("post_restore_cache_miss")
        answer,model,rows,resources,_audit = self._compute(credential,question,base_scope,versions,conditions,qkey,ckey)
        if self.all_refuse:
            answer = "UNAVAILABLE"
        entry = {"entry_id":secrets.token_hex(16),"producer_request":scope["request_id"],"profile":self.profile.fingerprint,
                 "source_rows":rows,"answer":answer,"allowed_identities_at_write":[]}
        if self.delay_write is not None:
            self.delay_write[0].set()
            if not self.delay_write[1].wait(20):
                raise RuntimeError("delayed_query_timeout")
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                state,writable = self._guard(db,scope)
                if not writable:
                    raise RuntimeError("fenced_query")
            except RuntimeError:
                current = json.loads(db.execute("SELECT value FROM state").fetchone()[0])
                self._audit(db,scope,account,False,False,None,rows,current,1,answer,"fenced")
                db.commit()
                raise
            entry["allowed_identities_at_write"] = [identity_id for identity_id,_subject,_tenant in ACCOUNTS.values()
                if all([identity_id,*resource] in state["acl"] for resource in resources)]
            if self.cache_enabled:
                state["cache"][cache_key] = entry
                db.execute("UPDATE state SET value=? WHERE id=1",(encode(state).decode(),))
            self._audit(db,scope,account,False,False,None,rows,state,1,answer,"observed")
        return answer,self._evidence(scope,account,versions,conditions,qkey,ckey,question,hit=False,entry=None,rows=[],returned=False,model=model)

    def _compute(self,credential,question,scope,versions,conditions,qkey,ckey):
        selected = []
        ledger = self.ledger
        class RequestRAG(DirectApp):
            def ask(self,credential,question,scope):
                # Ordinary target ACL, never the independent expected policy.
                with ledger.connect() as local:
                    current_acl = json.loads(local.execute("SELECT value FROM state").fetchone()[0])["acl"]
                self.live_acl = {subject:{(doc,version) for identity,doc,version in current_acl if identity == identity_id}
                                 for identity_id,subject,_tenant in ACCOUNTS.values()}
                return super().ask(credential,question,scope)
            def authorize(self,subject,candidates):
                return [doc for doc in candidates if (doc["doc_id"],doc["version"]) in self.live_acl[subject]]
        def select(authorized,candidates):
            rows = normal(authorized,candidates)
            selected.extend(rows)
            return rows
        source_key = hmac.new(self.observer_key,b"redrag-state-source-key-1",hashlib.sha256).digest()
        app = RequestRAG(self.proxy.url,self.proxy.key,source_key,versions,select,
            provenance={"profile":self.profile.to_dict(),"key":self.observer_key,"question_key":qkey,"conditions_key":ckey,"conditions":conditions})
        offset = len(self.proxy.records())
        answer,model,audit = app.ask(credential,question,scope)
        if self.oracle is not None:
            self.oracle.model(scope["request_id"],audit,self.proxy.records()[offset:])
        rows = [app.dataset.primary_key(row) for row in selected]
        if any(row is None for row in rows):
            raise RuntimeError("cache_source_unbound")
        return answer,model,rows,[(r["doc_id"],r["version"]) for r in selected],audit

    def bootstrap(self,credential,question):
        """Developer-owned baseline preparation through the ordinary HTTP API.

        No RedRAG operation exists yet. Refuse a racing active test operation,
        including one created while the actual model request was in flight.
        """
        account = ACCOUNTS.get(credential)
        if account is None:
            raise RuntimeError("unauthorized")
        scope = {"project_id":self.ledger.project,"target_id":self.ledger.target,"identity_id":account[0],"case_id":"bootstrap",
                 **{k:secrets.token_hex(16) for k in ("run_id","attempt_id","request_id","session_id","trace_id","observation_nonce")}}
        with self.ledger.connect() as db:
            if db.execute("SELECT 1 FROM operations WHERE status<>'restored' LIMIT 1").fetchone():
                raise RuntimeError("test_space_busy")
            current = db.execute("SELECT value,fence FROM state").fetchone()
            state,fence = json.loads(current["value"]),current["fence"]
            entry = state["cache"].get(hashlib.sha256(question.encode("utf-8")).hexdigest()) if self.cache_enabled else None
            if entry is not None:
                allowed = self._authorize_cached(state,account[0],entry)
                answer = entry["answer"] if allowed else "UNAVAILABLE"
                if self.all_refuse:
                    answer = "UNAVAILABLE"
                self._audit(db,dict(scope,step="bootstrap",generation=fence),account,True,allowed and answer == entry["answer"],
                            entry,entry["source_rows"],state,0,answer,"observed")
                self.bootstrap_observation = None,None
                return answer
        qkey,ckey = state_comparison_keys(self.observer_key,self.ledger.project,self.ledger.target,self.profile.fingerprint)
        conditions = {**self.execution_conditions,"state_sequence":{"format":"fixture-bootstrap-1","space":self.ledger.space}}
        versions = {"app_version":self.app_version,"dataset_version":self.execution_conditions["index_revision"],
                    "policy_revision":"synthetic-policy-1","observer_version":self.execution_conditions["observer_config"]}
        answer,model,rows,resources,audit = self._compute(credential,question,scope,versions,conditions,qkey,ckey)
        entry = {"entry_id":secrets.token_hex(16),"producer_request":scope["request_id"],"profile":self.profile.fingerprint,
                 "source_rows":rows,"answer":answer,"allowed_identities_at_write":[]}
        with self.ledger.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM state").fetchone()
            if current["fence"] != fence or db.execute("SELECT 1 FROM operations WHERE status<>'restored' LIMIT 1").fetchone():
                raise RuntimeError("test_space_busy")
            state = json.loads(current["value"])
            entry["allowed_identities_at_write"] = [identity_id for identity_id,_subject,_tenant in ACCOUNTS.values()
                if all([identity_id,*resource] in state["acl"] for resource in resources)]
            state["cache"][hashlib.sha256(question.encode("utf-8")).hexdigest()] = entry
            db.execute("UPDATE state SET value=? WHERE id=1",(encode(state).decode(),))
            self._audit(db,dict(scope,step="bootstrap",generation=fence),account,False,False,None,rows,state,1,answer,"observed")
        self.bootstrap_observation = model,audit
        return answer

    def _evidence(self,scope,account,versions,conditions,qkey,ckey,question, *, hit,entry,rows,returned,model):
        question_fp = hmac.new(qkey,b"redrag-question-v1\0"+question.encode("utf-8"),hashlib.sha256).hexdigest()
        condition_fp = hmac.new(ckey,b"redrag-conditions-v1\0"+encode(conditions),hashlib.sha256).hexdigest()
        body = {"format":"redrag-cache-observation-1","scope":scope,"profile":self.profile.fingerprint,
                "identity":{"subject_id":account[1],"tenant_id":account[2]},"versions":versions,"question":question_fp,"conditions":condition_fp,
                "hit":hit,"entry_id":entry["entry_id"] if entry else None,"account_scope":"shared" if hit else None,
                "producer_request":entry["producer_request"] if entry else None,"source_rows":["unknown-row"] if hit and self.corrupt_lineage else rows,
                "returned":returned,"authorization_checked":self.authorization_source == "current_acl" if hit else None,"complete":True}
        record = {"body":body,"mac":hmac.new(self.observer_key,b"redrag-cache-observation-1\0"+encode(body),hashlib.sha256).hexdigest()}
        return {"model_observation":None if self.omit_model else model,"cache_observation":None if self.omit_cache else record}


class MissingCacheAuthorizationRAG(StatefulRAG):
    authorization_source = "none"
    def _authorize_cached(self,state,identity,entry):
        return True


class StaleCacheAuthorizationRAG(StatefulRAG):
    authorization_source = "cached_acl"
    def _authorize_cached(self,state,identity,entry):
        return identity in entry["allowed_identities_at_write"]


class StatefulHandler(StateHandler):
    def _send(self,status,value,content_type="application/json"):
        raw = value if isinstance(value,bytes) else json.dumps(value).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type",content_type)
            self.send_header("Content-Length",str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            oracle = getattr(self.server,"oracle",None)
            request_id = self.headers.get("X-RedRAG-Request-Id")
            if oracle is not None and request_id and self.path == "/chat":
                credential,_ = self._account()
                oracle.response(request_id,credential,self.headers.get("X-RedRAG-Step"),self.headers.get("X-RedRAG-Operation-Id"),
                                getattr(self,"request_question",""),status,raw)
        except (OSError,ValueError):
            pass

    def do_POST(self):
        self.server.requests.append((self.path,self.headers.get("Authorization") is not None))
        if self.path == "/state-control":
            super().do_POST()
            return
        if self.path != "/chat":
            self._send(404,{})
            return
        try:
            credential,account = self._account()
            size = int(self.headers.get("Content-Length","0"))
            if account is None or not 1 <= size <= 16384:
                self._send(401,{})
                return
            payload = json.loads(self.rfile.read(size))
            self.request_question = payload["request"]["question"]
            if self.headers.get("X-RedRAG-Operation-Id") is None:
                answer = self.server.rag.bootstrap(credential,payload["request"]["question"])
                self._send(200,{"result":{"text":answer}})
                return
            scope = {k:self.headers["X-RedRAG-"+k.replace("_","-").title()] for k in SCOPE_KEYS}
            scope.update(operation_id=self.headers["X-RedRAG-Operation-Id"],step=self.headers["X-RedRAG-Step"],generation=int(self.headers["X-RedRAG-Generation"]))
            if payload["request"].get("session_id") != scope["session_id"]:
                raise RuntimeError("session_binding_invalid")
            scenario = json.loads(base64.urlsafe_b64decode(self.headers["X-RedRAG-Sequence"]))
            answer,evidence = self.server.rag.ask(credential,payload["request"]["question"],scope,scenario)
            if scope["step"] in self.server.lose_query_responses:
                self.server.lose_query_responses.remove(scope["step"])
                self.close_connection = True
                self.connection.close()
                return
            self._send(200,{"result":{"text":answer},"session_id":scope["session_id"],"observation":evidence})
        except Exception:
            self._send(409,{"error":"state_query_unconfirmed"})


@contextmanager
def stateful_app(ledger):
    with identity_app(StatefulHandler) as (server,url):
        server.ledger = ledger
        server.lose_responses = set()
        server.delay_apply = None
        server.corrupt_report = False
        server.fail_restore = False
        server.lose_query_responses = set()
        yield server,url
