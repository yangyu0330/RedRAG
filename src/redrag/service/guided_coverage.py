"""SDK scope and prior report summaries. No history is used for live decisions."""

from __future__ import annotations

from psycopg.types.json import Jsonb

from redrag.core.provenance import digest
from redrag.sdk import coverage
from redrag.service.store import StoreError


def declare(db, project, device, data):
    try:
        value = coverage.features(data)
    except ValueError:
        raise StoreError("invalid_app_features") from None
    db.execute("""
        INSERT INTO redrag.guided_features(project_id,device_id,declaration) VALUES (%s,%s,%s)
        ON CONFLICT (project_id,device_id) DO UPDATE SET declaration=EXCLUDED.declaration,updated_at=clock_timestamp()
    """, (project, device, Jsonb(value)))
    return {"saved": True}


def add_prior(db, project, device, data):
    try:
        value = coverage.summary(data)
    except ValueError:
        raise StoreError("invalid_prior_summary") from None
    ref = (project, device)
    db.execute("""
        DELETE FROM redrag.guided_prior_reports WHERE project_id=%s AND device_id=%s
        AND imported_at<=clock_timestamp()-interval '30 days'
    """, ref)
    existing = db.execute("""
        SELECT summary FROM redrag.guided_prior_reports WHERE project_id=%s AND device_id=%s AND record=%s
    """, (*ref, value["record"])).fetchone()
    if existing:
        if existing["summary"] != value:
            raise StoreError("prior_report_conflict")
        return {"added": False}
    count = db.execute("""
        SELECT count(*) AS total FROM redrag.guided_prior_reports WHERE project_id=%s AND device_id=%s
    """, ref).fetchone()["total"]
    if count >= 64:
        raise StoreError("prior_report_limit")
    db.execute("""
        INSERT INTO redrag.guided_prior_reports(project_id,device_id,record,summary) VALUES (%s,%s,%s,%s)
    """, (*ref, value["record"], Jsonb(value)))
    return {"added": True}


def snapshot(db, project, device, latest, catalog):
    if not device:
        return {"features": None, "stale": False, "recent": {}, "prior": [], "waiting": set()}
    ref = project, device
    waiting = {row["test_name"] for row in db.execute("""
        SELECT test_name FROM redrag.guided_runs WHERE project_id=%s AND device_id=%s AND status='waiting'
        AND created_at>clock_timestamp()-interval '30 days'
    """, ref).fetchall()}
    existing = db.execute("""
        SELECT declaration FROM redrag.guided_features WHERE project_id=%s AND device_id=%s
        AND updated_at>clock_timestamp()-interval '30 days'
    """, ref).fetchone()
    flags = existing["declaration"] if existing else None
    recent = db.execute("""
        SELECT DISTINCT ON (frozen->>'family') frozen->>'family' AS family,run_id,status,created_at,
               frozen->>'app' AS app, frozen->'profile' AS profile FROM redrag.guided_runs
        WHERE project_id=%s AND device_id=%s AND created_at>clock_timestamp()-interval '30 days'
        ORDER BY frozen->>'family',created_at DESC,run_id DESC
    """, ref).fetchall()
    newest = max(recent, key=lambda r: r["created_at"], default=None)
    reference = latest["sample"] if latest else None
    if newest and (not latest or newest["created_at"].timestamp() >= latest["started"]):
        reference = newest
    stale = bool(flags and (
        (reference and (flags["profile"] != digest(reference["profile"]) or flags["app"] != reference["app"]))
        or (catalog and flags["profile"] != catalog["display"]["profile"])))
    prior = db.execute("""
        SELECT summary,imported_at FROM redrag.guided_prior_reports WHERE project_id=%s AND device_id=%s
        AND imported_at>clock_timestamp()-interval '30 days' ORDER BY imported_at DESC,record LIMIT 64
    """, ref).fetchall()
    return {"features": flags, "stale": stale, "recent": {row["family"]: row for row in recent},
            "prior": prior, "waiting": waiting}
