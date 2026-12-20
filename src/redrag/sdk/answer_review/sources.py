"""Local preview of a versioned business reference, separate from the app catalog.

Only load an approved export. One in-memory connection belongs to one reviewer,
project and collection. No credentials, network, persistent files or background
jobs. Parts from this store must never become evidence of actual model input.
"""

import csv
from dataclasses import dataclass
from datetime import date
import hmac
import sqlite3

from redrag.core.provenance import canonical
from redrag.sdk.ledger import LocalError, identifier


@dataclass(frozen=True, repr=False)
class Part:
    version: str
    chunk: str
    entity: str  # an opaque key covering the applicable business dimensions
    field: str
    value: int  # canonical integer units defined once by the source mapping
    since: date
    until: date | None  # explicit None means open-ended
    priority: int = 0  # lower is more authoritative


@dataclass(frozen=True, repr=False)
class Document:
    doc: str
    group: str
    parts: tuple[Part, ...]  # all versions and chunks replacing this parent


@dataclass(frozen=True, repr=False)
class Page:
    number: int
    records: tuple[Document, ...] = ()
    removed: tuple[str, ...] = ()


@dataclass(frozen=True, repr=False)
class Manifest:
    revision: int
    base: int | None  # None = a full export
    pages: int
    changes: int  # distinct parents, including deletions
    documents: int
    versions: int
    chunks: int


@dataclass(frozen=True, repr=False)
class Selection:
    state: str
    value: int | None = None
    refs: tuple[tuple[str, str, str], ...] = ()
    groups: tuple[str, ...] = ()


@dataclass(frozen=True)
class SyncIssue:
    """Fixed local diagnostic. Page is the stream position, not a source row."""

    code: str
    page: int | None


_ISSUES = frozenset({
    "invalid_manifest_or_base", "invalid_page", "unknown_deletion", "invalid_document_or_group",
    "invalid_alias", "invalid_part", "version_reused", "incomplete_export", "invalid_export_date",
    "noncanonical_export_value", "missing_columns", "group_conflict", "document_too_large",
    "invalid_page_size", "ambiguous_export_header", "wrong_column_count",
})


def _issue_code(error):
    if (type(error) is LocalError and len(error.args) == 1 and type(error.args[0]) is str
            and error.args[0] in _ISSUES):
        return error.args[0]
    if type(error) is sqlite3.IntegrityError:
        return "duplicate_source"
    if type(error) is csv.Error:
        return "invalid_csv"
    return "source_unavailable"


_SCHEMA = """
PRAGMA temp_store=MEMORY;
PRAGMA foreign_keys=ON;
CREATE TABLE docs (doc TEXT PRIMARY KEY, group_id TEXT NOT NULL);
CREATE TABLE parts (
  doc TEXT NOT NULL REFERENCES docs(doc) ON DELETE CASCADE,
  version TEXT NOT NULL, chunk TEXT NOT NULL, entity TEXT NOT NULL, field TEXT NOT NULL,
  amount INTEGER NOT NULL, since INTEGER NOT NULL, until_day INTEGER, priority INTEGER NOT NULL,
  PRIMARY KEY(doc,version,chunk)
);
CREATE INDEX by_entity ON parts(entity,field,priority,since,until_day);
CREATE TEMP TABLE changed(doc TEXT PRIMARY KEY);
"""


def _part(doc, item):
    if (type(item) is not Part or type(item.value) is not int or not 0 <= item.value < 10**15
            or type(item.priority) is not int or not 0 <= item.priority <= 10000
            or type(item.since) is not date or (item.until is not None and
                                                (type(item.until) is not date or item.until <= item.since))):
        raise LocalError("invalid_part")
    return (doc, identifier(item.version), identifier(item.chunk), identifier(item.entity),
            identifier(item.field), item.value, item.since.toordinal(),
            None if item.until is None else item.until.toordinal(), item.priority)


class ReferenceBook:
    """Single-threaded, approval-scoped, disposable business reference."""

    def __init__(self, *, project, collection, groups):
        self.project = identifier(project)
        self.collection = identifier(collection)
        if type(groups) is not tuple or not groups:
            raise LocalError("review_groups_required")
        self._groups = frozenset(identifier(g) for g in groups)
        self._db = sqlite3.connect(":memory:", isolation_level=None)
        self._db.executescript(_SCHEMA)
        self._revision = None
        self._snapshot = object()
        self._seal = None
        self._ready = False
        self._loading = False
        self._closed = False
        self._issue = None
        self._reading = None

    @property
    def revision(self):
        return self._revision

    @property
    def available(self):
        return self._ready and not self._closed

    @property
    def issue(self):
        return self._issue

    def close(self):
        self._closed = True
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _replace(self, item):
        if (type(item) is not Document or identifier(item.group) not in self._groups
                or type(item.parts) is not tuple or not 1 <= len(item.parts) <= 4096):
            raise LocalError("invalid_document_or_group")
        doc = identifier(item.doc)
        self._db.execute("INSERT INTO changed VALUES (?)", (doc,))
        parts = [_part(doc, part) for part in item.parts]
        # An unchanged source version may receive a new validity interval or
        # approval group. Its field values and chunk identities stay fixed.
        previous = {}
        for version, chunk, entity, field, amount in self._db.execute(
                "SELECT version,chunk,entity,field,amount FROM parts WHERE doc=?", (doc,)):
            previous.setdefault(version, set()).add((chunk, entity, field, amount))
        incoming = {}
        for row in parts:
            incoming.setdefault(row[1], set()).add(row[2:6])
        if any(previous[k] != incoming[k] for k in previous.keys() & incoming.keys()):
            raise LocalError("version_reused")
        self._db.execute("DELETE FROM docs WHERE doc=?", (doc,))
        self._db.execute("INSERT INTO docs VALUES (?,?)", (doc, item.group))
        self._db.executemany("INSERT INTO parts VALUES (?,?,?,?,?,?,?,?,?)", parts)

    def _apply(self, manifest, pages):
        db = self._db
        if (type(manifest) is not Manifest or any(type(v) is not int or v < 0 for v in (
                manifest.revision, manifest.pages, manifest.changes,
                manifest.documents, manifest.versions, manifest.chunks))
                or not manifest.pages or manifest.revision <= (self._revision or 0)
                or (manifest.base is not None and
                    (type(manifest.base) is not int or manifest.base != self._revision))):
            raise LocalError("invalid_manifest_or_base")
        full = manifest.base is None
        db.execute("DELETE FROM changed")
        count = 0
        self._reading = 1
        for page in pages:
            count += 1
            if (type(page) is not Page or type(page.number) is not int or page.number != count
                    or count > manifest.pages or type(page.records) is not tuple
                    or type(page.removed) is not tuple or (full and page.removed)
                    or len(page.records) + len(page.removed) > 500):
                raise LocalError("invalid_page")
            for doc in page.removed:
                db.execute("INSERT INTO changed VALUES (?)", (identifier(doc),))
                if db.execute("DELETE FROM docs WHERE doc=?", (doc,)).rowcount != 1:
                    raise LocalError("unknown_deletion")
            for item in page.records:
                self._replace(item)
            self._reading = count + 1
        if count != manifest.pages:
            raise LocalError("incomplete_export")
        self._reading = None
        if full:
            db.execute("DELETE FROM docs WHERE doc NOT IN (SELECT doc FROM changed)")
        totals = db.execute("""
            SELECT (SELECT COUNT(*) FROM changed), (SELECT COUNT(*) FROM docs),
                   (SELECT COUNT(*) FROM (SELECT 1 FROM parts GROUP BY doc,version)),
                   (SELECT COUNT(*) FROM parts)
        """).fetchone()
        if totals != (manifest.changes, manifest.documents, manifest.versions, manifest.chunks):
            raise LocalError("incomplete_export")
        db.execute("DELETE FROM changed")

    def sync(self, manifest, pages):
        """Accept only an ordered, complete export. No stale fallback after interruption."""
        if self._closed or self._loading:
            raise LocalError("book_unavailable")
        self._ready = False
        self._loading = True
        self._issue = None
        self._reading = None
        try:
            self._db.execute("BEGIN")
            self._apply(manifest, pages)
            self._db.commit()
            self._revision = manifest.revision
            self._snapshot = object()
            self._seal = None
            self._ready = True
        except Exception as error:
            # A source iterator can raise arbitrary messages, including LocalError.
            self._issue = SyncIssue(_issue_code(error), self._reading)
        finally:
            self._loading = False
            if not self._closed and self._db.in_transaction:
                self._db.rollback()
        if not self.available:
            raise LocalError("reference_sync_failed")

    def _binding(self, key):
        """One ordered, keyed scan per committed snapshot and enrolled device."""
        if not self.available:
            raise LocalError("book_unavailable")
        tag = hmac.digest(key, b"source-key", "sha256")
        if self._seal is None or self._seal[0] != tag:
            mac = hmac.new(key, b"answer-source-1", "sha256")
            mac.update(canonical([self.project, self.collection, self.revision, sorted(self._groups)]))
            for row in self._db.execute("""
                SELECT doc, group_id, version, chunk, entity, field, amount, since, until_day, priority
                FROM docs LEFT JOIN parts USING(doc) ORDER BY doc,version,chunk
            """):
                mac.update(canonical(row))
            self._seal = (tag, mac.hexdigest())
        return self._seal[1]

    def _active_parts(self, entity, field, effective):
        """Callers must first bind an available revision and known scope."""
        day = effective.toordinal()
        return self._db.execute("""
            SELECT doc,version,chunk,amount,priority,group_id FROM parts JOIN docs USING(doc)
            WHERE entity=? AND field=? AND since<=? AND (until_day IS NULL OR ?<until_day)
            ORDER BY priority,doc,version,chunk LIMIT 33
        """, (identifier(entity), identifier(field), day, day)).fetchall()

    def lookup(self, *, revision, entity, field, effective):
        """Look up the applicable field without conditioning on the answer's value."""
        return self._lookup(revision=revision, entity=entity, field=field, effective=effective, parts=None)

    def _lookup(self, *, revision, entity, field, effective, parts):
        if not self.available or type(revision) is not int or revision != self._revision:
            return Selection("stale")
        if entity is None or type(effective) is not date:
            return Selection("scope_missing")
        matches = self._active_parts(entity, field, effective)
        if parts is not None:
            # Same-call disclosure review needs every priority, including
            # the 33rd row indicating truncation. Never store it on the book.
            parts[field] = matches
        if not matches:
            return Selection("missing")
        best = [row for row in matches if row[4] == matches[0][4]]
        if len(best) > 32:
            return Selection("too_many_sources")
        refs = tuple(row[:3] for row in best)
        groups = tuple(row[5] for row in best)
        if len({row[3] for row in best}) != 1:
            return Selection("source_conflict", refs=refs, groups=groups)
        return Selection("resolved", best[0][3], refs, groups)
