"""Bind target journal readbacks to existing uncertain attempts."""

import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from redrag.core.provenance import canonical
from redrag.service.store import Store, StoreError, _id, _new_id


_MAX_READBACKS = 8
_REPORT_FIELDS = ("journal_status", "operation_revision", "current_revision")
_SCOPE_FIELDS = ("project_id", "target_id", "run_id", "attempt_id", "operation_id", "session_id", "readback_id")
_READBACK_DOMAIN = b"redrag-attempt-state-readback-1\0"
_COLUMNS = """
    readback_id, requested_at, expires_at, observed_at, journal_status,
    operation_revision, current_revision,
    CASE WHEN observed_at IS NOT NULL THEN 'reported'
         WHEN expires_at > clock_timestamp() THEN 'pending' ELSE 'expired' END AS status
"""


def provision_readback_verifier(store: Store, project_id: str, target_id: str, public_key: bytes) -> None:
    """Install the independently obtained target signer through the operator's DB connection."""
    project_id, target_id = map(_id, (project_id, target_id))
    if type(public_key) is not bytes or len(public_key) != 32:
        raise StoreError("invalid_configuration")
    with store._connect() as db:
        row = db.execute(
            """
            UPDATE redrag.targets SET readback_verifier=%s
            WHERE (project_id,target_id)=(%s,%s)
                AND (readback_verifier IS NULL OR readback_verifier=%s)
            RETURNING target_id
            """,
            (public_key, project_id, target_id, public_key),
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


def receive_readback(store: Store, token: str, payload: dict) -> None:
    project_id, target_id = store.evidence_target(token)
    if type(payload) is not dict or set(payload) != {"body", "signature"}:
        raise StoreError("invalid_evidence")
    body, signature = payload["body"], payload["signature"]
    if (type(body) is not dict or set(body) != set(_SCOPE_FIELDS + _REPORT_FIELDS)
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

    key = (project_id, target_id, run_id, attempt_id, readback_id)
    with store._connect() as db:
        previous = db.execute(
            """
            SELECT s.journal_status,s.operation_revision,s.current_revision,t.readback_verifier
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
            if tuple(previous[field] for field in _REPORT_FIELDS) != (status, operation_revision, current_revision):
                raise StoreError("nonce_used")
            return
        confirmed = db.execute(
            """
            UPDATE redrag.attempt_state_readbacks
            SET journal_status=%s,operation_revision=%s,current_revision=%s,observed_at=clock_timestamp()
            WHERE (project_id,target_id,run_id,attempt_id,readback_id)=(%s,%s,%s,%s,%s)
                  AND expires_at>clock_timestamp()
            RETURNING readback_id
            """,
            (status, operation_revision, current_revision, *key),
        ).fetchone()
        if confirmed is None:
            raise StoreError("attempt_closed")
