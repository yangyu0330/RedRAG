"""Read-only candidate selection for an explicitly trusted local collection."""

from dataclasses import replace
from datetime import date
import unittest

from redrag.sdk.answer_review import Answer, Excerpt, FAQIndex
from redrag.sdk.ledger import LocalError
from test_answer_review import RUN


TURN = Answer(RUN, "반품 기간은 얼마인가요?", "교환은 5000원입니다.")
HIT = Excerpt(("source1", "v2", "c2"), "sku", "반품기간은 구매 후 14일입니다.")
OTHER = Excerpt(("source2", "v3", "c1"), "sku", "교환은 5000원입니다.")


class FAQTests(unittest.TestCase):
    def test_lookup_uses_question_without_wrong_reply_terms(self):
        with FAQIndex(run=RUN, passages=(HIT, OTHER), expected_count=2) as book:
            before = book.search(TURN)
            changed = book.search(replace(TURN, final="반품 기한은 7일입니다."))
            self.assertEqual(before, changed)
            self.assertEqual(before.passages[0].ref, HIT.ref)
            self.assertFalse(before.more)
            self.assertEqual(before.selection, "search_subset")
            self.assertEqual(book.entire_snapshot(TURN).passages, (HIT, OTHER))
            self.assertEqual(book.entire_snapshot(TURN).selection, "all_supplied")
            self.assertEqual(book.search(replace(TURN, question="등록금은?")).passages, ())
        with self.assertRaises(LocalError):
            book.search(TURN)

    def test_mixed_duplicate_or_partial_source_rejected(self):
        for rows in ((HIT,), (HIT, HIT), (HIT, OTHER, OTHER),
                     (HIT, replace(OTHER, entity="different")), (HIT, replace(OTHER, text="X"))):
            with self.assertRaisesRegex(LocalError, "^faq_snapshot_unavailable$"):
                FAQIndex(run=RUN, passages=rows, expected_count=2)
        with self.assertRaises(LocalError):
            FAQIndex(run=replace(RUN, effective=None), passages=(HIT,), expected_count=1)

    def test_cross_scope_not_reused(self):
        with FAQIndex(run=RUN, passages=(HIT,), expected_count=1) as book:
            other_run = replace(RUN, request="other")
            item = book.search(replace(TURN, run=other_run))
            self.assertEqual(item.run, other_run)
            for change in (dict(project="other"), dict(collection="other"), dict(subject="other"),
                           dict(entity="other"), dict(conditions="other"), dict(effective=date(2024, 1, 1)),
                           dict(revision=2)):
                with self.assertRaises(LocalError):
                    book.search(replace(TURN, run=replace(RUN, **change)))
        with (FAQIndex(run=replace(RUN, subject=None), passages=(HIT,), expected_count=1) as single,
              self.assertRaises(LocalError)):
            single.search(replace(TURN, run=replace(other_run, subject=None)))

    def test_different_sources_with_same_text_not_merged_or_invented(self):
        rows = tuple(replace(HIT, ref=("doc"+str(i), "v1", "c1")) for i in range(7))
        with FAQIndex(run=RUN, passages=rows, expected_count=7) as book:
            hits = book.search(TURN)
            self.assertEqual(hits.passages, rows[:5])
            self.assertTrue(hits.more)
            self.assertEqual(hits.selection, "top_k")
            with self.assertRaises(LocalError):
                book.entire_snapshot(TURN)
            with self.assertRaises(LocalError):
                book.search(TURN, limit=6)
            with self.assertRaises(LocalError):
                book.search(replace(TURN, question="왜?"))
