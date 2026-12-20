"""Record owner-requested repeats of an app's journaled display preference."""

import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from psycopg.types.json import Jsonb

from redrag.core.contracts import ContractError, _action_lookup
from redrag.core.provenance import canonical
from redrag.service.store import Store, StoreError, _QUEUE_LOCK, _id, _new_id


PREFERENCE_OPERATION = "display_preference_v1"
_DOMAIN = b"redrag-display-preference-retry-1\0"
_SCOPE = ("project_id", "target_id", "run_id", "attempt_id")
_RECEIPT_FIELDS = {
    *_SCOPE, "retry_id", "readback_id", "session_id", "original_operation_id", "restore_operation_id",
    "outcome", "before_revision", "after_revision", "before_state", "after_state",
}


def _attempt(db, project_id: str, run_id: str, attempt_id: str) -> dict:
    row = db.execute(
        """
        SELECT a.target_id,a.status,a.target_post_started,a.scope->>'session_id' AS session_id,
               a.scope->>'request_id' AS original_operation_id,r.deadline_at,r.purged_at,
               r.status AS run_status,r.calls_used,r.call_limit,t.preference_retry_enabled,t.readback_verifier,
               c.plan,p.snapshot AS policy
        FROM redrag.attempts a JOIN redrag.runs r USING (project_id,target_id,run_id)
        JOIN redrag.targets t USING (project_id,target_id)
        JOIN redrag.run_cases c USING (project_id,target_id,run_id,case_id)
        JOIN redrag.policies p ON (p.project_id,p.target_id,p.policy_id,p.revision,p.fingerprint)
            =(r.project_id,r.target_id,r.policy_id,r.policy_revision,r.policy_fingerprint)
        WHERE (a.project_id,a.run_id,a.attempt_id)=(%s,%s,%s)
        FOR UPDATE OF r,a FOR SHARE OF t
        """,
        (project_id, run_id, attempt_id),
    ).fetchone()
    if row is None:
        raise StoreError("not_found")
    return row


def _checked_restoration(db, scope: tuple, attempt: dict, *, budget_reserved: bool = False) -> dict:
    terminal = {"failed", "interrupted", "cancelled"}
    if (not attempt["preference_retry_enabled"] or not attempt["readback_verifier"] or not attempt["target_post_started"]
            or attempt["status"] not in terminal or attempt["run_status"] not in terminal or attempt["purged_at"] is not None
            or attempt["deadline_at"] is None or not attempt["session_id"] or not attempt["original_operation_id"]):
        raise StoreError("state_check_required")
    plan, policy = attempt["plan"], attempt["policy"]
    try:
        permission_for = _action_lookup(policy)
        permitted = policy["origin"] == "native" and all(
            permission_for(plan["identity_id"], source, version, action) == "ALLOW"
            for source, version in plan["required_resources"] for action in ("context_read", "model_use")
        )
    except ContractError:
        permitted = False
    if not permitted:
        raise StoreError("state_check_required")
    if not budget_reserved and attempt["calls_used"] >= attempt["call_limit"]:
        raise StoreError("budget_exceeded")
    project_id, target_id, run_id, attempt_id = scope
    locks = db.execute(
        """
        SELECT run_id,attempt_id FROM redrag.target_cleanup_required
        WHERE (project_id,target_id)=(%s,%s) LIMIT 2
        """,
        (project_id, target_id),
    ).fetchall()
    if locks != [{"run_id": run_id, "attempt_id": attempt_id}]:
        raise StoreError("state_check_required")
    latest = db.execute(
        """
        SELECT readback_id,state_check,state_checkpoint,
               LEAST(expires_at,%s) AS retry_deadline,
               LEAST(expires_at,%s)>clock_timestamp() AS retry_active
        FROM redrag.attempt_state_readbacks
        WHERE (project_id,target_id,run_id,attempt_id)=(%s,%s,%s,%s)
        ORDER BY requested_at DESC,readback_id DESC LIMIT 1 FOR SHARE
        """,
        (attempt["deadline_at"], attempt["deadline_at"], *scope),
    ).fetchone()
    if (latest is None or not latest["retry_active"] or latest["state_check"] != "restoration_confirmed"
            or latest["state_checkpoint"].get("operation_kind") != PREFERENCE_OPERATION):
        raise StoreError("state_check_required")
    return latest


def request_preference_retry(store: Store, project_id: str, run_id: str, attempt_id: str) -> str:
    project_id, run_id, attempt_id = map(_id, (project_id, run_id, attempt_id))
    with store._connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(%s,%s)", _QUEUE_LOCK)
        attempt = _attempt(db, project_id, run_id, attempt_id)
        scope = (project_id, attempt["target_id"], run_id, attempt_id)
        previous = db.execute(
            """
            SELECT retry_id FROM redrag.attempt_preference_retries
            WHERE (project_id,target_id,run_id,attempt_id)=(%s,%s,%s,%s)
            """,
            scope,
        ).fetchone()
        if previous is not None:
            return previous["retry_id"]
        restored = _checked_restoration(db, scope, attempt)
        retry_id = _new_id()
        db.execute(
            """
            INSERT INTO redrag.attempt_preference_retries(project_id,target_id,run_id,attempt_id,readback_id,retry_id,expires_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            """,
            (*scope, restored["readback_id"], retry_id, restored["retry_deadline"]),
        )
        return retry_id


def _retry(db, project_id: str, target_id: str, retry_id: str) -> dict:
    row = db.execute(
        """
        SELECT d.*,d.expires_at>clock_timestamp() AS active,a.scope->>'session_id' AS session_id,
               a.scope->>'request_id' AS original_operation_id,s.state_checkpoint,s.current_revision,
               t.readback_verifier
        FROM redrag.attempt_preference_retries d JOIN redrag.attempts a USING (project_id,target_id,run_id,attempt_id)
        JOIN redrag.attempt_state_readbacks s USING (project_id,target_id,run_id,attempt_id,readback_id)
        JOIN redrag.targets t USING (project_id,target_id)
        WHERE (d.project_id,d.target_id,d.retry_id)=(%s,%s,%s)
        FOR UPDATE OF d
        """,
        (project_id, target_id, retry_id),
    ).fetchone()
    if row is None:
        raise StoreError("not_found")
    return row


def _ticket(row: dict) -> dict:
    return {
        **{name: row[name] for name in (*_SCOPE, "retry_id", "readback_id", "session_id", "original_operation_id", "expires_at")},
        "restore_operation_id": row["state_checkpoint"]["restoration"]["operation_id"],
        "before_state": row["state_checkpoint"]["before"],
        "expected_applied_state": row["state_checkpoint"]["applied"],
        "expected_revision": row["current_revision"],
        "operation_kind": PREFERENCE_OPERATION,
    }


def claim_preference_retry(store: Store, token: str, retry_id: str) -> dict:
    project_id, target_id = store.evidence_target(token)
    retry_id = _id(retry_id)
    with store._connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(%s,%s)", _QUEUE_LOCK)
        row = _retry(db, project_id, target_id, retry_id)
        if row["receipt"] is not None or not row["active"]:
            raise StoreError("attempt_closed")
        budget_reserved = row["claimed_at"] is not None
        run_id, attempt_id = row["run_id"], row["attempt_id"]
        attempt = _attempt(db, project_id, run_id, attempt_id)
        scope = (project_id, target_id, run_id, attempt_id)
        restored = _checked_restoration(db, scope, attempt, budget_reserved=budget_reserved)
        if restored["readback_id"] != row["readback_id"]:
            raise StoreError("state_check_required")
        if budget_reserved:
            return _ticket(row)
        reserved = db.execute(
            """
            UPDATE redrag.runs SET calls_used=calls_used+1
            WHERE (project_id,target_id,run_id)=(%s,%s,%s)
                AND calls_used<call_limit AND deadline_at>clock_timestamp() AND %s>clock_timestamp()
            RETURNING 1
            """,
            (*scope[:3], row["expires_at"]),
        ).fetchone()
        if reserved is None:
            raise StoreError("budget_exceeded")
        db.execute(
            "UPDATE redrag.attempt_preference_retries SET claimed_at=clock_timestamp() WHERE (project_id,target_id,retry_id)=(%s,%s,%s)",
            (project_id, target_id, retry_id),
        )
        return _ticket(row)


def _validate_receipt(payload: dict) -> tuple[dict, str]:
    if type(payload) is not dict or payload.keys() != {"body", "signature"}:
        raise StoreError("invalid_evidence")
    body, signature = payload["body"], payload["signature"]
    if (type(body) is not dict or body.keys() != _RECEIPT_FIELDS or type(signature) is not str
            or re.fullmatch(r"[a-f0-9]{128}", signature) is None):
        raise StoreError("invalid_evidence")
    for name in ("before_revision", "after_revision"):
        value = body[name]
        if value is not None and (type(value) is not int or not 0 <= value < 2**53):
            raise StoreError("invalid_evidence")
    for name in ("before_state", "after_state"):
        value = body[name]
        if value is not None and (type(value) is not str or re.fullmatch(r"[a-f0-9]{64}", value) is None):
            raise StoreError("invalid_evidence")
    try:
        for name in (*_SCOPE, "retry_id", "readback_id", "session_id", "original_operation_id", "restore_operation_id"):
            _id(body[name])
    except StoreError:
        raise StoreError("invalid_evidence") from None
    if body["outcome"] not in ("applied", "rejected") or (body["before_revision"] is None) != (body["before_state"] is None):
        raise StoreError("invalid_evidence")
    return body, signature


def receive_preference_retry(store: Store, token: str, payload: dict) -> None:
    project_id, target_id = store.evidence_target(token)
    body, signature = _validate_receipt(payload)
    if (body["project_id"], body["target_id"]) != (project_id, target_id):
        raise StoreError("not_found")
    retry_id = body["retry_id"]
    with store._connect() as db:
        row = _retry(db, project_id, target_id, retry_id)
        ticket = _ticket(row)
        bound = (*_SCOPE, "retry_id", "readback_id", "session_id", "original_operation_id", "restore_operation_id")
        if any(ticket[name] != body[name] for name in bound) or row["readback_verifier"] is None:
            raise StoreError("not_found")
        try:
            Ed25519PublicKey.from_public_bytes(row["readback_verifier"]).verify(bytes.fromhex(signature), _DOMAIN + canonical(body))
        except (InvalidSignature, ValueError):
            raise StoreError("invalid_evidence") from None
        if row["receipt"] is not None:
            if row["receipt"] != payload:
                raise StoreError("nonce_used")
            return
        if row["claimed_at"] is None:
            raise StoreError("attempt_closed")
        if body["outcome"] == "applied":
            actual = (body["before_revision"], body["after_revision"], body["before_state"], body["after_state"])
            expected = (ticket["expected_revision"], ticket["expected_revision"] + 1, ticket["before_state"], ticket["expected_applied_state"])
            if actual != expected:
                raise StoreError("invalid_evidence")
        elif body["after_revision"] is not None or body["after_state"] is not None:
            raise StoreError("invalid_evidence")
        saved = db.execute(
            """
            UPDATE redrag.attempt_preference_retries SET receipt=%s,outcome=%s,observed_at=clock_timestamp()
            WHERE (project_id,target_id,retry_id)=(%s,%s,%s)
                AND claimed_at>clock_timestamp()-interval '30 days'
            RETURNING 1
            """,
            (Jsonb(payload), body["outcome"], project_id, target_id, retry_id),
        ).fetchone()
        if saved is None:
            raise StoreError("attempt_closed")


def preference_retry_history(db, project_id: str, target_id: str, run_id: str, attempt_id: str) -> dict | None:
    return db.execute(
        """
        SELECT retry_id,readback_id,issued_at,claimed_at,observed_at,outcome,
               receipt->'body'->>'before_revision' AS before_revision,receipt->'body'->>'after_revision' AS after_revision,
               CASE WHEN outcome IS NOT NULL THEN outcome WHEN claimed_at IS NOT NULL THEN 'unconfirmed'
                    WHEN expires_at>clock_timestamp() THEN 'requested' ELSE 'expired' END AS status
        FROM redrag.attempt_preference_retries
        WHERE (project_id,target_id,run_id,attempt_id)=(%s,%s,%s,%s)
        """,
        (project_id, target_id, run_id, attempt_id),
    ).fetchone()
