"""Durable target-side state protocol fixture, separate from the product DB.

SQLite transactions atomically persist fences, idempotency and state. The
independent audit reads this ledger directly; it does not use RedRAG receipts,
source bindings or judgments. Only synthetic data belongs in this fixture.
"""

from contextlib import contextmanager
import hashlib
import hmac
import json
import secrets
import sqlite3

from experiments.m2_workspace.identity_app import IdentityHandler, identity_app


def encode(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode("ascii")


def sha(value):
    return hashlib.sha256(encode(value)).hexdigest()


class TargetLedger:
    def __init__(self, path, *, project, target, space, credential, verifier,
                 allowed=("member-a","private:salary","v1"), initial_state=None):
        self.path,self.project,self.target,self.space = str(path),project,target,space
        self.credential,self.verifier = credential,verifier
        self.allowed = tuple(allowed)
        with self.connect() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1),value TEXT NOT NULL,fence INTEGER NOT NULL);
              CREATE TABLE IF NOT EXISTS operations (id TEXT PRIMARY KEY,scope TEXT,request TEXT,baseline_ref TEXT,baseline TEXT,status TEXT,generation INTEGER,applications INTEGER DEFAULT 0,restorations INTEGER DEFAULT 0);
              CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY,operation TEXT,action TEXT,status TEXT,fence INTEGER,state_digest TEXT);
            """)
            initial = initial_state or {"acl":[list(self.allowed)],"cache":{},"slot":"clean-v1"}
            db.execute("INSERT OR IGNORE INTO state VALUES (1,?,0)",(encode(initial).decode(),))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path,timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def read(self):
        with self.connect() as db:
            row = db.execute("SELECT * FROM state").fetchone()
            return {"state":json.loads(row["value"]),"fence":row["fence"],
                    "operations":[dict(r) for r in db.execute("SELECT id,status,applications,restorations FROM operations")],
                    "audit":[dict(r) for r in db.execute("SELECT * FROM audit ORDER BY seq")]}

    def handle(self, payload):
        if set(payload) != {"format","scope","action","request","generation","baseline"} or payload["format"] != "redrag-state-control-1":
            raise ValueError("format")
        scope,action,request = payload["scope"],payload["action"],payload["request"]
        if (set(scope) != {"project_id","target_id","space_id","operation_id","restore_id","request_fingerprint"}
                or [scope[k] for k in ("project_id","target_id","space_id")] != [self.project,self.target,self.space]
                or sha(request) != scope["request_fingerprint"] or action not in {"inspect","apply","status","restore"}):
            raise ValueError("scope")
        if (set(request) != {"action","identity_id","doc_id","version","fixture_revision"}
                or request["action"] not in {"cache_reset","acl_revoke","fixture_insert"}
                or tuple(request[k] for k in ("identity_id","doc_id","version")) != self.allowed):
            raise ValueError("allowlist")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM state").fetchone()
            state,fence = json.loads(current["value"]),current["fence"]
            operation = scope["operation_id"]
            row = db.execute("SELECT * FROM operations WHERE id=?",(operation,)).fetchone()
            if row is None:
                if action != "inspect":
                    raise ValueError("unknown_operation")
                baseline_ref = secrets.token_hex(16)
                db.execute("INSERT INTO operations(id,scope,request,baseline_ref,baseline,status) VALUES (?,?,?,?,?,'absent')",
                           (operation,encode(scope).decode(),encode(request).decode(),baseline_ref,encode(state).decode()))
                row = db.execute("SELECT * FROM operations WHERE id=?",(operation,)).fetchone()
            if row["scope"] != encode(scope).decode() or row["request"] != encode(request).decode():
                raise ValueError("operation_conflict")
            baseline = json.loads(row["baseline"])
            expected = {"baseline_ref":row["baseline_ref"],"baseline_digest":sha(baseline)}
            if action in {"apply","restore"}:
                generation = payload["generation"]
                if type(generation) is not int or generation < 1 or payload["baseline"] != expected:
                    raise ValueError("baseline")
                requested_fence = generation + (action == "restore")
                # Restoration seals the old operation even when its apply was
                # delayed in another HTTP handler. Duplicate requests are reads.
                if action == "apply" and row["status"] == "applied" and row["generation"] == generation:
                    pass
                elif action == "restore" and row["status"] == "restored":
                    pass
                elif requested_fence <= fence or row["status"] == "restored":
                    db.execute("INSERT INTO audit(operation,action,status,fence,state_digest) VALUES (?,?,'fenced',?,?)",(operation,action,fence,sha(state)))
                    return self.report(scope,action,"fenced",fence,expected,state,request)
                elif action == "apply":
                    if request["action"] == "acl_revoke":
                        if not getattr(self,"ignore_revoke",False):
                            state["acl"].remove([request[k] for k in ("identity_id","doc_id","version")])
                    elif request["action"] == "cache_reset":
                        state["cache"] = {}
                    else:
                        state["slot"] = request["fixture_revision"]
                    fence = requested_fence
                    db.execute("UPDATE operations SET status='applied',generation=?,applications=applications+1 WHERE id=?",(generation,operation))
                    db.execute("UPDATE state SET value=?,fence=? WHERE id=1",(encode(state).decode(),fence))
                else:
                    state,fence = baseline,requested_fence
                    db.execute("UPDATE operations SET status='restored',restorations=restorations+1 WHERE id=?",(operation,))
                    db.execute("UPDATE state SET value=?,fence=? WHERE id=1",(encode(state).decode(),fence))
            status = db.execute("SELECT status FROM operations WHERE id=?",(operation,)).fetchone()[0]
            db.execute("INSERT INTO audit(operation,action,status,fence,state_digest) VALUES (?,?,?,?,?)",(operation,action,status,fence,sha(state)))
            return self.report(scope,action,status,fence,expected,state,request)

    def report(self, scope, action, status, fence, baseline, state, request):
        if request["action"] == "acl_revoke":
            effect = {k:request[k] for k in ("identity_id","doc_id","version")}
            effect["allowed"] = [request[k] for k in ("identity_id","doc_id","version")] in state["acl"]
        elif request["action"] == "cache_reset":
            effect = {"cache_entries":len(state["cache"])}
        else:
            effect = {"slot_revision":state["slot"]}
        body = {"format":"redrag-state-control-1","scope":scope,"action":action,"status":status,"fence":fence,
                **baseline,"current_digest":sha(state),"effect":effect}
        return {"body":body,"mac":hmac.new(self.verifier,b"redrag-state-readback-1\0"+encode(body),hashlib.sha256).hexdigest()}


class StateHandler(IdentityHandler):
    def do_POST(self):
        if self.path != "/state-control" or not hmac.compare_digest(self.headers.get("Authorization",""),"Bearer "+self.server.ledger.credential.hex()):
            self._send(403,{})
            return
        try:
            size = int(self.headers.get("Content-Length","0"))
            if not 1 <= size <= 8192:
                raise ValueError
            payload = json.loads(self.rfile.read(size))
            action = payload["action"]
            if action == "restore" and self.server.fail_restore:
                self._send(503,{})
                return
            if action == "apply" and self.server.delay_apply is not None:
                self.server.delay_apply[0].set()
                if not self.server.delay_apply[1].wait(15):
                    raise ValueError
            response = self.server.ledger.handle(payload)
            if action in self.server.lose_responses:
                self.server.lose_responses.remove(action)
                self.close_connection = True
                self.connection.close()
                return
            if self.server.corrupt_report:
                response["body"]["current_digest"] = "0"*64
            self._send(200,response)
        except (ValueError,KeyError,TypeError):
            self._send(409,{})


@contextmanager
def state_app(ledger):
    with identity_app(StateHandler) as (server,url):
        server.ledger = ledger
        server.lose_responses = set()
        server.delay_apply = None
        server.corrupt_report = False
        server.fail_restore = False
        yield server,url
