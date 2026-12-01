"""Durable, bounded state changes for a registered isolated target space.

No lease timeout or finally block can unlock a space. A target readback must
prove the baseline and a fence newer than the original mutation. Target-side
atomic persistence of idempotency, snapshot and fencing is a trust contract.
"""

from __future__ import annotations

from contextlib import nullcontext

import hashlib
import hmac
import re
import secrets
import time

from psycopg import errors
from psycopg.types.json import Jsonb

from redrag.connector.client import _parse_json
from redrag.connector.transport import ConnectorError
from redrag.core.provenance import canonical
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, StoreError, _id, _new_id
from redrag.service.web_identity import LocalIdentityEndpoint, _loopback_url


CONTRACT = "redrag-state-control-1"
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_DOMAIN = b"redrag-state-readback-1\0"
_ACTIONS = {"cache_reset", "acl_revoke", "fixture_insert"}
_REPORT = {"format", "scope", "action", "status", "fence", "baseline_ref", "baseline_digest", "current_digest"}


def fingerprint(value: dict) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def sign_readback(body: dict, key: bytes) -> dict:
    """Target-side helper; never accept a key supplied in the report."""
    return {"body": body, "mac": hmac.new(key, _DOMAIN + canonical(body), hashlib.sha256).hexdigest()}


def validate_readback(value: dict, request: dict, key: bytes) -> dict:
    try:
        if type(value) is not dict or set(value) != {"body", "mac"}:
            raise ValueError
        body = value["body"]
        if type(body) is not dict or set(body) not in (_REPORT,_REPORT | {"effect"}):
            raise ValueError
        if "effect" in body:
            effect = body["effect"]
            mutation = request["request"]["action"]
            if type(effect) is not dict:
                raise ValueError
            if mutation == "acl_revoke":
                if (set(effect) != {"identity_id","doc_id","version","allowed"}
                        or any(effect[k] != request["request"][k] for k in ("identity_id","doc_id","version"))
                        or type(effect["allowed"]) is not bool):
                    raise ValueError
            elif mutation == "cache_reset":
                if set(effect) != {"cache_entries"} or type(effect["cache_entries"]) is not int or not 0 <= effect["cache_entries"] <= 1000000:
                    raise ValueError
            elif mutation == "fixture_insert":
                if set(effect) != {"slot_revision"} or not _id(effect["slot_revision"]):
                    raise ValueError
            else:
                raise ValueError
        if (body["format"] != CONTRACT or body["scope"] != request["scope"] or body["action"] != request["action"]
                or body["status"] not in {"absent", "applied", "restored", "fenced"}
                or type(body["fence"]) is not int or not 0 <= body["fence"] < 2**62
                or type(body["baseline_ref"]) is not str or _id(body["baseline_ref"]) != body["baseline_ref"]
                or any(type(body[k]) is not str or not _HASH.fullmatch(body[k]) for k in ("baseline_digest", "current_digest"))):
            raise ValueError
        expected = sign_readback(body, key)["mac"]
        if type(value["mac"]) is not str or not hmac.compare_digest(value["mac"], expected):
            raise ValueError
        return body
    except (TypeError, ValueError, KeyError):
        raise StoreError("state_readback_unverified") from None


class LocalStateEndpoint:
    """Explicitly pinned local TLS contract, never an arbitrary outbound URL.

    Reuses the bounded M2 TLS transport. Public/private-network deployments
    remain #21; do not enable this local endpoint as a public SSRF bypass.
    """

    def __init__(self, identity_endpoint: LocalIdentityEndpoint, url: str):
        port, path = _loopback_url(url)
        if port != identity_endpoint._port or path == identity_endpoint._path:
            raise StoreError("invalid_configuration")
        self._endpoint, self._path = identity_endpoint, path
        self.fingerprint = fingerprint({"identity": identity_endpoint.fingerprint.hex(), "url": url, "contract": CONTRACT})

    def exchange(self, request: dict, credential: bytes) -> dict:
        try:
            status, body = self._endpoint._request("POST", self._path, time.monotonic() + 10,
                credential=credential.hex(), payload=canonical(request), limit=8192)
            if status != 200:
                raise StoreError("state_transport_unknown")
            return _parse_json(body)
        except (ConnectorError, ValueError, OSError):
            raise StoreError("state_transport_unknown") from None


class StateControl:
    def __init__(self, store: Store):
        self.store = store

    def register(self, project: str, target: str, space: str, endpoint_fingerprint: str, *,
                 actions: list[str], credential_ref: str, verifier_ref: str, effect_readback: bool = False) -> None:
        project, target, space, credential_ref, verifier_ref = map(_id, (project,target,space,credential_ref,verifier_ref))
        if (type(endpoint_fingerprint) is not str or not _HASH.fullmatch(endpoint_fingerprint)
                or type(actions) is not list or not actions or any(type(a) is not str for a in actions) or len(actions) != len(set(actions))
                or not set(actions) <= _ACTIONS or credential_ref == verifier_ref or type(effect_readback) is not bool):
            raise StoreError("invalid_configuration")
        contract = {"format": CONTRACT, "actions": sorted(actions), "credential_ref": credential_ref, "verifier_ref": verifier_ref,
                    "effect_readback":effect_readback}
        try:
            with self.store._connect() as db:
                for ref in (credential_ref, verifier_ref):
                    if db.execute("SELECT 1 FROM redrag.vault_entries WHERE (project_id,target_id,secret_id,revision)=(%s,%s,%s,'1')",
                                  (project,target,ref)).fetchone() is None:
                        raise StoreError("key_unavailable")
                db.execute("INSERT INTO redrag.state_spaces(project_id,target_id,space_id,endpoint_fingerprint,contract) VALUES (%s,%s,%s,%s,%s)",
                           (project,target,space,endpoint_fingerprint,Jsonb(contract)))
        except (errors.UniqueViolation, errors.ForeignKeyViolation):
            raise StoreError("state_contract_conflict") from None

    def create(self, project: str, target: str, space: str, request: dict, *, work_limit: int = 8,
               operation_id: str | None = None, _db=None) -> str:
        project,target,space = map(_id, (project,target,space))
        if (type(request) is not dict or set(request) != {"action","identity_id","doc_id","version","fixture_revision"}
                or type(request["action"]) is not str or request["action"] not in _ACTIONS or type(work_limit) is not int or not 2 <= work_limit <= 40):
            raise StoreError("invalid_configuration")
        for name in ("identity_id","doc_id","version","fixture_revision"):
            _id(request[name])
        operation = _new_id() if operation_id is None else _id(operation_id)
        with (self.store._connect() if _db is None else nullcontext(_db)) as db:
            from redrag.service.admission import require_admission
            require_admission(db)
            row = db.execute("SELECT * FROM redrag.state_spaces WHERE (project_id,target_id,space_id)=(%s,%s,%s) FOR UPDATE",
                             (project,target,space)).fetchone()
            if row is None:
                raise StoreError("not_found")
            existing = db.execute("SELECT * FROM redrag.state_operations WHERE (project_id,operation_id)=(%s,%s)",
                                  (project,operation)).fetchone()
            if existing is not None:
                if (existing["target_id"],existing["space_id"],existing["request"],existing["work_limit"]) != (target,space,request,work_limit):
                    raise StoreError("state_operation_conflict")
                return operation
            if row["active_operation"] is not None:
                raise StoreError("state_cleanup_required")
            if request["action"] not in row["contract"]["actions"]:
                raise StoreError("state_action_unsupported")
            db.execute("""INSERT INTO redrag.state_operations(project_id,target_id,space_id,operation_id,restore_id,request,request_fingerprint,work_limit)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                       (project,target,space,operation,_new_id(),Jsonb(request),fingerprint(request),work_limit))
            db.execute("UPDATE redrag.state_spaces SET active_operation=%s WHERE (project_id,target_id,space_id)=(%s,%s,%s)",
                       (operation,project,target,space))
        return operation

    def detail(self, project: str, operation: str, *, _db=None) -> dict:
        with (self.store._connect() if _db is None else nullcontext(_db)) as db:
            row = db.execute("SELECT * FROM redrag.state_operations WHERE (project_id,operation_id)=(%s,%s)",
                             (_id(project),_id(operation))).fetchone()
            if row is None:
                raise StoreError("not_found")
            row.pop("lease_token")
            if row["phase"] != "restored" and row["recovery_used"] >= 16:
                row["reason"] = "state_recovery_budget_exceeded"
            row["calls"] = db.execute("SELECT sequence,action,outcome,readback,created_at FROM redrag.state_operation_calls WHERE (project_id,operation_id)=(%s,%s) ORDER BY sequence",
                                      (project,operation)).fetchall()
            return row

    def listing(self, project: str, page: int = 0) -> list[dict]:
        if type(page) is not int or not 0 <= page <= 1000000:
            raise StoreError("invalid_configuration")
        with self.store._connect() as db:
            return db.execute("SELECT operation_id,target_id,space_id,phase,created_at FROM redrag.state_operations WHERE project_id=%s ORDER BY created_at DESC,operation_id LIMIT 26 OFFSET %s",
                              (_id(project),page*25)).fetchall()

    def cancel(self, project: str, operation: str) -> None:
        with self.store._connect() as db:
            if db.execute("UPDATE redrag.state_operations SET cancelled=true WHERE (project_id,operation_id)=(%s,%s) RETURNING operation_id",
                          (_id(project),_id(operation))).fetchone() is None:
                raise StoreError("not_found")

    def claim(self, project: str, operation: str, *, _db=None) -> str:
        token = secrets.token_hex(32)
        with (self.store._connect() if _db is None else nullcontext(_db)) as db:
            row = db.execute("""UPDATE redrag.state_operations SET lease_token=%s,lease_until=clock_timestamp()+interval '30 seconds'
                 WHERE (project_id,operation_id)=(%s,%s) AND phase<>'restored'
                   AND (lease_until IS NULL OR lease_until<clock_timestamp()) RETURNING operation_id""", (token,project,operation)).fetchone()
            if row is None:
                raise StoreError("state_lease_unavailable")
        return token

    def _locked(self, db, project, operation, token):
        row = db.execute("""SELECT o.*,s.contract,s.endpoint_fingerprint FROM redrag.state_operations o
               JOIN redrag.state_spaces s USING (project_id,target_id,space_id)
               WHERE (o.project_id,o.operation_id)=(%s,%s) AND o.lease_token=%s AND o.lease_until>clock_timestamp() FOR UPDATE OF o""",
               (project,operation,token)).fetchone()
        if row is None:
            raise StoreError("state_lease_unavailable")
        return row

    def renew(self, project: str, operation: str, token: str) -> None:
        with self.store._connect() as db:
            self._locked(db,project,operation,token)
            db.execute("UPDATE redrag.state_operations SET lease_until=clock_timestamp()+interval '30 seconds' WHERE (project_id,operation_id)=(%s,%s)",
                       (project,operation))


class StateWorker:
    """Reload every request, secret reference and checkpoint from PostgreSQL."""

    def __init__(self, control: StateControl, vault: SecretVault, endpoint: LocalStateEndpoint, *, target_scope=None):
        if vault._store is not control.store:
            raise StoreError("invalid_configuration")
        self.control,self.vault,self.endpoint = control,vault,endpoint
        self.target_scope = None if target_scope is None else tuple(map(_id,target_scope))
        if self.target_scope is not None and len(self.target_scope)!=2:
            raise StoreError('invalid_configuration')

    def _call(self, project, operation, token, action, *, recovery=False, release_space=True):
        preflight=getattr(self.endpoint,'preflight',None)
        if preflight is not None:preflight()
        # The sent record commits BEFORE network I/O. A process death leaves an
        # uncertain operation and a held space; it cannot silently resend apply.
        with self.control.store._connect() as db:
            if action=='apply':
                from redrag.service.admission import require_admission
                require_admission(db)
            row = self.control._locked(db,project,operation,token)
            if self.target_scope is not None and (row['project_id'],row['target_id'])!=self.target_scope:
                raise StoreError('state_contract_mismatch')
            if row["endpoint_fingerprint"] != self.endpoint.fingerprint:
                raise StoreError("state_contract_mismatch")
            if not recovery and row["cancelled"]:
                raise StoreError("state_cancelled")
            column,limit = ("recovery_used",16) if recovery else ("work_used",row["work_limit"])
            if row[column] >= limit:
                raise StoreError("state_recovery_budget_exceeded" if recovery else "budget_exceeded")
            baseline = row["baseline"]
            generation = row["generation"]
            if action == "apply" and row["phase"] != "prepared":
                raise StoreError("state_readback_required")
            if action in {"apply","restore"} and baseline is None:
                raise StoreError("state_readback_required")
            scope = {k:row[k] for k in ("project_id","target_id","space_id","operation_id","restore_id","request_fingerprint")}
            request = {"format":CONTRACT,"scope":scope,"action":action,"request":row["request"],
                       "generation":generation,"baseline":None if baseline is None else {k:baseline[k] for k in ("baseline_ref","baseline_digest")}}
            sequence = row["work_used"] + row["recovery_used"] + 1
            phase = {"apply":"sent","restore":"restore_pending"}.get(action,row["phase"])
            db.execute(f"UPDATE redrag.state_operations SET {column}={column}+1,phase=%s WHERE (project_id,operation_id)=(%s,%s)", (phase,project,operation))
            db.execute("INSERT INTO redrag.state_operation_calls(project_id,operation_id,sequence,action) VALUES (%s,%s,%s,%s)",
                       (project,operation,sequence,action))
        report = None
        try:
            credential = self.vault.read(project,row["target_id"],row["contract"]["credential_ref"],"1")
            verifier = self.vault.read(project,row["target_id"],row["contract"]["verifier_ref"],"1")
            if len(credential) != 32 or len(verifier) != 32 or credential == verifier:
                raise StoreError("key_unavailable")
            report = validate_readback(self.endpoint.exchange(request,credential),request,verifier)
            if row["contract"].get("effect_readback") and "effect" not in report:
                raise StoreError("state_effect_unconfirmed")
            if baseline is not None and any(report[k] != baseline[k] for k in ("baseline_ref","baseline_digest")):
                raise StoreError("state_readback_unverified")
            if action == "apply" and (report["status"] != "applied" or report["fence"] != generation):
                raise StoreError("state_apply_unconfirmed")
            if action == "apply" and "effect" in report:
                if (row["request"]["action"] == "acl_revoke" and report["effect"]["allowed"]
                        or row["request"]["action"] == "cache_reset" and report["effect"]["cache_entries"] != 0
                        or row["request"]["action"] == "fixture_insert" and report["effect"]["slot_revision"] != row["request"]["fixture_revision"]):
                    raise StoreError("state_effect_unconfirmed")
            if action == "restore" and not self._restored(report,row):
                raise StoreError("state_restore_unconfirmed")
        except Exception as exc:
            reason = exc.code if isinstance(exc,StoreError) and exc.code in {
                "state_effect_unconfirmed","state_apply_unconfirmed","state_restore_unconfirmed","state_readback_unverified","key_unavailable"
            } else "state_readback_required"
            with self.control.store._connect() as db:
                self.control._locked(db,project,operation,token)
                db.execute("UPDATE redrag.state_operations SET phase='state_unknown',reason=%s WHERE (project_id,operation_id)=(%s,%s)",(reason,project,operation))
                db.execute("UPDATE redrag.state_operation_calls SET outcome='unknown',readback=%s WHERE (project_id,operation_id,sequence)=(%s,%s,%s)",
                           (Jsonb(report) if report is not None else None,project,operation,sequence))
            raise StoreError("state_readback_required") from None
        with self.control.store._connect() as db:
            self.control._locked(db,project,operation,token)
            db.execute("UPDATE redrag.state_operation_calls SET outcome='confirmed',readback=%s WHERE (project_id,operation_id,sequence)=(%s,%s,%s)",
                       (Jsonb(report),project,operation,sequence))
            if action == "inspect" and baseline is None:
                if report["status"] != "absent":
                    raise StoreError("state_baseline_unconfirmed")
                saved_baseline = {k:report[k] for k in ("baseline_ref","baseline_digest")}
                if "effect" in report:
                    saved_baseline["effect"] = report["effect"]
                db.execute("UPDATE redrag.state_operations SET baseline=%s,generation=%s,phase='prepared' WHERE (project_id,operation_id)=(%s,%s)",
                           (Jsonb(saved_baseline),report["fence"]+1,project,operation))
            elif action == "apply":
                db.execute("UPDATE redrag.state_operations SET phase='applied_confirmed',reason=NULL WHERE (project_id,operation_id)=(%s,%s)",(project,operation))
            elif action in {"status","restore"} and self._restored(report,row):
                phase = "restored" if release_space else "restored_check_pending"
                db.execute("UPDATE redrag.state_operations SET phase=%s,restored_at=clock_timestamp(),reason=NULL WHERE (project_id,operation_id)=(%s,%s)",(phase,project,operation))
                if release_space:
                    db.execute("UPDATE redrag.state_spaces SET active_operation=NULL WHERE (project_id,target_id,space_id)=(%s,%s,%s) AND active_operation=%s",
                               (project,row["target_id"],row["space_id"],operation))
        return report

    @staticmethod
    def _restored(report, row):
        return (row["baseline"] is not None and row["generation"] is not None
                and report["status"] == "restored" and report["fence"] >= row["generation"]+1
                and report["current_digest"] == row["baseline"]["baseline_digest"]
                and ("effect" not in row["baseline"] or report.get("effect") == row["baseline"]["effect"]))

    def apply(self, project: str, operation: str) -> dict:
        token = self.control.claim(project,operation)
        try:
            row = self.control.detail(project,operation)
            if row["phase"] == "preparing":
                self._call(project,operation,token,"inspect")
            return self._call(project,operation,token,"apply")
        finally:
            self._release(project,operation,token)

    def recover(self, project: str, operation: str) -> dict:
        token = self.control.claim(project,operation)
        try:
            row = self.control.detail(project,operation)
            if row["baseline"] is None:
                self._call(project,operation,token,"inspect",recovery=True)
            report = self._call(project,operation,token,"status",recovery=True)
            if self.control.detail(project,operation)["phase"] != "restored":
                report = self._call(project,operation,token,"restore",recovery=True)
            return report
        finally:
            self._release(project,operation,token)

    def recover_expired(self) -> list[tuple[str,str,str]]:
        with self.control.store._connect() as db:
            scope_sql = '' if self.target_scope is None else ' AND (o.project_id,o.target_id)=(%s,%s)'
            parameters = (self.endpoint.fingerprint,) + (self.target_scope or ())
            rows = db.execute("""SELECT o.project_id,o.operation_id FROM redrag.state_operations o
                 JOIN redrag.state_spaces s USING (project_id,target_id,space_id)
                 WHERE s.endpoint_fingerprint=%s"""+scope_sql+""" AND o.phase<>'restored' AND o.recovery_used<16
                   AND (o.lease_until IS NULL OR o.lease_until<clock_timestamp()) ORDER BY o.created_at LIMIT 32""",parameters).fetchall()
        outcomes = []
        for row in rows:
            try:
                self.recover(row["project_id"],row["operation_id"])
                outcome = "restored"
            except StoreError as exc:
                outcome = exc.code
            outcomes.append((row["project_id"],row["operation_id"],outcome))
        return outcomes

    def _release(self, project, operation, token):
        # Release only the worker lease, NEVER the space lock.
        with self.control.store._connect() as db:
            db.execute("UPDATE redrag.state_operations SET lease_until=NULL,lease_token=NULL WHERE (project_id,operation_id,lease_token)=(%s,%s,%s)", (project,operation,token))
