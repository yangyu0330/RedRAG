"""Read only declared document objects and allowlisted app attributes."""

from __future__ import annotations

from hashlib import sha256

from redrag.core.provenance import canonical
from redrag.sdk.catalog import Catalog, document_fields, document_text
from redrag.sdk.inventory import label
from redrag.sdk.ledger import LocalError

_LABELS = ("doc_id", "version", "chunk_id", "title", "description", "group", "file_name",
           "filename", "summary", "category")


def first(*items):
    return next((item for item in items if item is not None), None)


def member(key, *objects):
    for obj in objects:
        if obj is not None:
            value = obj.get(key) if type(obj) is dict else getattr(obj, key, None)
            if value is not None:
                return value
    return None


def _row(source, metadata):
    values = metadata(source) if metadata else (source if type(source) is dict else member("metadata", source))
    if type(values) is not dict:
        raise LocalError("source_metadata_required")
    record = {key: values[key] for key in _LABELS if key in values}
    if type(source) is dict:
        record["text"] = source.get("text")
    else:
        text = first(member("page_content", source), member("text", source))
        if text is None:
            question, answer = member("question", source), member("answer", source)
            if type(question) is str and type(answer) is str:
                text = f"Q: {question}\nA: {answer}"
        record["text"] = text
    try:
        for alias in document_fields(record):
            label(alias, 64)
        document_text(record)
    except LocalError:
        raise LocalError("source_metadata_required") from None
    return record


class Index:
    """Keep primary objects alive and bind hits by identity, never similarity."""

    def __init__(self, sources, metadata=None):
        if not callable(sources) or (metadata is not None and not callable(metadata)):
            raise LocalError("source_metadata_required")
        self._sources = sources
        self._metadata = metadata
        original = sources()
        if type(original) not in (list, tuple) or not 1 <= len(original) <= 1000:
            raise LocalError("source_list_required")
        self._original = tuple(original)
        self.rows = tuple(_row(doc, metadata) for doc in self._original)
        self._by_id = {id(doc): i for i, doc in enumerate(self._original)}
        if len(self._by_id) != len(self.rows):
            raise LocalError("ambiguous_or_large_catalog")
        self.catalog = Catalog(self.rows)
        self.revision = sha256(canonical([[*document_fields(row), document_text(row)] for row in self.rows])).hexdigest()

    def verify(self):
        current = self._sources()
        if (type(current) not in (tuple, list) or len(current) != len(self.rows)
                or not self.catalog._unchanged() or any(
                    doc is not self._original[i] or _row(doc, self._metadata) != self.rows[i]
                    for i, doc in enumerate(current))):
            raise LocalError("catalog_changed")

    def entity_key(self, row, name):
        """Read one local business key from the original object. Never add it to inventory."""
        pos = self.catalog._indices.get(id(row))
        if pos is None or self.rows[pos] is not row:
            raise LocalError("unbound_source")
        item = self._original[pos]
        values = self._metadata(item) if self._metadata else (
            item if type(item) is dict else member("metadata", item))
        return values.get(name) if type(values) is dict else None

    def _resolve(self, hit):
        # A tuple (chunk, score), a FAQ Match, or a directly returned document.
        if type(hit) is tuple and len(hit) == 2:
            doc = hit[0]
        elif id(hit) in self._by_id:
            doc = hit
        else:
            doc = member("entry", hit)
        index = self._by_id.get(id(doc))
        if index is None or self._original[index] is not doc:
            raise LocalError("unbound_source")
        if _row(doc, self._metadata) != self.rows[index]:
            raise LocalError("catalog_changed")
        return self.rows[index]

    def resolve(self, hits):
        if type(hits) not in (list, tuple) or not 1 <= len(hits) <= 128:
            raise LocalError("unbound_source")
        return [self._resolve(hit) for hit in hits]
