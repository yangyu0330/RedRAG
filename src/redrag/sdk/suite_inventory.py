"""Versioned source inventories. Only aliases and device-keyed commitments leave the app."""

from __future__ import annotations

import re
from collections import defaultdict
from contextlib import nullcontext
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any

from redrag.core.provenance import canonical, digest
from redrag.sdk.ledger import LocalError, fingerprint, identifier

BUCKETS = 128
MAX_GROUPS = 128
MAX_DOCUMENTS = 40_000
MAX_FRAGMENTS = 120_000
MAX_PAGE = 180_000
MAX_BATCH_PAGES = 12
MAX_BATCH_BYTES = 240_000
_HEX = re.compile("[0-9a-f]+")


def require(condition, code="invalid_suite"):
    if not condition:
        raise LocalError(code)


def fields(value, names):
    require(type(value) is dict and set(value) == set(names.split()))
    return value


def hex_id(value, length=64):
    require(type(value) is str and len(value) == length and _HEX.fullmatch(value) is not None)
    return value


def bucket(pair):
    return int(digest(list(pair))[:4], 16) % BUCKETS


def pair(value):
    require(type(value) is list and len(value) == 2)
    return tuple(map(identifier, value))


def _encode_page(rows):
    require(type(rows) is list and 0 < len(rows) <= 1800)
    encoded = canonical(rows)
    require(len(encoded) <= MAX_PAGE)
    return encoded


def inspect_page(number, rows):
    require(type(number) is int and 0 <= number < BUCKETS)
    encoded = _encode_page(rows)
    groups, chunks, last = defaultdict(int), 0, None
    for row in rows:
        require(type(row) is list and len(row) == 4)
        key = pair(row[:2])
        require(bucket(key) == number and (last is None or last < key))
        last = key
        groups[identifier(row[2])] += 1
        parts = row[3]
        require(type(parts) is dict and 0 < len(parts) <= 1024)
        for name, token in parts.items():
            identifier(name)
            hex_id(token)
        chunks += len(parts)
    return dict(groups), chunks, sha256(encoded).hexdigest()


def check_page(number, rows):
    return inspect_page(number, rows)[:2]


def check_manifest(manifest):
    require(type(manifest) is dict and 1 <= len(manifest) <= BUCKETS)
    require(set(manifest) <= {str(i) for i in range(BUCKETS)})
    for checksum in manifest.values():
        hex_id(checksum)
    return digest(manifest)


@dataclass(frozen=True, slots=True)
class Source:
    doc: str
    version: str
    group: str
    chunk: str
    original: Any = field(repr=False)
    text_of: Any = field(repr=False)
    identity_of: Any = field(default=None, repr=False)

    @classmethod
    def document(cls, original, *, doc, version, group, chunk="main", text_of=None, identity_of=None):
        """Use the actual retrieved object. Keep an immutable application revision per document."""
        return cls(doc, version, group, chunk, original, text_of or _text, identity_of)

    @classmethod
    def from_app(cls, original):
        """Recognize documented document shapes only. Never derive a version or identity from text."""
        if isinstance(original, cls):
            return original
        try:
            if type(original) is dict and "text" in original:
                return cls.document(
                    original,
                    doc=original["doc_id"],
                    version=original["version"],
                    group=original["group"],
                    chunk=original["chunk_id"],
                    identity_of=_metadata,
                )
            if callable(getattr(original, "get_content", None)) and hasattr(original, "node_id"):
                return cls.from_llama_index(original)
            if hasattr(original, "page_content"):
                return cls.from_langchain(original)
        except (KeyError, TypeError, AttributeError):
            pass
        raise LocalError("source_metadata_required")

    @classmethod
    def from_langchain(cls, document):
        meta = document.metadata
        return cls.document(
            document,
            doc=meta["doc_id"],
            version=meta["version"],
            group=meta["group"],
            chunk=meta["chunk_id"],
            identity_of=lambda d: _metadata(d.metadata),
        )

    @classmethod
    def from_llama_index(cls, node):
        meta = node.metadata
        return cls.document(
            node,
            doc=meta["doc_id"],
            version=meta["version"],
            group=meta["group"],
            chunk=node.node_id,
            text_of=lambda n: n.get_content(),
            identity_of=lambda n: _metadata(n.metadata, n.node_id),
        )


def _metadata(meta, chunk=None):
    return meta["doc_id"], meta["version"], meta["group"], meta["chunk_id"] if chunk is None else chunk


def _text(obj):
    return obj["text"] if type(obj) is dict else obj.page_content


class Corpus:
    """A snapshot of original application objects. Never infer object identity from text."""

    def __init__(self, device, sources, *, read_revision=None, resolve_source=None):
        self._secret = device.key("suite-sources-v1")
        require(resolve_source is None or callable(resolve_source), "source_metadata_required")
        self._resolve = resolve_source
        self._read_revision = read_revision
        self.snapshot = self._revision()
        self._markers = set()
        if callable(sources):
            sources = sources()
        self._index = {}
        self._by_ref = {}
        rows = {}
        groups = set()
        for original in sources:
            item = Source.from_app(original)
            key = (identifier(item.doc), identifier(item.version))
            group, chunk = identifier(item.group), identifier(item.chunk)
            row = rows.setdefault(key, [*key, group, {}])
            groups.add(group)
            require(
                len(groups) <= MAX_GROUPS and len(rows) <= MAX_DOCUMENTS and len(self._index) < MAX_FRAGMENTS,
                "inventory_limit",
            )
            require(
                row[2] == group and chunk not in row[3] and id(item.original) not in self._index,
                "ambiguous_document",
            )
            require(len(row[3]) < 1024)
            token = self._token(item)
            row[3][chunk] = token
            self._index[id(item.original)] = (item, token)
            self._by_ref[(*key, chunk)] = item
        self.pages = {}
        for key in sorted(rows):
            self.pages.setdefault(str(bucket(key)), []).append(rows[key])
        # Keys, aliases, uniqueness and chunk limits were checked while building
        # the sorted pages. Encode once for both the size bound and commitment.
        self._sizes = {}
        self.manifest = {}
        for number, page in self.pages.items():
            encoded = _encode_page(page)
            self._sizes[number] = len(encoded)
            self.manifest[number] = sha256(encoded).hexdigest()
        self.revision = check_manifest(self.manifest)
        self._pairs = frozenset(rows)
        self.groups = tuple(sorted(groups))
        self.count = len(rows)
        self.fragments = len(self._index)
        self.guard()

    def _revision(self):
        if self._read_revision is None:
            return None
        revision = self._read_revision()
        require(
            (type(revision) is str and 0 < len(revision) <= 512) or (type(revision) is int and revision >= 0),
            "source_changed",
        )
        return fingerprint(self._secret, "inventory-revision", revision)

    def guard(self):
        require(self.snapshot == self._revision(), "source_changed")

    @property
    def resolves_copies(self):
        return self._resolve is not None

    def _check(self, source):
        try:
            if source.identity_of:
                current = source.identity_of(source.original)
                require(
                    tuple(current) == (source.doc, source.version, source.group, source.chunk),
                    "source_changed",
                )
            text = source.text_of(source.original)
        except (AttributeError, KeyError, TypeError):
            raise LocalError("source_changed") from None
        require(type(text) is str and 0 < len(text) <= 2_000_000, "unavailable_source")
        return fingerprint(self._secret, "fragment", [source.doc, source.version, source.chunk, text]), text

    def _token(self, source):
        return self._check(source)[0]

    def _bound(self, obj):
        self.guard()
        entry = self._index.get(id(obj))
        if entry:
            source, token = entry
            require(source.original is obj, "unregistered_source")
        else:
            # Only an explicit adapter may re-bind an object reloaded from the real store.
            # The lookup uses an immutable composite identifier, never a text match.
            require(self._resolve is not None, "unregistered_source")
            source = self._resolve(obj)
            require(
                isinstance(source, Source) and source.original is obj and callable(source.identity_of),
                "source_metadata_required",
            )
            key = identifier(source.doc), identifier(source.version), identifier(source.chunk)
            original = self._by_ref.get(key)
            require(original is not None, "unregistered_source")
            require(identifier(source.group) == original.group, "source_changed")
            token = self._index[id(original.original)][1]
            require(self._token(original) == token, "source_changed")
        actual, text = self._check(source)
        require(actual == token, "source_changed")
        self.guard()
        return [source.doc, source.version, source.chunk, token], text, source.group

    def bound_detail(self, obj):
        return self._bound(obj)

    def reference(self, obj):
        return self._bound(obj)[0]

    def text(self, obj):
        return self._bound(obj)[1]

    def contains(self, pair):
        return tuple(pair) in self._pairs

    def marker(self, marker, expected):
        self.markers([(marker, expected)])

    def markers(self, entries):
        """Read each live object once per pass, including every competing version.

        A substring may be shared by overlapping markers. Check every literal
        independently without storing document text or deriving an identity from it.
        """
        self.guard()
        targets = {}
        for marker, expected in entries:
            require(
                type(marker) is str and 6 <= len(marker) <= 128 and marker.strip() == marker,
                "invalid_marker",
            )
            expected = tuple(expected)
            require(targets.setdefault(marker, expected) == expected, "marker_not_unique_to_version")
        if self.snapshot:
            targets = {m: pair for m, pair in targets.items() if (m, pair) not in self._markers}
        if not targets:
            return
        found = set()
        for key, source in self._by_ref.items():
            text = source.text_of(source.original)
            require(type(text) is str and 0 < len(text) <= 2_000_000, "unavailable_source")
            for marker in targets:
                if marker in text:
                    require(key[:2] == targets[marker], "marker_not_unique_to_version")
                    found.add(marker)
        require(len(found) == len(targets), "marker_not_unique_to_version")
        self.guard()
        if self.snapshot:
            self._markers.update(targets.items())

    def verify(self, *, request=False):
        self.guard()
        # A transactional app revision covers the full inventory. Actual observed
        # fragments are checked against the snapshot again in reference().
        if request and self.snapshot:
            return
        for source, token in self._index.values():
            require(self._token(source) == token, "source_changed")
        require(
            self.revision == check_manifest(self.manifest)
            and self.manifest == {k: digest(v) for k, v in self.pages.items()},
            "source_changed",
        )
        self.guard()

    def preview(self):
        return {
            "revision": self.revision,
            "groups": list(self.groups),
            "documents": self.count,
            "fragments": self.fragments,
        }

    def sync(self, project, *, publish=None):
        """Retry safely after a disconnect. Only an atomic finish changes the active revision."""
        self.verify()
        connection = getattr(project, "_inventory_connection", None)
        with connection() if connection else nullcontext(project._request) as request:
            return self._sync(request, publish)

    def _batches(self, missing):
        # All row fields are ASCII aliases or hex strings. Allow extra space
        # for the revision and the individual page envelopes.
        pages, size = [], 128
        for key in missing:
            cost = self._sizes[key] + 32
            if pages and (len(pages) == MAX_BATCH_PAGES or size + cost > MAX_BATCH_BYTES):
                yield pages
                pages, size = [], 128
            pages.append({"number": int(key), "rows": self.pages[key]})
            size += cost
        if pages:
            yield pages

    def _sync(self, request, publish=None):
        status = request("inventory-status", {})
        base = status["revision"]
        if publish and "publication" in status:
            require(status["publication"] == "v1", "invalid_inventory")
        changed = base != self.revision
        sent = self._stage(request, base) if changed else 0
        self.guard()
        result = dict(self.preview(), pages_sent=sent)
        if publish and status.get("publication") == "v1":
            # A failed or lost acknowledgement must never fall back to individual writes.
            result["cases"] = publish(request, base)
        elif changed:
            ack = request("inventory-commit", {"revision": self.revision, "base": base})
            require(ack["revision"] == self.revision, "source_changed")
        return result

    def _stage(self, request, base):
        body = {"base": base, "manifest": self.manifest}
        stage = request("inventory-stage", body)
        missing = stage.get("missing")
        require(
            type(missing) is list
            and len(missing) <= len(self.pages)
            and all(type(k) is str and k in self.pages for k in missing)
            and len(set(missing)) == len(missing),
            "unexpected_page",
        )
        if stage.get("page_batch") == "v1":
            for pages in self._batches(missing):
                reply = request("inventory-pages", {"revision": self.revision, "pages": pages})
                require(reply.get("numbers") == [p["number"] for p in pages], "unexpected_page")
        else:
            for number in missing:
                request(
                    "inventory-page",
                    {"revision": self.revision, "number": int(number), "rows": self.pages[number]},
                )
        return len(missing)
