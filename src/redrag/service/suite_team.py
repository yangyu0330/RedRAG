"""Access and monthly project limits for the SDK workspace. Never contact recipients."""

from __future__ import annotations

import secrets
from contextlib import contextmanager
from dataclasses import dataclass

from redrag.core.provenance import digest
from redrag.sdk.ledger import LocalError
from redrag.sdk.suite_contract import steps
from redrag.sdk.suite_inventory import require
from redrag.service.store import StoreError, _id, _new_id, _token_hash
from redrag.service.web_store import _username

PERIOD = "(date_trunc('month', clock_timestamp() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')"
INTERVALS = {0: "중지", 60: "한 시간마다", 360: "6시간마다", 1440: "하루마다", 10080: "일주일마다"}
LEVELS = {"viewer": 0, "operator": 1, "owner": 2}
TOPICS = {
    "connect": "연결·설치",
    "evidence": "관측·판정",
    "restore": "잠금·복구",
    "account": "계정·공유",
    "privacy": "자료 삭제·보관",
    "billing": "요금·결제",
}


@dataclass(frozen=True)
class Access:
    project: str
    role: str
    device: str | None

    @property
    def ref(self):
        if not self.device:
            raise StoreError("suite_device_required")
        return self.project, self.device


@contextmanager
def access(store, user, project, level="viewer", *, shared=None):
    with store.web_transaction() as db:
        row = db.execute(
            """
            SELECT username FROM redrag.web_projects WHERE project_id=%s FOR UPDATE
        """,
            (_id(project),),
        ).fetchone()
        if not row:
            raise StoreError("not_found")
        role = "owner" if row["username"] == user else None
        if not role:
            member = db.execute(
                """
                SELECT role FROM redrag.suite_members WHERE project_id=%s AND username=%s
            """,
                (project, user),
            ).fetchone()
            role = member["role"] if member else None
        if (
            not role
            and shared
            and level == "viewer"
            and db.execute(
                """
                SELECT 1 FROM redrag.suite_shares WHERE project_id=%s AND run_id=%s
                AND recipient=%s AND expires>clock_timestamp()
            """,
                (project, shared, user),
            ).fetchone()
        ):
            role = "guest"
        if not role or role != "guest" and LEVELS[role] < LEVELS[level]:
            raise StoreError("not_found")
        device = db.execute(
            """
            SELECT device_id FROM redrag.guided_devices WHERE project_id=%s AND state='active'
        """,
            (project,),
        ).fetchone()
        try:
            yield db, Access(project, role, device["device_id"] if device else None)
        except LocalError as exc:
            raise StoreError(str(exc)) from None


def invite(db, project, owner, recipient, role):
    recipient = _username(recipient)
    require(role in {"viewer", "operator"} and recipient != owner)
    # Bind to an existing account. Account erasure takes the conflicting row lock
    # and withdraws outstanding invitations before an alias can be registered again.
    if not db.execute(
        "SELECT 1 FROM redrag.web_users WHERE username=%s FOR KEY SHARE", (recipient,)
    ).fetchone():
        raise StoreError("not_found")
    if (
        db.execute("SELECT count(*) n FROM redrag.suite_invites WHERE project_id=%s", (project,)).fetchone()[
            "n"
        ]
        >= 40
    ):
        raise StoreError("suite_limit")
    secret = secrets.token_hex(32)
    db.execute(
        """
        INSERT INTO redrag.suite_invites(project_id,recipient,role,token_hash) VALUES (%s,%s,%s,%s)
        ON CONFLICT(project_id,recipient) DO UPDATE SET role=excluded.role, token_hash=excluded.token_hash,
        expires=excluded.expires
    """,
        (project, recipient, role, _token_hash(secret)),
    )
    return secret


def accept(store, user, secret):
    token = _token_hash(secret)
    with store._connect() as db:
        row = db.execute(
            """
            SELECT p.project_id FROM redrag.web_projects p JOIN redrag.suite_invites i USING(project_id)
            WHERE i.token_hash=%s AND i.recipient=%s FOR UPDATE OF p
        """,
            (token, user),
        ).fetchone()
        if not row:
            raise StoreError("not_found")
        row = db.execute(
            """
            DELETE FROM redrag.suite_invites WHERE token_hash=%s AND recipient=%s AND expires>clock_timestamp()
            RETURNING project_id,role
        """,
            (token, user),
        ).fetchone()
        if not row:
            raise StoreError("not_found")
        db.execute(
            """
            INSERT INTO redrag.suite_members(project_id,username,role) VALUES (%s,%s,%s)
            ON CONFLICT(project_id,username) DO UPDATE SET role=excluded.role
        """,
            (row["project_id"], user, row["role"]),
        )
        return row["project_id"]


def remove(db, project, user):
    ref = (project, _username(user))
    db.execute("DELETE FROM redrag.suite_invites WHERE project_id=%s AND recipient=%s", ref)
    db.execute("DELETE FROM redrag.suite_members WHERE project_id=%s AND username=%s", ref)
    db.execute("DELETE FROM redrag.suite_shares WHERE project_id=%s AND recipient=%s", ref)
    db.execute("DELETE FROM redrag.suite_seen WHERE project_id=%s AND username=%s", ref)


def share(db, project, run_id, recipient, *, delete=False):
    user = _username(recipient)
    if delete:
        db.execute(
            "DELETE FROM redrag.suite_shares WHERE project_id=%s AND run_id=%s AND recipient=%s",
            (project, run_id, user),
        )
        return
    if not db.execute(
        """
        INSERT INTO redrag.suite_shares(project_id,run_id,recipient)
        SELECT project_id,run_id,%s FROM redrag.suite_runs
        WHERE project_id=%s AND run_id=%s AND status='done' AND created_at>clock_timestamp()-interval '30 days'
          AND EXISTS(SELECT 1 FROM redrag.web_users WHERE username=%s)
        ON CONFLICT(project_id,run_id,recipient) DO UPDATE SET expires=excluded.expires RETURNING 1
    """,
        (user, project, run_id, user),
    ).fetchone():
        raise StoreError("not_found")


def alert(db, project, kind, run=None):
    db.execute(
        "INSERT INTO redrag.suite_alerts(project_id,kind,run_id) VALUES(%s,%s,%s)", (project, kind, run)
    )


def usage(db, project):
    config = (
        db.execute(
            """
        SELECT *,coalesce(plan_until>clock_timestamp(),false) AS paid FROM redrag.suite_config WHERE project_id=%s
    """,
            (project,),
        ).fetchone()
        or {}
    )
    row = db.execute(
        f"""
        SELECT count(*) AS runs,coalesce(sum(coalesce(calls,reserved)),0) AS charged,
            coalesce(sum(calls),0) AS calls,coalesce(sum(tokens),0) AS tokens,
            coalesce(sum(unknown_usage),0) AS unknown, count(*) FILTER (WHERE calls IS NULL) AS pending,
            coalesce(sum(price::bigint*tokens),0)/1000 AS cost,
            count(*) FILTER (WHERE price IS NULL AND tokens>0) AS unpriced
        FROM redrag.suite_usage WHERE project_id=%s AND created_at>={PERIOD}
    """,
        (project,),
    ).fetchone()
    return dict(
        **row,
        paid=config.get("paid", False),
        limit=2000 if config.get("paid") else 200,
        price=config.get("cost_per_thousand"),
        call_limit=config.get("call_limit"),
        expires=config.get("plan_until"),
        sandbox=config.get("sandbox_until"),
    )


def reserve(db, project, run, offer):
    value = usage(db, project)
    maximum = offer["max_calls"] * len(steps(offer))
    if value["runs"] >= value["limit"] or (
        value["call_limit"] is not None and value["charged"] + maximum > value["call_limit"]
    ):
        raise StoreError("budget_exceeded")
    db.execute(
        """
        INSERT INTO redrag.suite_usage(project_id,run_id,reserved,price) VALUES(%s,%s,%s,%s)
    """,
        (project, run, maximum, value["price"]),
    )


def settle(db, project, run, result):
    # Incomplete evidence retains the conservative reservation.
    db.execute(
        """
        UPDATE redrag.suite_usage SET calls=%s,tokens=%s,unknown_usage=%s WHERE project_id=%s AND run_id=%s
    """,
        (
            result["calls"] if result["complete"] else None,
            result["tokens"],
            result["unknown_usage"],
            project,
            run,
        ),
    )
    alert(db, project, "locked" if result["locked"] else result["verdict"], run)


def revoke_access(db, username=None):
    """Called during account recovery and restore. Never restore previously revoked credentials."""
    for name in ("suite_invites", "suite_members", "suite_shares", "suite_ci"):
        if username is None:
            db.execute(f"DELETE FROM redrag.{name}")
        else:
            col = {
                "suite_members": "username",
                "suite_invites": "recipient",
                "suite_shares": "recipient",
            }.get(name)
            db.execute(
                f"DELETE FROM redrag.{name} WHERE project_id IN "
                "(SELECT project_id FROM redrag.web_projects WHERE username=%s)"
                + (f" OR {col}=%s" if col else ""),
                (username, username) if col else (username,),
            )
    where = (
        " WHERE project_id IN (SELECT project_id FROM redrag.web_projects WHERE username=%s)"
        if username
        else " WHERE true"
    )
    args = (username,) if username else ()
    db.execute("UPDATE redrag.suite_cases SET schedule_minutes=NULL,next_due=NULL" + where, args)
    db.execute(
        "UPDATE redrag.suite_runs SET status='cancelled',finished_at=clock_timestamp()"
        + where
        + " AND status='queued'",
        args,
    )


def support(db, project, topic, code):
    require(topic in TOPICS and code in {"setup", "failure", "question", "request"})
    n = db.execute(
        """
        SELECT count(*) n FROM redrag.suite_tickets WHERE project_id=%s AND status<>'closed'
    """,
        (project,),
    ).fetchone()["n"]
    require(n < 10, "suite_limit")
    key = _new_id()
    db.execute(
        """
        INSERT INTO redrag.suite_tickets(project_id,ticket_id,topic,code,status) VALUES(%s,%s,%s,%s,'open')
    """,
        (project, key, topic, code),
    )
    return key


def revoke_ci(db, ref, name):
    """Invalidate the key and leave no unclaimed jobs behind on rotation."""
    db.execute("DELETE FROM redrag.suite_ci WHERE project_id=%s AND device_id=%s AND name=%s", (*ref, name))
    db.execute(
        """
        UPDATE redrag.suite_runs SET status='cancelled',finished_at=clock_timestamp()
        WHERE project_id=%s AND device_id=%s AND name=%s AND status='queued' AND trigger='ci'
        """,
        (*ref, name),
    )


def issue_ci(db, ref, case, *, queue=False):
    require(case["plan"], "case_changed")
    revoke_ci(db, ref, case["name"])
    secret = secrets.token_hex(32)
    db.execute(
        """
        INSERT INTO redrag.suite_ci(project_id,device_id,name,token_hash,approval,can_queue)
        VALUES(%s,%s,%s,%s,%s,%s)
    """,
        (*ref, case["name"], _token_hash(secret), digest(case["plan"]), queue),
    )
    return secret
