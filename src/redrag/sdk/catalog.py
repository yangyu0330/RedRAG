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


def document_fields(item):
    """Read only opaque ids from native rows or LangChain Documents."""
    data = item if type(item) is dict else getattr(item, "metadata", None)
    if type(data) is not dict:
        raise LocalError("invalid_source")
    return identifier(data.get("doc_id")), identifier(data.get("version")), identifier(data.get("chunk_id", "whole"))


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
            return all(document_fields(row.original) == row.key and document_text(row.original) == row.text
                       for row in self._rows)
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
