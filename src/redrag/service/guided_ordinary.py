"""One local positive functional test per explicit owner action.

All writes occur with the project row locked. No job is assigned twice. An
interruption needs a fresh decision in the browser, never an automatic retry.
"""

from __future__ import annotations

import re

from psycopg.types.json import Jsonb

from redrag.core.provenance import digest
from redrag.sdk.ledger import identifier
from redrag.sdk.ordinary import offer
from redrag.service.guided_plan import expired
from redrag.service.store import StoreError, _new_id


PENDING = {"queued", "offered"}
BUSY = PENDING | {"started"}


def _hex(value, size=32):
    return type(value) is str and len(value) == size and re.fullmatch("[0-9a-f]+", value)


def _check(instance, offers, remaining):
    invalid = StoreError("invalid_ordinary_tests")
    if (not _hex(instance) or type(offers) is not list or not 1 <= len(offers) <= 12
            or type(remaining) is not int or not 1 <= remaining <= 12):
        raise invalid
    names, refs = set(), set()
    for item in offers:
        if (type(item) is not dict or set(item) != {"ref", "case", "account", "app", "resource"}
                or not _hex(item["ref"], 64) or type(item["resource"]) is not list or len(item["resource"]) != 2):
            raise invalid
        for value in (item["case"], item["account"], item["app"], *item["resource"]):
            identifier(value)
        names.add(item["case"])
        refs.add(item["ref"])
    if len(names) != len(offers) or len(refs) != len(offers):
        raise invalid


def _row(db, project, device):
    row = db.execute("""
        SELECT *, last_poll > clock_timestamp()-interval '30 seconds' AND remaining>0 AS online,
               changed_at <= clock_timestamp()-interval '30 seconds' AS stale,
               changed_at <= clock_timestamp()-interval '15 minutes' AS expired
        FROM redrag.guided_ordinary WHERE project_id=%s AND device_id=%s
    """, (project, device)).fetchone()
    if row and ((row["phase"] in PENDING and row["stale"]) or (row["phase"] == "started" and row["expired"])
                or (row["phase"] == "queued" and not row["online"])):
        row["phase"] = "expired"
    return row


def stamp(db, project):
    device = db.execute("""
        SELECT device_id FROM redrag.guided_devices WHERE project_id=%s AND state='active'
    """, (project,)).fetchone()
    row = _row(db, project, device["device_id"]) if device else None
    if row:
        return (row["changed_at"].isoformat(), row["phase"], row["online"])


def _update(db, row, phase, **values):
    # Only these fixed fields are persisted. No request body becomes a command.
    row.update(values)
    db.execute("""
        UPDATE redrag.guided_ordinary SET phase=%s, changed_at=clock_timestamp(),
            remaining=%s, job=%s, chosen=%s, scope_key=%s, run_id=%s, request_id=%s
        WHERE project_id=%s AND device_id=%s AND instance=%s
    """, (phase, row["remaining"], row["job"], row["chosen"], row["scope_key"], row["run_id"],
          row["request_id"], row["project_id"], row["device_id"], row["instance"]))


def poll(db, project, device, instance, offers, remaining):
    _check(instance, offers, remaining)
    row = _row(db, project, device)
    if not row or row["instance"] != instance:
        if row and (row["online"] or row["phase"] in BUSY):
            raise StoreError("ordinary_busy")
        db.execute("DELETE FROM redrag.guided_ordinary WHERE project_id=%s AND device_id=%s", (project, device))
        db.execute("""
            INSERT INTO redrag.guided_ordinary(project_id,device_id,instance,offers,remaining)
            VALUES (%s,%s,%s,%s,%s)
        """, (project, device, instance, Jsonb(offers), remaining))
        return {"ticket": None}
    if row["offers"] != offers or row["remaining"] != remaining:
        raise StoreError("ordinary_registration_changed")
    db.execute("""
        UPDATE redrag.guided_ordinary SET last_poll=clock_timestamp(),
               changed_at=CASE WHEN %s THEN changed_at ELSE clock_timestamp() END
        WHERE project_id=%s AND device_id=%s
    """, (row["online"], project, device))
    if row["phase"] == "queued":
        _update(db, row, "offered", remaining=remaining - 1)
        return {"ticket": {"instance": instance, "job": row["job"], "ref": row["chosen"]}}
    if row["phase"] == "expired":
        # Preserve expiry, so a new heartbeat cannot revive a stale request.
        db.execute("""
            UPDATE redrag.guided_ordinary SET phase='expired' WHERE project_id=%s AND device_id=%s
        """, (project, device))
    return {"ticket": None}


def offline(db, project, device, instance):
    row = _row(db, project, device)
    if not row or row["instance"] != instance:
        raise StoreError("ordinary_registration_changed")
    phase = "cancelled" if row["phase"] in PENDING else row["phase"]
    if phase == "started":
        phase = "interrupted"
    _update(db, row, phase, remaining=0)
    return {"closed": True}


def _expected(frozen):
    # Only the normal account, with an expected answer in one known version.
    account = frozen["accounts"][0]
    actor = next(a for a in frozen["policy"]["identities"] if a["identity_id"] == account)
    plan = frozen["plans"][account]
    privacy = frozen.get("privacy", {}).get(account)
    review = frozen.get("review", {}).get(account)
    return dict(case=frozen["case"], account=account, app=frozen["app"], profile=frozen["profile"],
                identity={k: actor[k] for k in ("subject_id", "tenant_id")}, control=frozen["controls"][account],
                question=plan["question_fingerprint"], conditions=plan["conditions_fingerprint"],
                settings=frozen["settings"], **({"privacy": privacy} if privacy else {}),
                **({"review": review} if review else {}))


def _target(item, test, run):
    if run:
        normal = _expected(run["frozen"])
        attempt = run["attempts"][normal["account"]]
        if attempt["started"] or attempt["result"] or item != offer(normal):
            return None
        return digest(["run", run["run_id"], attempt["request"]["scope"]["request_id"]])
    samples = test["samples"] if test else {}
    record = samples.get(item["account"])
    if record and not record["result"] and not expired(record["started"]):
        return None
    if not record and len(samples) >= 8:
        return None
    # The first begin creates the test row with version 1 in the same transaction.
    return digest(["preview", test["version"] if test else 1])


def _revision(row):
    return digest([row["instance"], row["phase"], row["job"], row["changed_at"].isoformat()])


def snapshot(db, project, device):
    if not device or not (row := _row(db, project, device)):
        return None
    names = [item["case"] for item in row["offers"]]
    tests = {t["test_name"]: t for t in db.execute("""
        SELECT test_name,version,samples FROM redrag.guided_tests
        WHERE project_id=%s AND device_id=%s AND test_name=ANY(%s)
    """, (project, device, names)).fetchall()}
    runs = {r["test_name"]: r for r in db.execute("""
        SELECT test_name,run_id,frozen,attempts FROM redrag.guided_runs WHERE project_id=%s AND device_id=%s
        AND test_name=ANY(%s) AND status='waiting' AND created_at>clock_timestamp()-interval '30 days'
    """, (project, device, names)).fetchall()}
    revision = _revision(row)
    actions = []
    for item in row["offers"]:
        name = item["case"]
        run = runs.get(name)
        scope = _target(item, tests.get(name), run)
        key = digest([revision, item["ref"], scope]) if scope and row["online"] and row["phase"] not in BUSY else None
        actions.append(dict(item=item, key=key, scope=scope, run=run["run_id"] if run else None))
    return dict(actions=actions, revision=revision, phase=row["phase"], online=row["online"],
                remaining=row["remaining"], chosen=row["chosen"], run=row["run_id"])


def enqueue(db, project, device, key):
    data = snapshot(db, project, device)
    if data and key:
        for action in data["actions"]:
            if key == action["key"]:
                row = _row(db, project, device)
                if not row["online"]:
                    break
                _update(db, row, "queued", job=_new_id(), chosen=action["item"]["ref"],
                        scope_key=action["scope"], run_id=action["run"], request_id=None)
                return action["run"]
    raise StoreError("ordinary_registration_changed")


def cancel(db, project, device, revision):
    row = _row(db, project, device)
    if not row or revision != _revision(row) or row["phase"] not in PENDING:
        raise StoreError("ordinary_registration_changed")
    _update(db, row, "cancelled")
    return row["run_id"]


def _matches(row, ticket):
    return row and ticket == {"instance": row["instance"], "job": row["job"], "ref": row["chosen"]}


def validate_start(db, project, device, ticket, sample, test, run):
    row = _row(db, project, device)
    item = offer(sample)
    if (not _matches(row, ticket) or row["phase"] != "offered" or row["chosen"] != item["ref"]
            or item not in row["offers"] or row["scope_key"] != _target(item, test, run)):
        raise StoreError("ordinary_registration_changed")
    return row


def started(db, row, request):
    if row:
        _update(db, row, "started", request_id=request["scope"]["request_id"])


def completed(db, project, device, request_id):
    db.execute("""
        UPDATE redrag.guided_ordinary SET phase='finished',changed_at=clock_timestamp(),last_poll=clock_timestamp()
        WHERE project_id=%s AND device_id=%s AND request_id=%s AND phase='started'
    """, (project, device, request_id))


def interrupted(db, project, device, ticket):
    row = _row(db, project, device)
    if not _matches(row, ticket):
        raise StoreError("ordinary_registration_changed")
    if row["phase"] in ("offered", "started"):
        _update(db, row, "interrupted")
    return {"acknowledged": True}


def stop_pending(db, run):
    row = _row(db, run["project_id"], run["device_id"])
    if row and row["run_id"] == run["run_id"] and row["phase"] in BUSY:
        _update(db, row, "interrupted" if row["phase"] == "started" else "cancelled")
