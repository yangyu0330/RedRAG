"""Bind target journal readbacks to existing uncertain attempts."""

import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from psycopg import IsolationLevel
from psycopg.types.json import Jsonb

from redrag.core.provenance import canonical
from redrag.service.preference_retries import PREFERENCE_OPERATION, preference_retry_history
from redrag.service.store import Store, StoreError, _id, _new_id, _target_cleanup_required


_MAX_READBACKS = 8
_REPORT_FIELDS = ("journal_status", "operation_revision", "current_revision")
_SCOPE_FIELDS = ("project_id", "target_id", "run_id", "attempt_id", "operation_id", "session_id", "readback_id")
_BODY_FIELDS = frozenset(_SCOPE_FIELDS + _REPORT_FIELDS)
_STATE_DIGESTS = ("before", "applied", "current")
_READBACK_DOMAIN = b"redrag-attempt-state-readback-1\0"
_COLUMNS = """
    readback_id, requested_at, expires_at, observed_at, journal_status,
    operation_revision, current_revision, state_checkpoint, state_check,
    CASE WHEN observed_at IS NOT NULL THEN 'reported'
         WHEN expires_at > clock_timestamp() THEN 'pending' ELSE 'expired' END AS status
"""


def provision_readback_verifier(store: Store, project_id: str, target_id: str, public_key: bytes, *,
                                preference_retry: bool | None = None) -> None:
    """Install the independently obtained target signer through the operator's DB connection."""
    project_id, target_id = map(_id, (project_id, target_id))
    if type(public_key) is not bytes or len(public_key) != 32 or (preference_retry is not None and type(preference_retry) is not bool):
        raise StoreError("invalid_configuration")
    with store._connect() as db:
        row = db.execute(
            """
            UPDATE redrag.targets SET readback_verifier=%s,preference_retry_enabled=COALESCE(%s,preference_retry_enabled)
            WHERE (project_id,target_id)=(%s,%s)
                AND (readback_verifier IS NULL OR readback_verifier=%s)
            RETURNING target_id
            """,
            (public_key, preference_retry, project_id, target_id, public_key),
        ).fetchone()
        if row is None:
            raise StoreError("invalid_state")


def _history(db, project_id: str, target_id: str, run_id: str, attempt_id: str) -> list[dict]:
    return db.execute(
        f"""
        SELECT {_COLUMNS} FROM redrag.attempt_state_readbacks
        WHERE (project_id,target_id,run_id,attempt_id)=(%s,%s,%s,%s)
        ORDER BY requested_at, readback_id
        """,
        (project_id, target_id, run_id, attempt_id),
    ).fetchall()


def request_readback(store: Store, project_id: str, run_id: str, attempt_id: str) -> dict:
    project_id, run_id, attempt_id = map(_id, (project_id, run_id, attempt_id))
    with store._connect() as db:
        attempt = db.execute(
            """
            SELECT a.target_id, a.status, a.target_post_started, t.readback_verifier IS NOT NULL AS supported,
                   a.scope->>'request_id' AS operation_id, a.scope->>'session_id' AS session_id
            FROM redrag.attempts a JOIN redrag.targets t USING (project_id,target_id)
            WHERE a.project_id=%s AND a.run_id=%s AND a.attempt_id=%s FOR UPDATE OF a
            """,
            (project_id, run_id, attempt_id),
        ).fetchone()
        if attempt is None:
            raise StoreError("not_found")
        if (not attempt["supported"] or not attempt["target_post_started"]
                or attempt["status"] not in ("failed", "interrupted", "cancelled")
                or not attempt["operation_id"] or not attempt["session_id"]):
            raise StoreError("invalid_state")
        key = (project_id, attempt["target_id"], run_id, attempt_id)
        history = _history(db, *key)
        pending = next((entry for entry in history if entry["status"] == "pending"), None)
        if pending is not None:
            readback = pending
        else:
            if len(history) >= _MAX_READBACKS:
                raise StoreError("budget_exceeded")
            readback = db.execute(
                f"""
                INSERT INTO redrag.attempt_state_readbacks
                   (project_id,target_id,run_id,attempt_id,readback_id,expires_at)
                VALUES (%s,%s,%s,%s,%s,clock_timestamp()+interval '5 minutes')
                RETURNING {_COLUMNS}
                """,
                (*key, _new_id()),
            ).fetchone()
        return {
            "project_id": project_id, "run_id": run_id, "attempt_id": attempt_id, "target_id": attempt["target_id"],
            "operation_id": attempt["operation_id"], "session_id": attempt["session_id"], **readback,
        }


def list_readbacks(store: Store, project_id: str, run_id: str, attempt_id: str) -> list[dict]:
    project_id, run_id, attempt_id = map(_id, (project_id, run_id, attempt_id))
    with store._connect() as db:
        attempt = db.execute(
            "SELECT target_id FROM redrag.attempts WHERE project_id=%s AND run_id=%s AND attempt_id=%s",
            (project_id, run_id, attempt_id),
        ).fetchone()
        if attempt is None:
            raise StoreError("not_found")
        return _history(db, project_id, attempt["target_id"], run_id, attempt_id)


def attempt_recovery_history(store: Store, project_id: str, run_id: str, attempt_id: str) -> dict:
    """Read the saved attempt history and the local interlock in one snapshot."""
    project_id, run_id, attempt_id = map(_id, (project_id, run_id, attempt_id))
    with store._connect() as db:
        db.isolation_level = IsolationLevel.REPEATABLE_READ
        db.read_only = True
        attempt = db.execute(
            """
            SELECT a.target_id,a.case_id,a.scope->>'request_id' AS operation_id,r.calls_used,r.call_limit,
                   t.preference_retry_enabled,r.deadline_at>clock_timestamp() AND r.purged_at IS NULL AS retry_active,
                   clock_timestamp() AS checked_at
            FROM redrag.attempts a JOIN redrag.runs r USING (project_id,target_id,run_id)
            JOIN redrag.targets t USING (project_id,target_id)
            WHERE (a.project_id,a.run_id,a.attempt_id)=(%s,%s,%s)
            """,
            (project_id, run_id, attempt_id),
        ).fetchone()
        if attempt is None:
            raise StoreError("not_found")
        target_id = attempt["target_id"]
        readbacks = _history(db, project_id, target_id, run_id, attempt_id)
        latest = readbacks[-1] if readbacks else None
        retry = preference_retry_history(db, project_id, target_id, run_id, attempt_id)
        if retry is not None and retry["status"] == "requested" and (
            not attempt["preference_retry_enabled"] or not attempt["retry_active"]
            or latest is None or latest["readback_id"] != retry["readback_id"]
        ):
            retry["status"] = "unavailable"
        return {
            **attempt,
            "readbacks": readbacks,
            "cleanup_required": _target_cleanup_required(db, project_id, target_id),
            "preference_retry": retry,
            "preference_retry_ready": bool(
                retry is None and attempt["preference_retry_enabled"] and attempt["retry_active"]
                and attempt["calls_used"] < attempt["call_limit"] and latest
                and latest["state_check"] == "restoration_confirmed" and latest["expires_at"] > attempt["checked_at"]
                and latest["state_checkpoint"].get("operation_kind") == PREFERENCE_OPERATION
            ),
        }


def _read_state_checkpoint(body: dict) -> dict | None:
    if "state" not in body:
        return None
    state = body["state"]
    if (body["journal_status"] != "applied" or type(state) is not dict
            or state.keys() - {"operation_kind"} != set(_STATE_DIGESTS) | {"restoration"}
            or ("operation_kind" in state and state["operation_kind"] != PREFERENCE_OPERATION)
            or any(type(state[name]) is not str or re.fullmatch(r"[0-9a-f]{64}", state[name]) is None
                   for name in _STATE_DIGESTS)):
        raise StoreError("invalid_evidence")
    restoration = state["restoration"]
    if restoration is not None:
        if type(restoration) is not dict or restoration.keys() != {"operation_id", "revision", "baseline_readback_id"}:
            raise StoreError("invalid_evidence")
        try:
            _id(restoration["operation_id"])
            _id(restoration["baseline_readback_id"])
        except StoreError:
            raise StoreError("invalid_evidence") from None
        if type(restoration["revision"]) is not int or not 0 <= restoration["revision"] < 2**53:
            raise StoreError("invalid_evidence")
    return state


def _state_check(db, attempt_key, requested_at, body: dict, state: dict) -> str:
    applied_revision, current_revision = body["operation_revision"], body["current_revision"]
    restoration = state["restoration"]
    if state["before"] == state["applied"]:
        return "state_unconfirmed"
    if restoration is None:
        return ("baseline_confirmed" if state["current"] == state["applied"] and current_revision == applied_revision
                else "state_unconfirmed")
    if (restoration["operation_id"] == body["operation_id"] or state["current"] != state["before"]
            or not applied_revision < restoration["revision"] == current_revision):
        return "state_unconfirmed"
    baseline = db.execute(
        """
        SELECT 1 FROM redrag.attempt_state_readbacks
        WHERE (project_id,target_id,run_id,attempt_id,readback_id)=(%s,%s,%s,%s,%s)
            AND observed_at<=%s AND state_check='baseline_confirmed' AND operation_revision=%s
            AND state_checkpoint->>'before'=%s AND state_checkpoint->>'applied'=%s
            AND state_checkpoint->>'operation_kind' IS NOT DISTINCT FROM %s
        """,
        (*attempt_key, restoration["baseline_readback_id"], requested_at, applied_revision,
         state["before"], state["applied"], state.get("operation_kind")),
    ).fetchone()
    return "restoration_confirmed" if baseline is not None else "state_unconfirmed"


def receive_readback(store: Store, token: str, payload: dict) -> None:
    project_id, target_id = store.evidence_target(token)
    if type(payload) is not dict or set(payload) != {"body", "signature"}:
        raise StoreError("invalid_evidence")
    body, signature = payload["body"], payload["signature"]
    if (type(body) is not dict or body.keys() - {"state"} != _BODY_FIELDS
            or type(signature) is not str or re.fullmatch(r"[a-f0-9]{128}", signature) is None):
        raise StoreError("invalid_evidence")
    try:
        reported_project, reported_target, run_id, attempt_id, operation_id, session_id, readback_id = (
            _id(body[field]) for field in _SCOPE_FIELDS
        )
    except StoreError:
        raise StoreError("invalid_evidence") from None
    if (reported_project, reported_target) != (project_id, target_id):
        raise StoreError("not_found")
    status, operation_revision, current_revision = (body[key] for key in _REPORT_FIELDS)
    if status not in ("applied", "rejected", "in_progress", "unknown"):
        raise StoreError("invalid_evidence")
    if any(value is not None and (type(value) is not int or not 0 <= value < 2**53)
           for value in (operation_revision, current_revision)):
        raise StoreError("invalid_evidence")
    if status == "applied":
        if operation_revision is None or current_revision is None or current_revision < operation_revision:
            raise StoreError("invalid_evidence")
    elif operation_revision is not None:
        raise StoreError("invalid_evidence")
    state = _read_state_checkpoint(body)

    key = (project_id, target_id, run_id, attempt_id, readback_id)
    with store._connect() as db:
        previous = db.execute(
            """
            SELECT s.journal_status,s.operation_revision,s.current_revision,s.state_checkpoint,
                   s.requested_at,t.readback_verifier
            FROM redrag.attempt_state_readbacks s JOIN redrag.attempts a
                USING (project_id,target_id,run_id,attempt_id)
            JOIN redrag.targets t USING (project_id,target_id)
            WHERE (project_id,target_id,run_id,attempt_id,readback_id)=(%s,%s,%s,%s,%s)
                AND a.scope->>'request_id'=%s AND a.scope->>'session_id'=%s
            FOR UPDATE OF s
            """,
            (*key, operation_id, session_id),
        ).fetchone()
        if previous is None or previous["readback_verifier"] is None:
            raise StoreError("not_found")
        try:
            Ed25519PublicKey.from_public_bytes(previous["readback_verifier"]).verify(
                bytes.fromhex(signature), _READBACK_DOMAIN + canonical(body)
            )
        except (ValueError, InvalidSignature):
            raise StoreError("invalid_evidence") from None
        if previous["journal_status"] is not None:
            if (tuple(previous[field] for field in _REPORT_FIELDS) != (status, operation_revision, current_revision)
                    or previous["state_checkpoint"] != state):
                raise StoreError("nonce_used")
            return
        check = _state_check(db, key[:-1], previous["requested_at"], body, state) if state is not None else None
        confirmed = db.execute(
            """
            UPDATE redrag.attempt_state_readbacks
            SET journal_status=%s,operation_revision=%s,current_revision=%s,
                state_checkpoint=%s,state_check=%s,observed_at=clock_timestamp()
            WHERE (project_id,target_id,run_id,attempt_id,readback_id)=(%s,%s,%s,%s,%s)
                  AND expires_at>clock_timestamp()
            RETURNING readback_id
            """,
            (status, operation_revision, current_revision, Jsonb(state) if state is not None else None, check, *key),
        ).fetchone()
        if confirmed is None:
            raise StoreError("attempt_closed")
