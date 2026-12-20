"""P0 reference book contract. Business exports, never app access decisions."""

from dataclasses import replace
from datetime import date, datetime
import unittest

from redrag.sdk.answer_review.sources import Document, Manifest, Page, Part, ReferenceBook
from redrag.sdk.ledger import LocalError


PAST = date(2024, 1, 1)
NOW = date(2026, 1, 1)
BEFORE = Part("v1", "c1", "item", "fee", 2000, PAST, NOW)
AFTER = Part("v2", "c1", "item", "fee", 3000, NOW, None)
DOC = Document("d1", "g1", (BEFORE, AFTER))
FIRST = Manifest(1, None, 1, 1, 1, 2, 2)
NEXT = replace(FIRST, base=1, revision=2)


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.book = ReferenceBook(project="p", collection="sales", groups=("g1", "g2"))
        self.addCleanup(self.book.close)
        self.book.sync(FIRST, [Page(1, (DOC,))])

    def pick(self, when=NOW, entity="item", revision=1):
        return self.book.lookup(revision=revision, entity=entity, field="fee", effective=when)

    def test_date_interval_and_missing_scope(self):
        self.assertEqual(self.pick(PAST).value, 2000)
        self.assertEqual(self.pick(NOW).value, 3000)
        self.assertEqual(self.pick(date(2023, 1, 1)).state, "missing")
        self.assertEqual(self.pick(entity="other").state, "missing")
        for when in (None, "2026-01-01", datetime(2026, 1, 1)):
            self.assertEqual(self.pick(when).state, "scope_missing")
        self.assertEqual(self.pick(entity=None).state, "scope_missing")
        self.assertEqual(self.pick(revision=True).state, "stale")
        self.assertEqual(self.pick(revision=2).state, "stale")

    def test_conflict_equal_values_and_explicit_priority(self):
        second = Document("d2", "g1", (replace(AFTER, value=5000),))
        add = replace(NEXT, documents=2, versions=3, chunks=3)
        self.book.sync(add, [Page(1, (second,))])
        self.assertEqual(self.pick(revision=2).state, "source_conflict")
        self.assertIsNone(self.pick(revision=2).value)
        second = replace(second, parts=(replace(AFTER, version="v3"),))
        self.book.sync(replace(add, base=2, revision=3), [Page(1, (second,))])
        self.assertEqual(len(self.pick(revision=3).refs), 2)
        second = replace(second, parts=(replace(AFTER, version="v4", value=5000, priority=1),))
        self.book.sync(replace(add, base=3, revision=4), [Page(1, (second,))])
        self.assertEqual(self.pick(revision=4).refs, (("d1", "v2", "c1"),))

    def test_atomic_interruption_blocks_stale_reads_and_can_resume_from_committed_base(self):
        observed = []
        def interrupted():
            yield Page(1, removed=("d1",))
            observed.append(self.pick().state)
            raise RuntimeError("private source text")
        with self.assertRaisesRegex(LocalError, "^reference_sync_failed$") as error:
            self.book.sync(replace(NEXT, pages=2), interrupted())
        self.assertIsNone(error.exception.__context__)
        self.assertEqual(observed, ["stale"])
        self.assertEqual(self.book.issue.code, "source_unavailable")
        self.assertEqual(self.book.issue.page, 2)
        self.assertEqual(self.book.revision, 1)
        self.assertEqual(self.pick().state, "stale")
        self.book.sync(Manifest(2, 1, 1, 1, 0, 0, 0), [Page(1, removed=("d1",))])
        self.assertEqual(self.pick(revision=2).state, "missing")

    def test_iterator_cannot_supply_free_text_as_a_diagnostic_code(self):
        class Broken:
            def __iter__(self):
                raise LocalError("private value")
        with self.assertRaises(LocalError):
            self.book.sync(NEXT, Broken())
        self.assertEqual(self.book.issue.code, "source_unavailable")
        self.assertNotIn("private", repr(self.book.issue))

    def test_new_parent_replaces_old_versions_and_blocks_stale_reader(self):
        third = replace(AFTER, version="v3", value=4100)
        self.book.sync(replace(NEXT, versions=1, chunks=1),
                       [Page(1, (replace(DOC, group="g2", parts=(third,)),))])
        self.assertEqual(self.pick().state, "stale")
        self.assertEqual(self.pick(PAST, revision=2).state, "missing")
        self.assertEqual(self.pick(revision=2).value, 4100)
        self.book.close()
        self.assertEqual(self.pick(revision=2).state, "stale")

    def test_invalid_pages_cursor_group_deleted_or_duplicate_parents_and_parts_are_refused(self):
        for manifest, pages in [
            (FIRST, [Page(1, (DOC,))]),
            (replace(NEXT, base=0), [Page(1, (DOC,))]),
            (replace(NEXT, changes=2), [Page(1, (DOC,))]),
            (replace(NEXT, chunks=3), [Page(1, (DOC,))]),
            (replace(NEXT, pages=2), [Page(1, (DOC,))]),
            (NEXT, [Page(2, (DOC,))]),
            (NEXT, [Page(1, removed=("unknown",))]),
            (NEXT, [Page(1, (DOC,), ("d1",))]),
            (NEXT, [Page(1, (replace(DOC, group="outside"),))]),
            (NEXT, [Page(1, (replace(DOC, parts=(AFTER, AFTER)),))]),
            (NEXT, [Page(1, (replace(DOC, parts=(BEFORE, replace(AFTER, until=NOW))),))]),
            (NEXT, [Page(1, (replace(DOC, parts=(BEFORE, replace(AFTER, value=True))),))]),
            (NEXT, [Page(1, (replace(DOC, parts=(BEFORE, replace(AFTER, value=9999))),))]),
            (replace(NEXT, base=None), [Page(1, (replace(DOC, parts=(BEFORE, replace(AFTER, value=5))),))]),
        ]:
            with self.subTest(manifest=manifest, pages=pages):
                with self.assertRaises(LocalError):
                    self.book.sync(manifest, pages)
                self.assertFalse(self.book.available)
                self.assertEqual(self.book.revision, 1)
        self.book.sync(replace(FIRST, revision=3), [Page(1, (DOC,))])
        self.assertEqual(self.pick(revision=3).value, 3000)

    def test_source_limit_does_not_hide_a_tied_counterexample(self):
        docs = tuple(Document("z" + str(i), "g1", (replace(AFTER, value=3000+i),)) for i in range(32))
        self.book.sync(Manifest(2, 1, 1, 32, 33, 34, 34), [Page(1, docs)])
        self.assertEqual(self.pick(revision=2).state, "too_many_sources")
        self.assertIsNone(self.pick(revision=2).value)
