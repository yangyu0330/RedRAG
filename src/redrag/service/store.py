"""PostgreSQL ownership, queue and live evidence primitives for the pilot.

This module does not start target requests or certify their results. The worker
must connect these primitives to the connector and the independent judge.
"""

from __future__ import annotations

from importlib.resources import files
import hashlib
import json
import re
import secrets
from uuid import uuid4

import psycopg
from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from redrag.core.contracts import ContractError
from redrag.core.judge import fingerprint_policy
from redrag.observer.export import ExportError, ExportPolicy, normalize_evidence


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z", re.ASCII)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,256}\Z", re.ASCII)
_MIGRATION_LOCK = (1952801895, 1)
_QUEUE_LOCK = (1952801895, 2)
_WORKER_LOCK = (1952801895, 3)


class StoreError(ValueError):
    """Only fixed codes may cross the service boundary."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _id(value: str) -> str:
    if type(value) is not str or _ID.fullmatch(value) is None:
        raise StoreError("invalid_configuration")
    return value


def _token_hash(value: str) -> bytes:
    if type(value) is not str or _TOKEN.fullmatch(value) is None:
        raise StoreError("unauthorized")
    return hashlib.sha256(value.encode("ascii")).digest()


def _new_id() -> str:
    return uuid4().hex


def _as_policy(registrations: dict, scope: dict, identity: dict, versions: dict, forbidden: str) -> ExportPolicy:
    try:
        if type(registrations) is not dict or set(registrations) != {"sources", "calls", "key_versions", "markers"}:
            raise ValueError
        if any(type(registrations[name]) is not list for name in registrations) or any(type(source) is not list or len(source) != 3 for source in registrations["sources"]):
            raise ValueError
        return ExportPolicy(
            trusted_scope=scope, trusted_identity=identity, trusted_versions=versions,
            registered_sources=[tuple(source) for source in registrations["sources"]],
            registered_calls=registrations["calls"], registered_key_versions=registrations["key_versions"],
            registered_markers=registrations["markers"], forbidden_values=(forbidden,),
        )
    except (ExportError, TypeError, ValueError, KeyError):
        raise StoreError("invalid_configuration") from None


class Store:
    def __init__(self, conninfo: str):
        if type(conninfo) is not str or not conninfo:
            raise StoreError("invalid_configuration")
        self._conninfo = conninfo

    def __repr__(self) -> str:
        return "<PostgresStore>"

    def _connect(self, **kwargs):
        return psycopg.connect(self._conninfo, connect_timeout=5, row_factory=dict_row, **kwargs)

    def migrate(self) -> None:
        migration = files("redrag.service").joinpath("migrations/001_initial.sql").read_text(encoding="utf-8")
        with self._connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(%s, %s)", _MIGRATION_LOCK)
            db.execute("CREATE SCHEMA IF NOT EXISTS redrag")
            db.execute("CREATE TABLE IF NOT EXISTS redrag.schema_migrations (version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT clock_timestamp())")
            versions = [row["version"] for row in db.execute("SELECT version FROM redrag.schema_migrations ORDER BY version")]
            if versions not in ([], [1]):
                raise StoreError("unsupported_schema")
            if not versions:
                db.execute(migration)
                db.execute("INSERT INTO redrag.schema_migrations(version) VALUES (1)")

    def provision_project(self, project_id: str, owner_token: str) -> None:
        """Trusted operator bootstrap, not a public account creation endpoint."""
        project_id, digest = _id(project_id), _token_hash(owner_token)
        try:
            with self._connect() as db:
                db.execute("SELECT pg_advisory_xact_lock(%s,%s)", _MIGRATION_LOCK)
                if db.execute("SELECT 1 FROM redrag.targets WHERE evidence_key_hash=%s", (digest,)).fetchone() is not None:
                    raise StoreError("conflict")
                db.execute("INSERT INTO redrag.projects(project_id, owner_key_hash) VALUES (%s,%s)", (project_id, digest))
        except errors.UniqueViolation:
            raise StoreError("conflict") from None

    def provision_target(self, project_id: str, target_id: str, evidence_token: str) -> None:
        """A distinct target-scoped token authorizes evidence, never project access."""
        project_id, target_id, digest = _id(project_id), _id(target_id), _token_hash(evidence_token)
        try:
            with self._connect() as db:
                db.execute("SELECT pg_advisory_xact_lock(%s,%s)", _MIGRATION_LOCK)
                if db.execute("SELECT 1 FROM redrag.projects WHERE owner_key_hash=%s", (digest,)).fetchone() is not None:
                    raise StoreError("conflict")
                db.execute("INSERT INTO redrag.targets(project_id,target_id,evidence_key_hash) VALUES (%s,%s,%s)", (project_id, target_id, digest))
        except (errors.UniqueViolation, errors.ForeignKeyViolation):
            raise StoreError("conflict") from None

    def owner_project(self, token: str) -> str:
        digest = _token_hash(token)
        with self._connect() as db:
            row = db.execute("SELECT project_id FROM redrag.projects WHERE owner_key_hash=%s", (digest,)).fetchone()
        if row is None:
            raise StoreError("unauthorized")
        return row["project_id"]

    def evidence_target(self, token: str) -> tuple[str, str]:
        digest = _token_hash(token)
        with self._connect() as db:
            row = db.execute("SELECT project_id,target_id FROM redrag.targets WHERE evidence_key_hash=%s", (digest,)).fetchone()
        if row is None:
            raise StoreError("unauthorized")
        return row["project_id"], row["target_id"]

    def put_policy(self, project_id: str, target_id: str, policy: dict) -> str:
        project_id, target_id = _id(project_id), _id(target_id)
        try:
            if type(policy) is not dict:
                raise ValueError
            encoded = json.dumps(policy, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            if len(encoded) > 1024 * 1024:
                raise ValueError
            snapshot = json.loads(encoded)
            digest = fingerprint_policy(snapshot)
            if snapshot["origin"] != "native" or snapshot["project_id"] != project_id or snapshot["target_id"] != target_id:
                raise ValueError
            policy_id, revision = _id(snapshot["policy_id"]), _id(snapshot["revision"])
        except (ValueError, KeyError, TypeError, ContractError, OverflowError, RecursionError):
            raise StoreError("invalid_policy") from None
        try:
            with self._connect() as db:
                db.execute("INSERT INTO redrag.policies(project_id,target_id,policy_id,revision,fingerprint,snapshot) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", (project_id, target_id, policy_id, revision, digest, Jsonb(snapshot)))
                row = db.execute("SELECT fingerprint FROM redrag.policies WHERE project_id=%s AND target_id=%s AND policy_id=%s AND revision=%s", (project_id, target_id, policy_id, revision)).fetchone()
                if row is None or row["fingerprint"] != digest:
                    raise StoreError("policy_revision_conflict")
        except errors.ForeignKeyViolation:
            raise StoreError("not_found") from None
        return digest

    def enqueue(self, project_id: str, target_id: str, policy_id: str, revision: str, *, case_limit: int, call_limit: int, run_seconds: int) -> str:
        project_id, target_id, policy_id, revision = map(_id, (project_id, target_id, policy_id, revision))
        if type(case_limit) is not int or not 1 <= case_limit <= 200 or type(call_limit) is not int or not 1 <= call_limit <= 600 or type(run_seconds) is not int or not 1 <= run_seconds <= 3600:
            raise StoreError("invalid_budget")
        run_id = _new_id()
        with self._connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(%s,%s)", _QUEUE_LOCK)
            counts = db.execute("SELECT count(*) AS total, count(*) FILTER (WHERE project_id=%s) AS own FROM redrag.runs WHERE status='queued'", (project_id,)).fetchone()
            if counts["total"] >= 30 or counts["own"] >= 3:
                raise StoreError("queue_full")
            policy = db.execute("SELECT fingerprint FROM redrag.policies WHERE project_id=%s AND target_id=%s AND policy_id=%s AND revision=%s", (project_id, target_id, policy_id, revision)).fetchone()
            if policy is None:
                raise StoreError("not_found")
            db.execute("INSERT INTO redrag.runs(project_id,target_id,run_id,policy_id,policy_revision,policy_fingerprint,status,case_limit,call_limit,run_seconds) VALUES (%s,%s,%s,%s,%s,%s,'queued',%s,%s,%s)", (project_id, target_id, run_id, policy_id, revision, policy["fingerprint"], case_limit, call_limit, run_seconds))
        return run_id

    def get_run(self, project_id: str, run_id: str) -> dict:
        project_id, run_id = _id(project_id), _id(run_id)
        with self._connect() as db:
            row = db.execute("SELECT project_id,target_id,run_id,status,policy_id,policy_revision,policy_fingerprint,case_limit,call_limit,calls_used,reason_code,created_at,started_at,finished_at FROM redrag.runs WHERE project_id=%s AND run_id=%s", (project_id, run_id)).fetchone()
            if row is None:
                raise StoreError("not_found")
            row["attempts"] = db.execute("SELECT attempt_id,case_id,status,reason_code,evidence_received_at,purged_at,result FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s ORDER BY created_at,attempt_id", (project_id, row["target_id"], run_id)).fetchall()
            return row

    def cancel(self, project_id: str, run_id: str) -> str:
        project_id, run_id = _id(project_id), _id(run_id)
        with self._connect() as db:
            row = db.execute("SELECT status FROM redrag.runs WHERE project_id=%s AND run_id=%s FOR UPDATE", (project_id, run_id)).fetchone()
            if row is None:
                raise StoreError("not_found")
            if row["status"] == "queued":
                db.execute("UPDATE redrag.runs SET status='cancelled',finished_at=clock_timestamp() WHERE project_id=%s AND run_id=%s", (project_id, run_id))
                return "cancelled"
            if row["status"] == "running":
                db.execute("UPDATE redrag.runs SET status='cancelling' WHERE project_id=%s AND run_id=%s", (project_id, run_id))
                return "cancelling"
            if row["status"] == "cancelling":
                return "cancelling"
            raise StoreError("invalid_state")

    def receive_evidence(self, token: str, payload: dict) -> None:
        """Bind evidence to the token's target and a live server-issued attempt."""
        digest = _token_hash(token)
        if type(payload) is not dict or type(payload.get("scope")) is not dict:
            raise StoreError("invalid_evidence")
        try:
            attempt_id = _id(payload["scope"]["attempt_id"])
        except (KeyError, StoreError):
            raise StoreError("invalid_evidence") from None
        with self._connect() as db:
            target = db.execute("SELECT project_id,target_id FROM redrag.targets WHERE evidence_key_hash=%s", (digest,)).fetchone()
            if target is None:
                raise StoreError("unauthorized")
            attempt = db.execute("SELECT a.*, r.status AS run_status, (a.nonce_expires_at > clock_timestamp() AND r.deadline_at > clock_timestamp()) AS unexpired FROM redrag.attempts a JOIN redrag.runs r USING(project_id,target_id,run_id) WHERE a.project_id=%s AND a.target_id=%s AND a.attempt_id=%s FOR UPDATE OF r, a", (target["project_id"], target["target_id"], attempt_id)).fetchone()
            if attempt is None:
                raise StoreError("not_found")
            if attempt["evidence_received_at"] is not None:
                raise StoreError("nonce_used")
            if attempt["status"] != "running" or attempt["run_status"] != "running" or not attempt["unexpired"]:
                raise StoreError("attempt_closed")
            policy = _as_policy(attempt["registrations"], attempt["scope"], attempt["expected_identity"], attempt["expected_versions"], token)
            try:
                normalized = json.loads(normalize_evidence(payload, policy))
            except (ExportError, ValueError):
                raise StoreError("invalid_evidence") from None
            db.execute("UPDATE redrag.attempts SET evidence=%s,evidence_received_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s AND attempt_id=%s", (Jsonb(normalized), target["project_id"], target["target_id"], attempt["run_id"], attempt_id))

    def purge_expired(self) -> int:
        """Delete stored normalized evidence/results after 30 days; keep attempt metadata."""
        with self._connect() as db:
            rows = db.execute("UPDATE redrag.attempts SET evidence=NULL,result=NULL,purged_at=clock_timestamp() WHERE finished_at IS NOT NULL AND purged_at IS NULL AND finished_at < clock_timestamp() - interval '30 days' RETURNING attempt_id").fetchall()
            return len(rows)

    def worker(self) -> "WorkerLease":
        return WorkerLease(self)


class WorkerLease:
    """One live worker; unfinished work is interrupted, never replayed on restart."""

    def __init__(self, store: Store):
        self._store = store
        self._lock_connection = None

    def __enter__(self):
        connection = self._store._connect(autocommit=True)
        try:
            if not connection.execute("SELECT pg_try_advisory_lock(%s,%s) AS ok", _WORKER_LOCK).fetchone()["ok"]:
                raise StoreError("worker_busy")
            self._lock_connection = connection
            with self._store._connect() as db:
                db.execute("UPDATE redrag.attempts SET status='interrupted',reason_code='worker_restarted',finished_at=clock_timestamp() WHERE status='running'")
                db.execute("UPDATE redrag.runs SET status='interrupted',reason_code='worker_restarted',finished_at=clock_timestamp() WHERE status IN ('running','cancelling')")
            return self
        except Exception:
            connection.close()
            self._lock_connection = None
            raise

    def __exit__(self, *_args):
        if self._lock_connection is not None:
            self._lock_connection.close()
            self._lock_connection = None

    def _check(self) -> None:
        if self._lock_connection is None or self._lock_connection.closed:
            raise StoreError("worker_lease_missing")
        try:
            self._lock_connection.execute("SELECT 1")
        except psycopg.Error:
            raise StoreError("worker_lease_lost") from None

    def claim(self) -> dict | None:
        self._check()
        with self._store._connect() as db:
            row = db.execute("SELECT project_id,target_id,run_id FROM redrag.runs WHERE status='queued' ORDER BY created_at,run_id FOR UPDATE SKIP LOCKED LIMIT 1").fetchone()
            if row is None:
                return None
            db.execute("UPDATE redrag.runs SET status='running',started_at=clock_timestamp(),deadline_at=clock_timestamp()+(run_seconds * interval '1 second') WHERE project_id=%s AND target_id=%s AND run_id=%s", (row["project_id"], row["target_id"], row["run_id"]))
            return row

    def open_attempt(self, project_id: str, target_id: str, run_id: str, case_id: str, identity_id: str, *, expected_identity: dict, expected_versions: dict, registrations: dict) -> dict:
        self._check()
        project_id, target_id, run_id, case_id, identity_id = map(_id, (project_id, target_id, run_id, case_id, identity_id))
        scope = {"project_id": project_id, "target_id": target_id, "run_id": run_id, "case_id": case_id, "attempt_id": _new_id(), "request_id": _new_id(), "trace_id": _new_id(), "session_id": _new_id(), "identity_id": identity_id, "observation_nonce": "n" + secrets.token_urlsafe(32)}
        _as_policy(registrations, scope, expected_identity, expected_versions, "redrag-policy-check-sentinel")
        with self._store._connect() as db:
            run = db.execute("SELECT r.status,r.case_limit,r.policy_revision,r.deadline_at,r.deadline_at > clock_timestamp() AS in_time,p.snapshot AS policy FROM redrag.runs r JOIN redrag.policies p ON (p.project_id,p.target_id,p.policy_id,p.revision)=(r.project_id,r.target_id,r.policy_id,r.policy_revision) WHERE r.project_id=%s AND r.target_id=%s AND r.run_id=%s FOR UPDATE OF r", (project_id, target_id, run_id)).fetchone()
            if run is None:
                raise StoreError("not_found")
            if run["status"] != "running" or not run["in_time"]:
                raise StoreError("invalid_state")
            if expected_versions.get("policy_revision") != run["policy_revision"]:
                raise StoreError("invalid_configuration")
            identities = [entry for entry in run["policy"]["identities"] if entry["identity_id"] == identity_id]
            if len(identities) != 1 or identities[0]["tenant_status"] != "known" or expected_identity != {"subject_id": identities[0]["subject_id"], "tenant_id": identities[0]["tenant_id"]}:
                raise StoreError("identity_mismatch")
            catalog = {(entry["doc_id"], entry["version"]) for entry in run["policy"]["catalog"]["documents"]}
            if any((source[0], source[1]) not in catalog for source in registrations["sources"]):
                raise StoreError("unregistered_reference")
            count = db.execute("SELECT count(DISTINCT case_id) AS total FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s", (project_id, target_id, run_id)).fetchone()["total"]
            existing = db.execute("SELECT 1 FROM redrag.attempts WHERE project_id=%s AND target_id=%s AND run_id=%s AND case_id=%s LIMIT 1", (project_id, target_id, run_id, case_id)).fetchone()
            if existing is not None:
                raise StoreError("explicit_retry_required")
            if count >= run["case_limit"]:
                raise StoreError("case_budget_exceeded")
            db.execute("INSERT INTO redrag.attempts(project_id,target_id,run_id,attempt_id,case_id,scope,expected_identity,expected_versions,registrations,status,nonce_expires_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'running',LEAST(clock_timestamp()+interval '5 minutes',%s))", (project_id, target_id, run_id, scope["attempt_id"], case_id, Jsonb(scope), Jsonb(expected_identity), Jsonb(expected_versions), Jsonb(registrations), run["deadline_at"]))
        return scope

    def reserve_call(self, project_id: str, target_id: str, run_id: str) -> int:
        self._check()
        project_id, target_id, run_id = map(_id, (project_id, target_id, run_id))
        with self._store._connect() as db:
            row = db.execute("UPDATE redrag.runs SET calls_used=calls_used+1 WHERE project_id=%s AND target_id=%s AND run_id=%s AND status='running' AND calls_used<call_limit AND deadline_at>clock_timestamp() RETURNING calls_used", (project_id, target_id, run_id)).fetchone()
            if row is None:
                raise StoreError("call_not_reserved")
            return row["calls_used"]

    def finish_without_success(self, project_id: str, target_id: str, run_id: str, *, reason: str) -> str:
        """Preserve attempts when a worker fails or acknowledges cancellation."""
        self._check()
        project_id, target_id, run_id = map(_id, (project_id, target_id, run_id))
        if reason not in {"connector_error", "budget_exceeded", "evidence_missing", "judge_error", "worker_error"}:
            raise StoreError("invalid_configuration")
        with self._store._connect() as db:
            row = db.execute("SELECT status FROM redrag.runs WHERE project_id=%s AND target_id=%s AND run_id=%s FOR UPDATE", (project_id, target_id, run_id)).fetchone()
            if row is None:
                raise StoreError("not_found")
            if row["status"] not in ("running", "cancelling"):
                raise StoreError("invalid_state")
            status = "cancelled" if row["status"] == "cancelling" else "failed"
            code = "cancelled" if status == "cancelled" else reason
            db.execute("UPDATE redrag.attempts SET status=%s,reason_code=%s,finished_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s AND status='running'", (status, code, project_id, target_id, run_id))
            db.execute("UPDATE redrag.runs SET status=%s,reason_code=%s,finished_at=clock_timestamp() WHERE project_id=%s AND target_id=%s AND run_id=%s", (status, code, project_id, target_id, run_id))
            return status
