"""One mapping for a sorted, approved, read-only table export."""

import csv
from dataclasses import dataclass
from datetime import date
from itertools import groupby
import re

from redrag.sdk.ledger import LocalError, identifier
from .sources import Document, Page, Part


def _day(value):
    if type(value) is date:
        return value
    if type(value) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise LocalError("invalid_export_date")


def _integer(value):
    if type(value) is int and 0 <= value < 10**15:
        return value
    if type(value) is str and re.fullmatch(r"0|[1-9][0-9]{0,14}", value):
        return int(value)
    raise LocalError("noncanonical_export_value")


@dataclass(frozen=True, repr=False)
class Table:
    """Map canonical integer columns for one entity per document version.

    Supply rows grouped by document. Pass pages() directly to ReferenceBook.sync.
    The source owner explicitly identifies the open-ended date marker.
    """

    doc: str
    version: str
    group: str
    entity: str
    since: str
    until: str
    open_end: str | None
    columns: tuple[tuple[str, str], ...]  # field alias -> export column
    priority: str | None = None

    def __post_init__(self):
        if (type(self.columns) is not tuple or not 1 <= len(self.columns) <= 32
                or any(type(pair) is not tuple or len(pair) != 2 for pair in self.columns)
                or (self.open_end is not None and (type(self.open_end) is not str
                    or len(self.open_end) > 32 or re.search(r"[0-9]", self.open_end)))):
            raise LocalError("invalid_table_mapping")
        names = self._names()
        if (any(type(c) is not str or not 1 <= len(c) <= 128 for c in names)
                or len(names) != len(set(names))
                or len({identifier(k) for k, _ in self.columns}) != len(self.columns)):
            raise LocalError("ambiguous_table_mapping")

    def _names(self):
        names = [self.doc, self.version, self.group, self.entity, self.since, self.until]
        if self.priority is not None:
            names.append(self.priority)
        return names + [column for _, column in self.columns]

    def _read(self, doc, rows):
        parts = []
        group = None
        for row in rows:
            if type(row) is not dict or self.until not in row:
                raise LocalError("missing_columns")
            approved = identifier(row.get(self.group))
            if group is not None and approved != group:
                raise LocalError("group_conflict")
            group = approved
            version = identifier(row.get(self.version))
            entity = identifier(row.get(self.entity))
            since = _day(row.get(self.since))
            end = row[self.until]
            until = None if end == self.open_end else _day(end)
            rank = 0 if self.priority is None else _integer(row.get(self.priority))
            for field, column in self.columns:
                if len(parts) >= 4096:
                    raise LocalError("document_too_large")
                parts.append(Part(version, field, entity, field, _integer(row.get(column)), since, until, rank))
        return Document(doc, group, tuple(parts))

    def pages(self, rows, *, size=200):
        if type(size) is not int or not 1 <= size <= 500:
            raise LocalError("invalid_page_size")
        page = []
        number = 1
        for doc, group in groupby(rows, key=lambda row: identifier(row.get(self.doc))):
            page.append(self._read(doc, group))
            if len(page) == size:
                yield Page(number, tuple(page))
                number += 1
                page = []
        if page or number == 1:
            yield Page(number, tuple(page))

    def csv_pages(self, stream, *, size=200):
        """Parse CSV from an already open local stream, with no implicit file access."""
        reader = csv.reader(stream, strict=True)
        header = next(reader, [])
        if (not header or len(set(header)) != len(header) or any(not k for k in header)
                or not set(self._names()).issubset(header)):
            raise LocalError("ambiguous_export_header")
        def rows():
            for row in reader:
                if len(row) != len(header):
                    raise LocalError("wrong_column_count")
                yield dict(zip(header, row, strict=True))
        yield from self.pages(rows(), size=size)
