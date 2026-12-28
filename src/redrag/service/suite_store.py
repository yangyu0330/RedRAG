"""Durable queue, explicit approvals and scoped recovery for application-owned checks."""

from __future__ import annotations

from psycopg.types.json import Jsonb

from redrag.core.provenance import digest
from redrag.sdk.ledger import LocalError, identifier
from redrag.sdk.suite_contract import (
    documents,
    plan_id,
    proposal,
    restored,
    validate_observations,
    validate_rules,
    validate_state,
)
from redrag.sdk.suite_inventory import fields, hex_id, require
from redrag.service import suite_team as team
from redrag.service.admission import require_admission
from redrag.service.store import StoreError, _new_id
from redrag.service.suite_inventory import inventory, lookup, sync, unlocked
from redrag.service.suite_judge import assess, comparison, signed
from redrag.service.suite_permissions import editing


def current_case(db, ref, name):
    row = db.execute(
        """
        SELECT * FROM redrag.suite_cases WHERE project_id=%s AND device_id=%s AND name=%s
    """,
        (*ref, identifier(name)),
    ).fetchone()
    if not row:
        raise StoreError("not_found")
    return row


def get_run(db, project, run_id):
    row = db.execute(
        """
        SELECT * FROM redrag.suite_runs WHERE project_id=%s AND run_id=%s
          AND (created_at>clock_timestamp()-interval '30 days' OR status IN ('blocked','running'))
    """,
        (project, run_id),
    ).fetchone()
    if not row:
        raise StoreError("not_found")
    return row


def _publish(db, ref, value):
    fields(value, "project offer")
    require(value["project"] == ref[0])
    offer = proposal(value["offer"])
    return {"changed": bool(_write_offers(db, ref, [offer], offer["revision"]))}


def _publish_batch(db, ref, value):
    """Commit the staged inventory and all checked proposals in the device transaction."""
    fields(value, "project base revision offers")
    require(value["project"] == ref[0])
    base = value["base"]
    if base is not None:
        hex_id(base)
    revision = hex_id(value["revision"])
    items = value["offers"]
    require(type(items) is list and 1 <= len(items) <= 64, "suite_limit")
    offers = [proposal(item) for item in items]
    require(len({o["name"] for o in offers}) == len(offers), "duplicate_case")
    require(all(o["revision"] == revision for o in offers), "inventory_changed")
    if base != revision:
        sync(db, ref, "inventory-commit", {"base": base, "revision": revision})
    changed = _write_offers(db, ref, offers, revision)
    return {"revision": revision, "receipt": digest(value), "changed": changed}


def _write_offers(db, ref, offers, revision):
    unlocked(db, ref[0])
    head = inventory(db, ref)
    require(head and head["revision"] == revision, "inventory_changed")
    keys = set().union(*(documents(offer) for offer in offers))
    require(set(lookup(db, ref, keys)) == keys, "inventory_changed")
    known = db.execute(
        """
        SELECT name,proposal FROM redrag.suite_cases WHERE project_id=%s AND device_id=%s
    """,
        ref,
    ).fetchall()
    previous = {r["name"]: r["proposal"] for r in known}
    changed = {o["name"]: o for o in offers if previous.get(o["name"]) != o}
    if not changed:
        return 0
    require(len(previous.keys() | changed.keys()) <= 64, "suite_limit")
    names = list(changed)
    db.execute(
        "DELETE FROM redrag.suite_ci WHERE project_id=%s AND device_id=%s AND name=ANY(%s)", (*ref, names)
    )
    db.execute(
        """
        UPDATE redrag.suite_runs SET status='cancelled',finished_at=clock_timestamp()
        WHERE project_id=%s AND device_id=%s AND name=ANY(%s) AND status='queued'
    """,
        (*ref, names),
    )
    db.execute(
        """
        INSERT INTO redrag.suite_cases(project_id,device_id,name,proposal)
        SELECT %s,%s,item->>'name',item FROM jsonb_array_elements(%s::jsonb) AS item
        ON CONFLICT(project_id,device_id,name) DO UPDATE SET proposal=excluded.proposal, plan=NULL,
            next_due=NULL,schedule_minutes=NULL,updated_at=clock_timestamp()
    """,
        (*ref, Jsonb(list(changed.values()))),
    )
    return len(changed)


def retire(db, ref, name, expected):
    """Withdraw one device-local case without deleting completed reports or another project's cases."""
    unlocked(db, ref[0])
    case = current_case(db, ref, name)
    require(editing(case) == expected, "case_changed")
    team.revoke_ci(db, ref, name)
    db.execute(
        """
        UPDATE redrag.suite_runs SET status='cancelled',finished_at=clock_timestamp()
        WHERE project_id=%s AND device_id=%s AND name=%s AND status='queued'
        """,
        (*ref, name),
    )
    db.execute(
        "DELETE FROM redrag.suite_cases WHERE project_id=%s AND device_id=%s AND name=%s", (*ref, name)
    )


def approve(db, ref, name, expected, permissions):
    unlocked(db, ref[0])
    require_admission(db)
    case = current_case(db, ref, name)
    offer = case["proposal"]
    head = inventory(db, ref)
    require(editing(case) == expected and head["revision"] == offer["revision"], "case_changed")
    validate_rules(offer, head["summary"]["groups"], lookup(db, ref, documents(offer)), permissions)
    plan = {"offer": offer, "rules": permissions, "signature": plan_id(offer, permissions)}
    if case["plan"] != plan:
        db.execute(
            "DELETE FROM redrag.suite_ci WHERE project_id=%s AND device_id=%s AND name=%s", (*ref, name)
        )
        db.execute(
            """
            UPDATE redrag.suite_runs SET status='cancelled',finished_at=clock_timestamp()
            WHERE project_id=%s AND device_id=%s AND name=%s AND status='queued'
        """,
            (*ref, name),
        )
        db.execute(
            """
            UPDATE redrag.suite_cases SET plan=%s,next_due=NULL,schedule_minutes=NULL,updated_at=clock_timestamp()
            WHERE project_id=%s AND device_id=%s AND name=%s
        """,
            (Jsonb(plan), *ref, name),
        )
    return plan


def enqueue(db, ref, name, expected, *, prior_id=None, trigger="manual"):
    require_admission(db)
    case = current_case(db, ref, name)
    plan = case["plan"]
    require(plan and digest(plan) == expected, "case_changed")
    if prior_id:
        before = get_run(db, ref[0], prior_id)
        require(
            before["device_id"] == ref[1] and before["name"] == name and before["status"] == "done",
            "case_changed",
        )
    existing = db.execute(
        """
        SELECT 1 FROM redrag.suite_runs WHERE project_id=%s
          AND (status='blocked' OR (name=%s AND status IN ('queued','running')))
    """,
        (ref[0], name),
    ).fetchone()
    require(not existing, "suite_locked")
    run_id = _new_id()
    db.execute(
        """
        INSERT INTO redrag.suite_runs(project_id,device_id,run_id,name,plan,prior_id,trigger,status)
        VALUES (%s,%s,%s,%s,%s,%s,%s,'queued')
    """,
        (*ref, run_id, name, Jsonb(plan), prior_id, trigger),
    )
    return run_id


def _peek(db, ref, value):
    fields(value, "name proposal project")
    require(ref[0] == value["project"])
    case = current_case(db, ref, value["name"])
    require(digest(case["proposal"]) == value["proposal"], "case_changed")
    unlocked(db, ref[0])
    row = db.execute(
        """
        SELECT run_id,plan FROM redrag.suite_runs WHERE project_id=%s AND device_id=%s AND name=%s
           AND status='queued' AND created_at>clock_timestamp()-interval '1 day'
    """,
        (*ref, value["name"]),
    ).fetchone()
    if not row:
        return {"scope": None}
    require(row["plan"] == case["plan"], "case_changed")
    scope = {
        "project": ref[0],
        "name": value["name"],
        "device": ref[1],
        "run": row["run_id"],
        "proposal": value["proposal"],
        "operation": _new_id(),
        "plan": digest(row["plan"]),
    }
    return {"scope": scope}


def _target(db, ref, scope):
    fields(scope, "project name device run proposal operation plan")
    hex_id(scope["operation"], 32)
    require((scope["project"], scope["device"]) == ref, "invalid_assertion")
    row = get_run(db, ref[0], hex_id(scope["run"], 32))
    require(
        row["name"] == scope["name"]
        and row["device_id"] == ref[1]
        and digest(row["plan"]) == scope["plan"]
        and digest(row["plan"]["offer"]) == scope["proposal"],
        "case_changed",
    )
    return row


def _claim(db, ref, scope):
    row = _target(db, ref, scope)
    require(row["status"] == "queued", "suite_locked")
    expected = _peek(db, ref, {k: scope[k] for k in ("project", "name", "proposal")})["scope"]
    require(expected and scope == dict(expected, operation=scope["operation"]), "case_changed")
    team.reserve(db, ref[0], row["run_id"], row["plan"]["offer"])
    db.execute(
        """
        UPDATE redrag.suite_runs SET status='running',scope=%s,started_at=clock_timestamp()
        WHERE project_id=%s AND run_id=%s
    """,
        (Jsonb(scope), ref[0], scope["run"]),
    )
    return {"scope": scope}


def _abandon(db, ref, scope):
    """The authenticated runner did not start. Never dispatch again on an ambiguous lease."""
    row = _target(db, ref, scope)
    require(not row["scope"] or scope == row["scope"], "invalid_assertion")
    require(row["status"] in ("queued", "running", "cancelled"), "suite_locked")
    db.execute(
        """
        UPDATE redrag.suite_runs SET status='cancelled',finished_at=clock_timestamp()
        WHERE project_id=%s AND run_id=%s AND status IN ('queued','running')
    """,
        (ref[0], scope["run"]),
    )
    return {
        "run": scope["run"],
        "locked": False,
        "complete": False,
        "verdict": "INCONCLUSIVE",
        "gaps": ["claim_interrupted"],
        "exit_code": 2,
    }


def _finish(db, ref, action, body, packet, *, replaced=False):
    scope = body["scope"]
    run = get_run(db, ref[0], hex_id(scope["run"], 32))
    require(
        run["device_id"] == ref[1] and run["scope"] and digest(scope) == digest(run["scope"]),
        "invalid_assertion",
    )
    plan = run["plan"]
    # A retransmission of the same signed result may only read the existing verdict.
    if action == "suite-finish" and run["packet"]:
        require(packet == run["packet"], "invalid_assertion")
        return run["result"]
    if action == "suite-recover":
        fields(body, "scope state")
        validate_state(body["state"], scope)
        if run["recovery"] == packet:
            return run["result"]
        require(run["status"] == "blocked" and restored(body["state"]), "restore_required")
        before = run["packet"]["body"]["state"] if run["packet"] else None
        require(
            before and all(before[k] == body["state"][k] for k in before if k != "restored"),
            "restore_required",
        )
        # Recovery unblocks new work. It cannot turn a partial execution into a success.
        result = dict(run["result"], locked=False, recovered=True)
        team.alert(db, ref[0], "recovered", scope["run"])
        db.execute(
            """
            UPDATE redrag.suite_runs SET status='done',recovery=%s,result=%s,finished_at=clock_timestamp()
            WHERE project_id=%s AND run_id=%s
        """,
            (Jsonb(packet), Jsonb(result), ref[0], scope["run"]),
        )
        return result

    require(run["status"] == "running", "suite_expired")
    used = validate_observations(body, plan["offer"], scope)
    head = inventory(db, ref)
    require(head["revision"] == plan["offer"]["revision"], "inventory_changed")
    result = assess(plan, body, lookup(db, ref, used))
    if replaced:
        result["gaps"] = sorted(set(result["gaps"]) | {"device_revoked"})
        result["complete"] = False
        if not result["findings"]:
            result["verdict"] = "INCONCLUSIVE"
    previous = None
    if run["prior_id"]:
        previous = db.execute(
            """
            SELECT plan,result FROM redrag.suite_runs WHERE project_id=%s AND device_id=%s AND run_id=%s
              AND status='done' AND created_at>clock_timestamp()-interval '30 days'
        """,
            (*ref, run["prior_id"]),
        ).fetchone()
    result["comparison"] = "held" if run["prior_id"] and not previous else comparison(previous, plan, result)
    result["run"] = scope["run"]
    result["exit_code"] = (
        1
        if result["findings"]
        else (2 if not result["complete"] or result["comparison"] in ("held", "repeat") else 0)
    )
    team.settle(db, ref[0], scope["run"], result)
    db.execute(
        """
        UPDATE redrag.suite_runs SET status=%s,result=%s,packet=%s,finished_at=clock_timestamp()
        WHERE project_id=%s AND run_id=%s
    """,
        ("blocked" if result["locked"] else "done", Jsonb(result), Jsonb(packet), ref[0], scope["run"]),
    )
    return result


def _resolve(db, ref, value):
    """A newly approved device can deliver only an old device's sealed recovery."""
    fields(value, "original packet recovery abandon")
    old = ref[0], hex_id(value["original"], 32)
    row = db.execute(
        """
        SELECT public_key FROM redrag.guided_devices
        WHERE project_id=%s AND device_id=%s AND state='revoked'
    """,
        old,
    ).fetchone()
    require(row, "invalid_assertion")
    key = row["public_key"]
    if value["abandon"]:
        require(value["packet"] is None and value["recovery"] is None)
        return _abandon(db, old, signed(key, "abandon", value["abandon"]))
    body = signed(key, "result", value["packet"])
    result = _finish(db, old, "suite-finish", body, value["packet"], replaced=True)
    if result["locked"]:
        recovery = signed(key, "recovery", value["recovery"])
        require(recovery["scope"] == body["scope"])
        result = _finish(db, old, "suite-recover", recovery, value["recovery"], replaced=True)
    require(not result["locked"], "restore_required")
    return result


def from_device(guided, project, token, action, payload):
    try:
        with guided._device(project, token) as (db, device):
            ref = project, device["device_id"]
            if action not in {"suite-finish", "suite-recover", "suite-abandon", "suite-resolve"}:
                require_admission(db)
            if action.startswith("inventory-"):
                return sync(db, ref, action, payload)
            purpose = {
                "suite-offer": "offer",
                "suite-publish": "publish",
                "suite-claim": "claim",
                "suite-peek": "peek",
                "suite-abandon": "abandon",
                "suite-resolve": "resolve",
                "suite-finish": "result",
                "suite-recover": "recovery",
            }.get(action)
            require(purpose)
            fields(payload, "packet")
            body = signed(device["public_key"], purpose, payload["packet"])
            if action == "suite-offer":
                return _publish(db, ref, body)
            if action == "suite-publish":
                return _publish_batch(db, ref, body)
            if action == "suite-peek":
                return _peek(db, ref, body)
            if action == "suite-abandon":
                return _abandon(db, ref, body)
            if action == "suite-resolve":
                return _resolve(db, ref, body)
            if action == "suite-claim":
                return _claim(db, ref, body)
            return _finish(db, ref, action, body, payload["packet"])
    except LocalError as exc:
        raise StoreError(str(exc)) from None


def revoke(db, project, device):
    ref = project, device
    db.execute("DELETE FROM redrag.suite_ci WHERE project_id=%s AND device_id=%s", ref)
    db.execute(
        """
        UPDATE redrag.suite_runs SET status='cancelled',finished_at=clock_timestamp()
        WHERE project_id=%s AND device_id=%s AND status='queued'
    """,
        ref,
    )
    db.execute(
        """
        UPDATE redrag.suite_cases SET next_due=NULL,schedule_minutes=NULL WHERE project_id=%s AND device_id=%s
    """,
        ref,
    )


def purge(db):
    db.execute(
        "DELETE FROM redrag.suite_orders WHERE mode='sandbox' AND created_at<=clock_timestamp()-interval '90 days'"
    )
    for name in ("suite_invites", "suite_shares", "suite_ci"):
        db.execute(f"DELETE FROM redrag.{name} WHERE expires<=clock_timestamp()")
    db.execute("DELETE FROM redrag.suite_alerts WHERE created_at<=clock_timestamp()-interval '30 days'")
    db.execute("DELETE FROM redrag.suite_usage WHERE created_at<=clock_timestamp()-interval '90 days'")
    db.execute(
        "DELETE FROM redrag.suite_tickets WHERE updated_at<=clock_timestamp()-interval '90 days' AND status='closed'"
    )
    db.execute("""
        INSERT INTO redrag.suite_alerts(project_id,run_id,kind)
        SELECT project_id,run_id,'expired' FROM redrag.suite_runs
        WHERE status='queued' AND created_at<=clock_timestamp()-interval '1 day' FOR UPDATE
    """)
    db.execute("""
        UPDATE redrag.suite_runs SET status='cancelled',finished_at=clock_timestamp()
        WHERE status='queued' AND created_at<=clock_timestamp()-interval '1 day'
    """)
    db.execute("""
        DELETE FROM redrag.suite_runs WHERE status IN ('done','cancelled')
          AND created_at<=clock_timestamp()-interval '30 days'
    """)
    db.execute("""
        DELETE FROM redrag.suite_inventory i WHERE touched<=clock_timestamp()-interval '30 days'
        AND NOT EXISTS (SELECT 1 FROM redrag.suite_runs r
                        WHERE (i.project_id,i.device_id)=(r.project_id,r.device_id))
    """)
