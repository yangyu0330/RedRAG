"""Commit an inventory by content address. No active pages are modified in place."""

from collections import Counter

from psycopg.types.json import Jsonb

from redrag.core.provenance import digest
from redrag.sdk.suite_inventory import (
    MAX_DOCUMENTS,
    MAX_FRAGMENTS,
    MAX_GROUPS,
    bucket,
    check_manifest,
    check_page,
    fields,
    require,
)


def inventory(db, ref):
    return db.execute(
        """
        SELECT * FROM redrag.suite_inventory WHERE project_id=%s AND device_id=%s
    """,
        ref,
    ).fetchone()


def _prune(db, ref):
    # Bound storage even if a series of staging uploads is interrupted.
    db.execute(
        """
        DELETE FROM redrag.suite_pages p USING redrag.suite_inventory h
        WHERE (p.project_id,p.device_id)=(%s,%s) AND (h.project_id,h.device_id)=(p.project_id,p.device_id)
        AND p.checksum IS DISTINCT FROM h.manifest->>p.bucket::text
        AND p.checksum IS DISTINCT FROM h.pending->>p.bucket::text
    """,
        ref,
    )


def _parts(db, ref, manifest):
    stored = db.execute(
        """
        SELECT bucket,checksum,groups,fragments FROM redrag.suite_pages
        WHERE project_id=%s AND device_id=%s
    """,
        ref,
    ).fetchall()
    groups = Counter()
    fragments = 0
    missing = set(manifest)
    for row in stored:
        number = str(row["bucket"])
        if manifest.get(number) == row["checksum"]:
            groups.update(row["groups"])
            fragments += row["fragments"]
            missing.remove(number)
    require(
        len(groups) <= MAX_GROUPS and sum(groups.values()) <= MAX_DOCUMENTS and fragments <= MAX_FRAGMENTS,
        "inventory_limit",
    )
    return sorted(missing), {
        "groups": dict(groups),
        "documents": sum(groups.values()),
        "fragments": fragments,
    }


def unlocked(db, project):
    require(
        not db.execute(
            """
        SELECT 1 FROM redrag.suite_runs WHERE project_id=%s AND status IN ('running','blocked')
    """,
            (project,),
        ).fetchone(),
        "suite_locked",
    )


def sync(db, ref, action, data):
    current = inventory(db, ref)
    revision = current["revision"] if current else None
    if action == "inventory-status":
        fields(data, "")
        return {"revision": revision}
    unlocked(db, ref[0])
    if action == "inventory-stage":
        fields(data, "base manifest")
        manifest = data["manifest"]
        new = check_manifest(manifest)
        require(revision == data["base"] and revision != new, "inventory_changed")
        db.execute(
            """
            INSERT INTO redrag.suite_inventory(project_id,device_id,staging,pending) VALUES (%s,%s,%s,%s)
            ON CONFLICT (project_id,device_id) DO UPDATE SET staging=excluded.staging,
                pending=excluded.pending,touched=clock_timestamp()
        """,
            (*ref, new, Jsonb(manifest)),
        )
        _prune(db, ref)
        missing, _ = _parts(db, ref, manifest)
        return {"missing": missing}
    require(
        current and current["staging"] and current["staging"] == data.get("revision"), "inventory_changed"
    )
    manifest = current["pending"]
    if action == "inventory-page":
        fields(data, "revision number rows")
        number, rows = data["number"], data["rows"]
        groups, fragments = check_page(number, rows)
        checksum = digest(rows)
        require(manifest.get(str(number)) == checksum, "invalid_page")
        db.execute(
            """
            INSERT INTO redrag.suite_pages(project_id,device_id,bucket,checksum,items,groups,fragments)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
        """,
            (*ref, number, checksum, Jsonb(rows), Jsonb(groups), fragments),
        )
        return {"number": number}
    fields(data, "revision base")
    require(action == "inventory-commit" and data["base"] == revision, "inventory_changed")
    missing, summary = _parts(db, ref, manifest)
    require(not missing, "missing_page")
    db.execute(
        """
        UPDATE redrag.suite_inventory SET manifest=pending, revision=staging, summary=%s, staging=NULL,
            pending=NULL,touched=clock_timestamp() WHERE project_id=%s AND device_id=%s
    """,
        (Jsonb(summary), *ref),
    )
    db.execute(
        """
        UPDATE redrag.suite_runs SET status='cancelled',finished_at=clock_timestamp()
        WHERE project_id=%s AND device_id=%s AND status='queued'
    """,
        ref,
    )
    db.execute("DELETE FROM redrag.suite_cases WHERE project_id=%s AND device_id=%s", ref)
    _prune(db, ref)
    return dict(revision=data["revision"], **summary)


def lookup(db, ref, pairs):
    """Read only the referenced partitions, including their version-specific group assignments."""
    numbers = sorted({bucket(key) for key in pairs})
    pages = db.execute(
        """
        SELECT items FROM redrag.suite_pages p JOIN redrag.suite_inventory h USING(project_id,device_id)
        WHERE project_id=%s AND device_id=%s AND bucket=ANY(%s) AND checksum=h.manifest->>bucket::text
    """,
        (*ref, numbers),
    ).fetchall()
    return {
        tuple(row[:2]): (row[2], row[3]) for page in pages for row in page["items"] if tuple(row[:2]) in pairs
    }


def browse(db, ref, *, offset=0, doc=""):
    return db.execute(
        """
        SELECT item->>0 AS doc,item->>1 AS version,item->>2 AS category,
               (SELECT count(*) FROM jsonb_object_keys(item->3)) AS fragments
        FROM redrag.suite_pages p JOIN redrag.suite_inventory h USING(project_id,device_id)
        CROSS JOIN LATERAL jsonb_array_elements(p.items) AS item
        WHERE project_id=%s AND device_id=%s AND checksum=h.manifest->>bucket::text
          AND (%s='' OR item->>0=%s)
        ORDER BY item->>0,item->>1 LIMIT 51 OFFSET %s
    """,
        (*ref, doc, doc, offset),
    ).fetchall()
