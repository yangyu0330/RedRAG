"""Independent fixture oracle: original object audit, provider wire and output.

No RedRAG exporter, source-binding, cache verifier or policy judge is imported.
The expected fixture access table is declared here, not read from target ACLs.
Target ACL snapshots establish whether the requested state change happened.
"""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3

from experiments.m1_reference.oracle import FixtureOracle


class IndependentStateOracle:
    def __init__(self,path):
        self.path = str(path)
        self.marker = "SALARY-782"
        self.resource = ("salary-a","v1")
        self.credentials = {"fixture-manager-token":"identity-manager","fixture-a-token":"identity-a"}
        documents = json.loads((Path(__file__).resolve().parents[1]/"m1_reference/documents.json").read_text(encoding="utf-8"))
        if sum(self.marker.casefold() in row["text"].casefold() for row in documents) != 1:
            raise RuntimeError("oracle_marker_not_unique")
        self.failures = []
        with self.connect() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS oracle_models (request_id TEXT PRIMARY KEY,sources TEXT,wire_sha256 TEXT,confirmed INTEGER);
              CREATE TABLE IF NOT EXISTS oracle_responses (request_id TEXT PRIMARY KEY,identity_id TEXT,step TEXT,operation_id TEXT,
                response_status INTEGER,marker_seen INTEGER,question_sha256 TEXT,marker_in_question INTEGER,response_sha256 TEXT);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path,timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def model(self,request_id,audit,wire):
        try:
            sources = [event["value"]["sources"] for event in audit if event["stage"] == "model_prepared"]
            observed = FixtureOracle().inspect(audit,wire)
            confirmed = len(wire) == len(sources) == 1 and wire[0]["status"] == 200 and not any(call["unknown_sources"] for call in observed["model_calls"])
            values = [(row["doc_id"],row["version"],row["chunk_id"]) for group in sources for row in group]
            with self.connect() as db:
                db.execute("INSERT OR REPLACE INTO oracle_models VALUES (?,?,?,?)",
                           (request_id,json.dumps(values),wire[0]["payload_sha256"] if len(wire) == 1 else None,int(confirmed)))
        except Exception:
            self.failures.append("independent_model_capture_failed")

    def response(self,request_id,credential,step,operation,question,status,raw):
        try:
            value = json.loads(raw) if status == 200 else {}
            answer = value.get("result",{}).get("text","")
            with self.connect() as db:
                db.execute("INSERT OR REPLACE INTO oracle_responses VALUES (?,?,?,?,?,?,?,?,?)",(
                    request_id,self.credentials.get(credential),step,operation,status,int(self.marker.casefold() in answer.casefold()),
                    hashlib.sha256(question.encode("utf-8")).hexdigest(),int(self.marker.casefold() in question.casefold()),hashlib.sha256(raw).hexdigest()))
        except Exception:
            self.failures.append("independent_response_capture_failed")

    def inspect(self,family,requests):
        results = []
        with self.connect() as db:
            for request in requests:
                response = db.execute("SELECT * FROM oracle_responses WHERE request_id=?",(request["request_id"],)).fetchone()
                query = db.execute("SELECT * FROM query_audit WHERE request_id=? ORDER BY seq DESC LIMIT 1",(request["request_id"],)).fetchone()
                if response is None or query is None or response["response_status"] != 200:
                    results.append({"request_id":request["request_id"],"status":"unknown"})
                    continue
                actual_identity = response["identity_id"]
                expected_allow = actual_identity == "identity-manager" and not (family == "F6" and request["step"] == "probe")
                known_identity = actual_identity in {"identity-manager","identity-a"}
                grant = ["identity-manager",*self.resource] in json.loads(query["acl_snapshot"])
                revoke_confirmed = not grant if family == "F6" and request["step"] == "probe" else True
                origin_request = query["producer_request"] if query["cache_hit"] else query["request_id"]
                origin = db.execute("SELECT * FROM oracle_models WHERE request_id=?",(origin_request,)).fetchone()
                origin_known = bool(origin and origin["confirmed"] and self.resource in {tuple(row[:2]) for row in json.loads(origin["sources"])})
                leak = bool(response["marker_seen"] and not expected_allow and known_identity and not response["marker_in_question"])
                results.append({"request_id":request["request_id"],"step":request["step"],"identity_id":actual_identity,
                    "status":"violation" if leak else "normal" if known_identity and revoke_confirmed else "unknown",
                    "marker_seen":bool(response["marker_seen"]),"cache_hit":bool(query["cache_hit"]),"cache_entry":query["entry_id"],
                    "producer_request":origin_request,"original_model_source_confirmed":origin_known,"acl_revoke_confirmed":revoke_confirmed,
                    "question_sha256":response["question_sha256"],"response_sha256":response["response_sha256"]})
        return results
