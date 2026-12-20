from dataclasses import replace
from datetime import date
from io import StringIO
import unittest

from redrag.sdk.answer_review import Manifest, ReferenceBook, SyncIssue, Table
from redrag.sdk.ledger import LocalError


MAP = Table("문서", "버전", "분류", "품목", "시작", "종료", "계속",
            (("price", "가격"), ("limit", "기한")), "우선순위")
HEADER = "문서,버전,분류,품목,시작,종료,가격,기한,우선순위,기타\n"
LINE = "a,v1,sales,sku,2025-01-01,2026-01-01,5000,14,0,ignored\n"
LINE2 = "a,v2,sales,sku,2026-01-01,계속,3200,7,0,ignored\n"
LINE3 = "b,v1,sales,sku2,2025-01-01,계속,3500,7,0,ignored\n"


class TableTests(unittest.TestCase):
    def setUp(self):
        self.book = ReferenceBook(project="demo", collection="rules", groups=("sales",))
        self.addCleanup(self.book.close)

    def test_one_field_map_multiple_versions_and_pages(self):
        source = StringIO(HEADER + LINE + LINE2 + LINE3)
        self.book.sync(Manifest(1, None, 2, 2, 2, 3, 6), MAP.csv_pages(source, size=1))
        current = self.book.lookup(entity="sku", effective=date(2026, 1, 1), revision=1, field="price")
        self.assertEqual(current.value, 3200)
        self.assertEqual(current.refs, (("a", "v2", "price"),))
        self.assertEqual(current.groups, ("sales",))
        self.assertEqual(self.book.lookup(entity="sku", effective=date(2025, 2, 1),
                                          revision=1, field="limit").value, 14)

    def test_ambiguous_unordered_or_malformed_exports_are_inactive(self):
        for raw in (
            HEADER + LINE + LINE3 + LINE2,
            HEADER + LINE + LINE2 + LINE2,
            HEADER.replace("문서", "버전") + LINE + LINE2 + LINE3,
            HEADER + LINE + LINE2.replace("계속", "") + LINE3,
            HEADER + LINE + LINE2.replace("3200", "-500") + LINE3,
            HEADER + LINE + LINE2.replace("3200", "3.2") + LINE3,
            HEADER + LINE + LINE2.replace("3200", "3,200") + LINE3,
            HEADER + LINE + LINE2.replace("2026-01-01", "2026-13-01") + LINE3,
            HEADER + LINE + LINE2.replace("sales", "different") + LINE3,
        ):
            with self.assertRaisesRegex(LocalError, "^reference_sync_failed$"):
                self.book.sync(Manifest(1, None, 1, 2, 2, 3, 6), MAP.csv_pages(StringIO(raw)))
            self.assertFalse(self.book.available)

    def test_implicit_mapping_choices_refused(self):
        for change in (dict(columns=(("x", "기한"), ("x", "가격"))),
                       dict(columns=(("x", "기한"), ("y", "기한"))), dict(open_end="2030-01-01")):
            with self.assertRaises(LocalError):
                replace(MAP, **change)
        with self.assertRaises(LocalError):
            self.book.sync(Manifest(1, None, 1, 0, 0, 0, 0), MAP.csv_pages(StringIO("other\n")))

    def test_diagnostic_code_and_stream_position_exclude_bad_values(self):
        meta = Manifest(1, None, 2, 2, 2, 3, 6)
        for raw, code, page in (
            (HEADER + LINE + LINE2 + LINE3.replace("3500", "private"), "noncanonical_export_value", 2),
            (HEADER + LINE + LINE2.replace("2026-01-01", "private"), "invalid_export_date", 1),
            (HEADER + LINE + LINE2.replace("3200", "3,200"), "wrong_column_count", 1),
            (HEADER + LINE + LINE2, "incomplete_export", 2),
            (HEADER + LINE + LINE2 + LINE3 + LINE3, "duplicate_source", 2),
        ):
            with self.assertRaises(LocalError):
                self.book.sync(meta, MAP.csv_pages(StringIO(raw), size=1))
            self.assertEqual(self.book.issue, SyncIssue(code, page))
            self.assertNotIn("private", repr(self.book.issue))
        self.book.sync(meta, MAP.csv_pages(StringIO(HEADER + LINE + LINE2 + LINE3), size=1))
        self.assertIsNone(self.book.issue)
