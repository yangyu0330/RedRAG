"""Local binding from primary records to the exact objects used by an app.

A retriever result with the same text, a newly constructed Document, or
caller-provided display metadata cannot substitute for a registered object.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
from typing import Iterable

from redrag.core.provenance import ObservationProfile, canonical
from redrag.sdk.ledger import LocalError, identifier


def _aliases(item):
    data = item if type(item) is dict else getattr(item, "metadata", None)
    if type(data) is not dict:
        raise LocalError("invalid_source")
    return data.get("doc_id"), data.get("version"), data.get("chunk_id", "whole")


def document_fields(item):
    """Read only opaque ids from native rows or LangChain Documents."""
    doc, version, chunk = _aliases(item)
    return identifier(doc), identifier(version), identifier(chunk)


def document_text(item) -> str:
    value = item.get("text") if type(item) is dict else getattr(item, "page_content", None)
    if type(value) is not str or not value or len(value) > 1048576:
        raise LocalError("invalid_source")
    return value


@dataclass(frozen=True, repr=False)
class _Record:
    original: object
    text: str
    key: tuple[str, str, str]


class Catalog:
    """Hold strong references to immutable primary rows, before retrieval.

    Instantiate once when loading the source. Rebuild after changing any row.
    Document content stays in the caller's memory, never in the local ledger.
    """

    def __init__(self, records: Iterable):
        rows = []
        identities = set()
        for record in records:
            key = document_fields(record)
            if len(rows) >= 1000 or key in identities:
                raise LocalError("ambiguous_or_large_catalog")
            rows.append(_Record(record, document_text(record), key))
            identities.add(key)
        if not rows or len({r.key[:2] for r in rows}) > 128:
            raise LocalError("invalid_catalog_size")
        self._rows = tuple(rows)
        self._indices = {id(row.original): i for i, row in enumerate(self._rows)}
        self._profiles = {}
        self._control_sources = {}

    def _control_source(self, token, matches):
        # Cache only a keyed marker reference in this immutable snapshot.
        # Question and answer checks, identity, live row checks and all signed
        # request evidence are still performed anew for every capture.
        if token in self._control_sources:
            return self._control_sources[token]
        resource = None
        for row in self._rows:
            if matches(row.text):
                if resource is not None and resource != row.key[:2]:
                    raise LocalError("control_marker_not_unique")
                resource = row.key[:2]
        if resource is None:
            raise LocalError("control_marker_not_unique")
        if len(self._control_sources) < 64:
            self._control_sources[token] = resource
        return resource

    def _profile(self, ledger, adapter: str) -> ObservationProfile:
        secret = ledger.key("catalog")
        key_id = hmac.digest(secret, b"key-id", "sha256").hex()[:20]
        if (key_id, adapter) not in self._profiles:
            mac = hmac.new(secret, b"catalog-v1\0", hashlib.sha256)
            sources = []
            for index, row in enumerate(self._rows):
                mac.update(canonical([index, *row.key, row.text]))
                sources.append((str(index), *row.key))
            self._profiles[key_id, adapter] = ObservationProfile(
                profile_id="sdk-text-chat", key_id=key_id, epoch="1", namespace=ledger.project_id,
                snapshot_digest=mac.hexdigest(), transport_digest=hashlib.sha256(adapter.encode("ascii")).hexdigest(),
                sources=tuple(sources),
            )
        return self._profiles[key_id, adapter]

    def _unchanged(self) -> bool:
        try:
            for row in self._rows:
                # The original key was validated on registration. Require exact
                # built-in strings before comparing, including for unselected rows.
                doc, version, chunk = _aliases(row.original)
                if (type(doc) is not str or type(version) is not str or type(chunk) is not str
                        or (doc, version, chunk) != row.key or document_text(row.original) != row.text):
                    return False
            return True
        except LocalError:
            return False

    def _resolve(self, item) -> tuple[str, str]:
        index = self._indices.get(id(item))
        if index is None:
            raise LocalError("unbound_source")
        row = self._rows[index]
        if row.original is not item or document_text(item) != row.text or document_fields(item) != row.key:
            raise LocalError("changed_source")
        return str(index), row.text
