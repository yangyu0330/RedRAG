"""Commit an inventory by content address. No active pages are modified in place."""

from collections import Counter

from psycopg.types.json import Jsonb

from redrag.core.provenance import canonical
from redrag.sdk.suite_inventory import (
    MAX_BATCH_BYTES,
    MAX_BATCH_PAGES,
    MAX_DOCUMENTS,
    MAX_FRAGMENTS,
    MAX_GROUPS,
    bucket,
    check_manifest,
    fields,
    inspect_page,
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


def _accept_pages(db, ref, manifest, pages):
    """Check the entire batch before writing. Every row remains staged until commit."""
    require(type(pages) is list and 1 <= len(pages) <= MAX_BATCH_PAGES)
    prepared, numbers = [], []
    for page in pages:
        fields(page, "number rows")
        number, rows = page["number"], page["rows"]
        require(type(number) is int and number not in numbers, "invalid_page")
        groups, fragments, checksum = inspect_page(number, rows)
        require(manifest.get(str(number)) == checksum, "invalid_page")
        prepared.append((*ref, number, checksum, Jsonb(rows), Jsonb(groups), fragments))
        numbers.append(number)
    with db.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO redrag.suite_pages(project_id,device_id,bucket,checksum,items,groups,fragments)
            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
            """,
            prepared,
        )
    return numbers


def _refresh_directory(db, ref, current, summary):
    """Publish the searchable metadata in the same transaction as the manifest.

    The bucket function depends only on doc and version, so an unchanged
    partition cannot contribute to additions, removals or any other change.
    """
    before, after = current["manifest"], current["pending"]
    changed = sorted(int(k) for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    previous = current["summary"]
    generation = previous.get("directory_generation", 0) + 1
    baseline = current["revision"] is None
    db.execute(
        """DELETE FROM redrag.suite_directory
            WHERE project_id=%s AND device_id=%s AND bucket=ANY(%s)""",
        (*ref, changed),
    )
    counts = db.execute(
        """
        WITH old AS MATERIALIZED (
            SELECT item->>0 AS doc,item->>1 AS version,item->>2 AS category,item->3 AS parts
            FROM redrag.suite_pages p
            CROSS JOIN LATERAL jsonb_array_elements(p.items) item
            WHERE p.project_id=%s AND p.device_id=%s AND p.bucket=ANY(%s)
              AND p.checksum=(%s::jsonb)->>p.bucket::text
        ), inserted AS (
            INSERT INTO redrag.suite_directory
                (project_id,device_id,doc,version,category,fragments,bucket,generation,change_kind)
            SELECT p.project_id,p.device_id,item->>0,item->>1,item->>2,
                   (SELECT count(*) FROM jsonb_object_keys(item->3)),p.bucket,%s,
                   CASE WHEN %s THEN 'same'
                        WHEN old.doc IS NULL THEN 'added'
                        WHEN old.category<>item->>2 AND old.parts<>item->3 THEN 'both'
                        WHEN old.category<>item->>2 THEN 'group'
                        WHEN old.parts<>item->3 THEN 'parts'
                        ELSE 'same' END
            FROM redrag.suite_pages p
            CROSS JOIN LATERAL jsonb_array_elements(p.items) item
            LEFT JOIN old ON old.doc=item->>0 AND old.version=item->>1
            WHERE p.project_id=%s AND p.device_id=%s AND p.bucket=ANY(%s)
              AND p.checksum=(%s::jsonb)->>p.bucket::text
            RETURNING change_kind
        )
        SELECT change_kind,count(*) AS n FROM inserted GROUP BY change_kind
        """,
        (*ref, changed, Jsonb(before), generation, baseline, *ref, changed, Jsonb(after)),
    ).fetchall()
    details = {"directory_generation": generation}
    if not baseline:
        by_kind = Counter({r["change_kind"]: r["n"] for r in counts})
        changes = {key: by_kind[key] for key in ("added", "parts", "group", "both")}
        changes["removed"] = previous["documents"] + changes["added"] - summary["documents"]
        require(changes["removed"] >= 0, "invalid_inventory")
        details["changes"] = changes
    return details


def sync(db, ref, action, data):
    current = inventory(db, ref)
    revision = current["revision"] if current else None
    if action == "inventory-status":
        fields(data, "")
        return {"revision": revision, "publication": "v1"}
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
        return {"missing": missing, "page_batch": "v1"}
    require(
        current and current["staging"] and current["staging"] == data.get("revision"), "inventory_changed"
    )
    manifest = current["pending"]
    if action == "inventory-page":
        fields(data, "revision number rows")
        page = {"number": data["number"], "rows": data["rows"]}
        return {"number": _accept_pages(db, ref, manifest, [page])[0]}
    if action == "inventory-pages":
        fields(data, "revision pages")
        require(len(canonical(data)) <= MAX_BATCH_BYTES, "invalid_page")
        return {"numbers": _accept_pages(db, ref, manifest, data["pages"])}
    fields(data, "revision base")
    require(action == "inventory-commit" and data["base"] == revision, "inventory_changed")
    missing, summary = _parts(db, ref, manifest)
    require(not missing, "missing_page")
    directory = _refresh_directory(db, ref, current, summary)
    db.execute(
        """
        UPDATE redrag.suite_inventory SET manifest=pending, revision=staging, summary=%s, staging=NULL,
            pending=NULL,touched=clock_timestamp() WHERE project_id=%s AND device_id=%s
    """,
        (Jsonb({**summary, **directory}), *ref),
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


def browse(db, ref, summary, *, offset=0, doc="", version="", category="", change=""):
    """Read one page from the committed directory, never from pending uploads."""
    generation = summary.get("directory_generation", 0)
    where = "project_id=%s AND device_id=%s"
    params = list(ref)
    for column, value in (("doc", doc), ("version", version), ("category", category)):
        if value:
            where += f" AND {column}=%s"
            params.append(value)
    if change:
        require(change in ("any", "added", "parts", "group", "both"), "invalid_inventory")
        where += " AND generation=%s AND change_kind<>'same'"
        params.append(generation)
        if change != "any":
            where += " AND change_kind=%s"
            params.append(change)
    if not doc and not version and not change:
        total = summary.get("groups", {}).get(category, 0) if category else summary.get("documents", 0)
    else:
        total = db.execute(
            f"SELECT count(*) AS n FROM redrag.suite_directory WHERE {where}",
            params,
        ).fetchone()["n"]
    rows = db.execute(
        f"""
        SELECT doc,version,category,fragments,
               CASE WHEN generation=%s THEN change_kind ELSE 'same' END AS change_kind
        FROM redrag.suite_directory WHERE {where}
        ORDER BY doc,version LIMIT 50 OFFSET %s
        """,
        (generation, *params, offset),
    ).fetchall()
    return rows, total
