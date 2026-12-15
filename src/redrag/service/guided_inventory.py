"""Project and device scoped display information for SDK projects."""

from __future__ import annotations

from psycopg.types.json import Jsonb

from redrag.core.provenance import digest
from redrag.sdk.inventory import APP_FIELDS, DOC_FIELDS, minimal_inventory, validate_inventory
from redrag.service.guided_plan import resources
from redrag.service.store import StoreError


def get_inventory(db, project, device):
    if not device:
        return None
    row = db.execute("""
        SELECT * FROM redrag.guided_inventory WHERE project_id=%s AND device_id=%s
          AND updated_at>clock_timestamp()-interval '30 days'
    """, (project, device)).fetchone()
    if row:
        row["stamp"] = digest([device, row["revision"], row["updated_at"].isoformat(), row["display"]["profile"]])
    return row


def _changed(db, project, device):
    # A tab opened before a label/group change must review its selections.
    db.execute("""
        UPDATE redrag.guided_tests SET version=version+1 WHERE project_id=%s AND device_id=%s
    """, (project, device))


def _merge(source, previous, edited, fields):
    return {**source, **{k: edited[k] for k in fields if edited[k] != previous[k]}}


def _merge_edits(previous, source):
    if not previous or source["profile"] != previous["source"]["profile"]:
        return source
    prior, edited = previous["source"], previous["display"]
    if pairs(prior) != pairs(source):
        raise StoreError("invalid_inventory")
    return validate_inventory(dict(
        profile=source["profile"], app=_merge(source["app"], prior["app"], edited["app"], APP_FIELDS),
        **({"accounts": source["accounts"]} if "accounts" in source else {}),
        documents=[_merge(incoming, old, new, DOC_FIELDS)
                   for incoming, old, new in zip(source["documents"], prior["documents"], edited["documents"])],
    ))


def pairs(data):
    return [(item["doc_id"], item["version"]) for item in data["documents"]]


def publish(db, project, device, payload):
    data = validate_inventory(payload)
    row = get_inventory(db, project, device)
    if row and row["source"] == data:
        return {"revision": row["revision"], "confirmed": row["confirmed"]}
    display = _merge_edits(row, data)
    result = db.execute("""
        INSERT INTO redrag.guided_inventory AS i (project_id,device_id,source,display)
        VALUES (%s,%s,%s,%s) ON CONFLICT (project_id,device_id)
        DO UPDATE SET source=EXCLUDED.source,display=EXCLUDED.display,confirmed=false,selected_questions='[]',
                      revision=i.revision+1,updated_at=clock_timestamp()
        RETURNING revision, confirmed
    """, (project, device, Jsonb(data), Jsonb(display))).fetchone()
    _changed(db, project, device)
    return result


def discover(db, project, device, sample):
    """Only derive aliases from a received record. Never overwrite an explicit SDK sync."""
    row = get_inventory(db, project, device)
    fingerprint = digest(sample["profile"])
    if row and (row["source"]["profile"] == fingerprint or row["confirmed"]):
        return
    if row and (any(row["source"]["app"].values()) or
                any(item[field] for item in row["source"]["documents"] for field in DOC_FIELDS)):
        return
    publish(db, project, device, minimal_inventory(fingerprint, resources(sample)))


def labels_for(row, sample):
    if not row or row["display"]["profile"] != digest(sample["profile"]):
        return {}
    listing = row["display"]
    if pairs(listing) != resources(sample):
        return {}
    return dict(zip(pairs(listing), listing["documents"]))


def inputs(display):
    for field, limit in APP_FIELDS.items():
        yield "app_" + field, display["app"], field, limit
    for index, doc in enumerate(display["documents"]):
        for field, limit in DOC_FIELDS.items():
            yield f"d{index}_{field}", doc, field, limit


def confirm(db, project, device, fields):
    row = get_inventory(db, project, device)
    if not row or row["stamp"] != fields.get("stamp"):
        raise StoreError("test_changed")
    display = row["display"]
    expected = {name for name, *_ in inputs(display)} | {"stamp"}
    if set(fields) != expected:
        raise StoreError("invalid_form")
    for name, item, key, _ in inputs(display):
        item[key] = fields[name]
    try:
        data = validate_inventory(display)
    except ValueError:
        raise StoreError("invalid_inventory") from None
    db.execute("""
        UPDATE redrag.guided_inventory SET selected_questions=CASE WHEN display=%s THEN selected_questions
               ELSE '[]'::jsonb END,display=%s,confirmed=true,revision=revision+1,
               updated_at=clock_timestamp() WHERE project_id=%s AND device_id=%s
    """, (Jsonb(data), Jsonb(data), project, device))
    _changed(db, project, device)


def suggested_permissions(db, project, info):
    """Only reuse unanimous, confirmed policies for the same account, principal and catalog."""
    if info["draft"]:
        return
    source = info["samples"][0]["profile"]
    rows = db.execute("""
        SELECT frozen FROM redrag.guided_runs WHERE project_id=%s AND device_id=%s
          AND status='completed' AND created_at>clock_timestamp()-interval '30 days'
          AND frozen->'profile'=%s ORDER BY created_at DESC LIMIT 30
    """, (project, info["device"], Jsonb(source))).fetchall()
    suggestions = {}
    for sample in info["samples"]:
        account = sample["account"]
        identity = {**sample["identity"], "identity_id": account, "tenant_status": "known"}
        choices = {tuple(row["frozen"]["permissions"][account]) for row in rows
                   if identity in row["frozen"]["policy"]["identities"]}
        if len(choices) == 1:
            suggestions[account] = list(choices.pop())
    if suggestions:
        info["suggestion"] = {"permissions": suggestions}
