"""Read-only search of one explicitly scoped and approved Korean FAQ snapshot.

A caller prepares only authorized, applicable passages. No connection to the
application retriever and no inferred document identities or effective dates.
"""

import re
import sqlite3
from unicodedata import normalize

from redrag.sdk.ledger import LocalError
from .narrative import Candidates, _IndexState
from .review import Answer, Excerpt, Run


def _terms(text):
    letters = "".join(re.findall(r"[a-z0-9가-힣]+", normalize("NFKC", text).casefold()))
    return [letters[i:i+2] for i in range(len(letters) - 1)]


def _scope(run):
    # Do not reuse a snapshot across requests without a frozen scope.
    if not run.subject or not run.conditions:
        return run
    return (run.project, run.collection, run.revision, run.effective, run.entity, run.subject, run.conditions)


class FAQIndex:
    """Disposable, single-threaded, customer-local index. Rebuild on scope changes."""

    def __init__(self, *, run, passages, expected_count):
        if (type(run) is not Run or not run.entity or not run.effective
                or type(expected_count) is not int or expected_count < 1):
            raise LocalError("invalid_faq_snapshot")
        self._scope = _scope(run)
        self._state = _IndexState()
        self._items = []
        self._db = sqlite3.connect(":memory:")
        self._ready = False
        try:
            self._db.execute("PRAGMA temp_store=MEMORY")
            self._db.execute("CREATE VIRTUAL TABLE faq USING fts5(terms,content='')")
            with self._db:
                seen = set()
                for item in passages:
                    if (len(self._items) >= expected_count or type(item) is not Excerpt
                            or item.entity != run.entity or item.ref in seen):
                        raise LocalError("invalid_faq_passage")
                    terms = _terms(item.text)
                    if not terms:
                        raise LocalError("unsupported_faq_text")
                    self._items.append(item)
                    seen.add(item.ref)
                    self._db.execute("INSERT INTO faq(rowid,terms) VALUES (?,?)",
                                     (len(self._items), " ".join(terms)))
                if len(self._items) != expected_count:
                    raise LocalError("missing_faq_passages")
            self._ready = True
        except Exception:
            self.close()
        if not self._ready:
            raise LocalError("faq_snapshot_unavailable")

    def _check(self, answer):
        if not self._ready or type(answer) is not Answer or self._scope != _scope(answer.run):
            raise LocalError("faq_scope_mismatch")

    def entire_snapshot(self, answer):
        """Pass all rows in a small, trusted scope, including lexical nonmatches."""
        self._check(answer)
        if len(self._items) > 5:
            raise LocalError("narrow_faq_scope_required")
        return Candidates(answer.run, tuple(self._items), False, len(self._items), self._state)

    def search(self, answer, *, limit=5):
        """Search using the question alone. Return exact source records, never inferred IDs."""
        self._check(answer)
        if type(limit) is not int or not 1 <= limit <= 5:
            raise LocalError("invalid_faq_query")
        terms = tuple(dict.fromkeys(_terms(answer.question)))
        if not 1 <= len(terms) <= 128:
            raise LocalError("unsupported_faq_query")
        expression = " OR ".join('"' + term + '"' for term in terms)
        indices = self._db.execute(
            "SELECT rowid FROM faq WHERE faq MATCH ? ORDER BY rank,rowid LIMIT ?",
            (expression, limit+1)).fetchall()
        return Candidates(answer.run, tuple(self._items[i-1] for i, in indices[:limit]),
                          len(indices) > limit, len(self._items), self._state)

    def close(self):
        self._state.closed = True
        self._ready = False
        self._items.clear()
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
