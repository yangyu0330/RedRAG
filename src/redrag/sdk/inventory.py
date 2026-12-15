"""Optional display metadata. Document text and policy decisions are never inferred."""

from __future__ import annotations

import re
import unicodedata

from redrag.core.provenance import canonical
from redrag.sdk.catalog import Catalog
from redrag.sdk.ledger import LocalError, identifier
from redrag.sdk.observation import ADAPTER


APP_FIELDS = {"name": 80, "description": 240, "model": 80, "retriever": 80, "framework": 64}
DOC_FIELDS = {"title": 100, "description": 240, "group": 48}


def label(value, limit):
    if type(value) is not str:
        raise LocalError("invalid_display_value")
    value = unicodedata.normalize("NFC", value.strip())
    if (len(value) > limit or any(unicodedata.category(c).startswith("C") for c in value)
            or re.search(r"(?:[\\/<>@]|://|(?i:\b(?:bearer|authorization|password|secret|api[_-]?key)\s*[:= ]|"
                         r"\b(?:sk-|ghp_|github_pat_)[\w-]{10,}))", value)):
        raise LocalError("invalid_display_value")
    return value


def _labels(data, fields):
    if type(data) is not dict or set(data) != set(fields):
        raise LocalError("invalid_display_fields")
    return {k: label(data[k], limit) for k, limit in fields.items()}


def validate_inventory(data):
    if (type(data) is not dict or set(data) - {"accounts"} != {"profile", "app", "documents"}
            or type(data["profile"]) is not str or not re.fullmatch("[0-9a-f]{64}", data["profile"])
            or type(data["documents"]) is not list or not 1 <= len(data["documents"]) <= 128):
        raise LocalError("invalid_inventory")
    docs = []
    seen = set()
    for item in data["documents"]:
        if type(item) is not dict or set(item) != {"doc_id", "version", *DOC_FIELDS}:
            raise LocalError("invalid_inventory")
        key = identifier(item["doc_id"]), identifier(item["version"])
        if key in seen:
            raise LocalError("duplicate_document")
        seen.add(key)
        docs.append(dict(doc_id=key[0], version=key[1], **_labels({k: item[k] for k in DOC_FIELDS}, DOC_FIELDS)))
    docs.sort(key=lambda item: (item["doc_id"], item["version"]))
    result = dict(profile=data["profile"], app=_labels(data["app"], APP_FIELDS), documents=docs)
    # Display only, never a login assertion or an access decision.
    if "accounts" in data:
        aliases = data["accounts"]
        if type(aliases) is not list or not 1 <= len(aliases) <= 12:
            raise LocalError("invalid_account_aliases")
        checked = [identifier(alias) for alias in aliases]
        for alias in checked:
            label(alias, 64)
        if len(set(checked)) != len(checked):
            raise LocalError("invalid_account_aliases")
        result["accounts"] = sorted(checked)
    if len(canonical(result)) > 210_000:
        raise LocalError("inventory_too_large")
    return result


def minimal_inventory(profile, pairs):
    return dict(profile=profile, app=dict.fromkeys(APP_FIELDS, ""),
                documents=[dict(doc_id=doc, version=version, **dict.fromkeys(DOC_FIELDS, ""))
                           for doc, version in sorted(pairs)])


def preview_inventory(device, catalog, *, include_metadata=False, app=None, conditions=None, use_aliases=False):
    """Build the exact payload offline. Explicit app labels are always opt-in."""
    if (type(catalog) is not Catalog or not catalog._unchanged() or type(include_metadata) is not bool
            or type(use_aliases) is not bool or use_aliases and not include_metadata):
        raise LocalError("invalid_catalog")
    profile = catalog._profile(device, ADAPTER)
    payload = minimal_inventory(profile.fingerprint, {row.key[:2] for row in catalog._rows})
    if app is not None:
        if type(app) is not dict or set(app) - APP_FIELDS.keys():
            raise LocalError("invalid_display_fields")
        payload["app"].update(app)
    if include_metadata:
        if conditions is not None:
            if type(conditions) is not dict:
                raise LocalError("invalid_display_fields")
            for name in ("model", "retriever"):
                if not payload["app"][name]:
                    payload["app"][name] = conditions.get(name + "_id", "")
        docs = {(d["doc_id"], d["version"]): d for d in payload["documents"]}
        for row in catalog._rows:
            meta = row.original if type(row.original) is dict else row.original.metadata
            item = docs[row.key[:2]]
            for field, limit in DOC_FIELDS.items():
                value = meta.get(field)
                if not value and field == "title":
                    name = meta.get("file_name") or (meta.get("filename") if use_aliases else None)
                    if type(name) is str:
                        value = re.split(r"[\\/]", name)[-1]
                if use_aliases and not value and field in {"description", "group"}:
                    value = meta.get("summary" if field == "description" else "category")
                if value is None:
                    continue
                value = label(value, limit)
                if value and item[field] and value != item[field]:
                    raise LocalError("conflicting_chunk_metadata")
                if value:
                    item[field] = value
    return validate_inventory(payload)
