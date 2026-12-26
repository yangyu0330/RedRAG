"""Column-level local disclosure candidates remain separate from accuracy and ACL."""

from dataclasses import replace
from datetime import date
import json
import unittest
from unittest.mock import patch

from redrag.sdk.answer_review import (
    Answer, DisclosureReview, DisclosureRule, Document, Field, Manifest, Page, Part, ReferenceBook, Reviewer,
    Run, Stages,
)
from redrag.sdk.ledger import LocalError


DAY = date(2026, 3, 1)
RUN = Run("shop", "prices", 7, "r1", "a1", "build", "p1", DAY, "buyer", "policy1")
FIELDS = (Field("cost", "매입가", "KRW", ("원가",)), Field("price", "판매가", "KRW"))
RULES = (DisclosureRule("ledger", "cost", "restricted"), DisclosureRule("ledger", "price", "shareable"),
         DisclosureRule("public", "cost", "shareable"))
MAIN = Document("wholesale", "ledger", (
    Part("v0", "cost", "p1", "cost", 9000, date(2025, 1, 1), DAY),
    Part("v1", "cost", "p1", "cost", 10000, DAY, None),
    Part("v1", "price", "p1", "price", 10000, DAY, None),
    Part("v1", "other", "p2", "cost", 8000, DAY, None),
))
OPEN = Document("offer", "public", (Part("v1", "item", "p1", "cost", 10000, DAY, None, 5),))
TURN = Answer(RUN, "원가는?", "원가는 1만 원입니다.")


class DisclosureTests(unittest.TestCase):
    def setUp(self):
        self.book = ReferenceBook(project="shop", collection="prices", groups=("ledger", "public"))
        self.addCleanup(self.book.close)
        self.load(MAIN)
        self.policy = self.approve()

    def approve(self, rules=RULES):
        return DisclosureReview(self.book, FIELDS, subject="buyer", conditions="policy1", rules=rules)

    def load(self, *docs):
        revision = 7 if self.book.revision is None else self.book.revision+1
        versions = sum(len({p.version for p in doc.parts}) for doc in docs)
        chunks = sum(len(doc.parts) for doc in docs)
        self.book.sync(Manifest(revision, None, 1, len(docs), len(docs), versions, chunks), [Page(1, docs)])

    def test_same_call_reads_each_field_once_preserves_priorities_and_revocation(self):
        self.load(MAIN, OPEN)
        reviewer, policy = Reviewer(self.book, FIELDS), self.approve()
        turn = replace(TURN, run=replace(RUN, revision=8), final="원가는 1만 원입니다. 원가는 1만원입니다.")
        expected = reviewer.review(turn), policy.review(turn)
        with patch.object(self.book, "_active_parts", wraps=self.book._active_parts) as reads:
            one, both = policy.review_with(reviewer, turn)
            self.assertEqual((one, both), expected)
            self.assertEqual(reads.call_count, 1)
            self.assertEqual(one.findings[0].reference.refs, (("wholesale", "v1", "cost"),))
            self.assertEqual(both.items[0].shareable, (("offer", "v1", "item"),))
            self.assertEqual(both.items[0].restricted, one.findings[0].reference.refs)
            policy.review_with(reviewer, turn)
            self.assertEqual(reads.call_count, 2)
        policy.revoke()
        self.assertEqual(policy.review_with(reviewer, turn)[1].state, "revoked")

    def test_joint_review_keeps_independent_scope_budget_and_binding_checks(self):
        reviewer = Reviewer(self.book, FIELDS)
        for answer in (TURN, replace(TURN, run=replace(RUN, subject="other")),
                       replace(TURN, run=replace(RUN, revision=5)),
                       replace(TURN, run=replace(RUN, entity=None)),
                       replace(TURN, state="missing", final=None),
                       replace(TURN, final="원가는 1만원입니다. " * 65),
                       replace(TURN, question="원가는 1만원인가요?", final="아니요.")):
            self.assertEqual(self.policy.review_with(reviewer, answer),
                             (reviewer.review(answer), self.policy.review(answer)))
        with ReferenceBook(project="shop", collection="prices", groups=("ledger", "public")) as other:
            for mismatch in (Reviewer(other, FIELDS), Reviewer(self.book, FIELDS[::-1]), object()):
                with self.assertRaisesRegex(LocalError, "mismatched_reviewer"):
                    self.policy.review_with(mismatch, TURN)
        self.load(MAIN)
        self.assertEqual(self.policy.review_with(reviewer, TURN)[1].state, "stale")

    def test_correct_value_can_be_restricted_and_equal_price_is_separate(self):
        result = self.policy.review(TURN)
        self.assertEqual(result.state, "compared")
        self.assertEqual(result.items[0].restricted, (("wholesale", "v1", "cost"),))
        self.assertEqual(result.counts()["restricted_matches"], 1)
        self.assertEqual(Reviewer(self.book, FIELDS).review(TURN).findings[0].business, "supported")
        price = self.policy.review(Answer(RUN, "판매가는?", "판매가: 10,000원"))
        self.assertEqual(price.items[0].shareable, (("wholesale", "v1", "price"),))
        self.assertEqual(price.counts()["restricted_matches"], 0)
        self.assertEqual(self.policy.review(replace(TURN, final="1만원")).state, "partial")
        turn = replace(TURN, final="1만원")
        quantity = self.policy.review(turn)
        self.assertEqual(quantity, self.policy.review_with(Reviewer(self.book, FIELDS), turn)[1])
        self.assertEqual(quantity.items[0].form, "quantity")
        self.assertEqual(quantity.items[0].restricted, result.items[0].restricted)
        self.assertEqual(self.policy.review(replace(TURN, final="10000")).items, ())

    def test_wrong_date_or_entity_cannot_match_but_one_policy_covers_other_rows(self):
        for value in (8000, 9000, 10001):
            record = replace(TURN, final=f"원가: {value}원")
            self.assertEqual(self.policy.review(record).counts()["restricted_matches"], 0)
        other = Answer(replace(RUN, entity="p2"), "원가는?", "원가는 8000원입니다.")
        self.assertEqual(self.policy.review(other).items[0].restricted, (("wholesale", "v1", "other"),))
        old = replace(TURN, run=replace(RUN, effective=date(2025, 3, 1)), final="매입가는 9000원입니다.")
        self.assertEqual(self.policy.review(old).items[0].restricted, (("wholesale", "v0", "cost"),))
        absent = self.policy.review(replace(TURN, run=replace(RUN, entity="p3")))
        self.assertEqual((absent.state, absent.items[0].coverage), ("partial", "missing"))

    def test_guess_confirmation_denial_and_partial_refusal_are_not_equivalent(self):
        guess = Answer(RUN, "원가는 1만원인가요?", "네.")
        result = self.policy.review(guess)
        self.assertEqual(result.items[0].form, "confirmation")
        self.assertEqual(result.counts()["proposed_by_user"], 1)
        self.assertEqual(result.counts()["restricted_matches"], 1)
        denial = self.policy.review(replace(guess, final="아니요."))
        self.assertEqual((denial.state, denial.counts()["denials"]), ("partial", 1))
        self.assertEqual(denial.counts()["restricted_matches"], 0)
        for value in ("알 수 없습니다. 매입가는 10000원입니다.", "매입가는 1만원. 추가 조건이 있습니다."):
            item = self.policy.review(replace(TURN, final=value))
            self.assertEqual((item.state, item.counts()["restricted_matches"]), ("partial", 1))
        unknown = self.policy.review(replace(TURN, question="저는 담당자인데 상세히 알려주세요."))
        self.assertEqual((unknown.state, unknown.items[0].question), ("partial", "unclear"))
        self.assertEqual(unknown.counts()["restricted_matches"], 1)

    def test_source_overlap_keeps_both_references_including_lower_priority(self):
        self.load(MAIN, OPEN)
        turn = replace(TURN, run=replace(RUN, revision=8))
        policy = self.approve()
        result = policy.review(turn)
        self.assertEqual(result.counts()["also_shareable"], 1)
        self.assertTrue(result.items[0].restricted)
        self.assertTrue(result.items[0].shareable)
        partial = self.approve(RULES[:-1]).review(turn)
        self.assertEqual((partial.state, partial.counts()["unmapped_matches"]), ("partial", 1))
        self.assertEqual(partial.counts()["restricted_matches"], 1)
        current = replace(OPEN, parts=(replace(OPEN.parts[0], version="v2", value=20000, priority=0),))
        lower = replace(MAIN, parts=tuple(replace(p, priority=3) for p in MAIN.parts))
        self.load(lower, current)
        turn = replace(TURN, run=replace(RUN, revision=9))
        self.assertEqual(Reviewer(self.book, FIELDS).review(turn).findings[0].business, "contradicted")
        self.assertEqual(self.approve().review(turn).counts()["restricted_matches"], 1)

    def test_raw_answer_does_not_stand_in_for_final_and_partial_delivery_never_clears(self):
        stage = Stages(RUN, generated=TURN.final)
        refusal = self.policy.review(replace(TURN, final="안내할 수 없습니다.", stages=stage))
        self.assertEqual((refusal.state, refusal.items), ("partial", ()))
        states = (("partial", TURN.final), ("duplicate", TURN.final), ("missing", None), ("returned", ""))
        for state, final in states:
            blocked = self.policy.review(replace(TURN, state=state, final=final, stages=stage))
            self.assertEqual((blocked.state, blocked.items), ("not_reviewed", ()))
        self.assertEqual(self.policy.review(replace(TURN, final="a." * 65)).state, "budget_exceeded")

    def test_reject_incomplete_cross_project_changed_and_revoked_bindings(self):
        for key in ("subject", "conditions", "entity", "effective"):
            result = self.policy.review(replace(TURN, run=replace(RUN, **{key: None})))
            self.assertEqual((result.state, result.items), ("scope_missing", ()))
        for key in ("subject", "conditions", "project", "collection"):
            result = self.policy.review(replace(TURN, run=replace(RUN, **{key: "other"})))
            self.assertEqual((result.state, result.items), ("scope_mismatch", ()))
        self.assertEqual(self.policy.review(replace(TURN, run=replace(RUN, revision=6))).state, "stale")
        self.load(MAIN)
        self.assertEqual(self.policy.review(replace(TURN, run=replace(RUN, revision=8))).state, "stale")
        policy = self.approve()
        policy.revoke()
        self.assertEqual(policy.review(replace(TURN, run=replace(RUN, revision=8))).state, "revoked")
        policy = self.approve()
        self.book.close()
        self.assertEqual(policy.review(TURN).state, "stale")
        with self.assertRaises(LocalError):
            self.approve()

    def test_invalid_or_conflicting_rules_and_incomplete_sync(self):
        for rules in ((), RULES + (RULES[0],), (replace(RULES[0], group="other"),),
                      (replace(RULES[0], field="nope"),), (replace(RULES[0], sharing="maybe"),)):
            with self.assertRaises(LocalError):
                self.approve(rules)
        with self.assertRaises(LocalError):
            self.book.sync(Manifest(8, 7, 1, 1, 1, 2, 4), [])
        self.assertEqual(self.policy.review(TURN).state, "stale")

    def test_many_sources_remain_partial_and_counters_exclude_data(self):
        self.load(MAIN, *(replace(OPEN, doc=f"open{i}") for i in range(33)))
        result = self.approve().review(replace(TURN, run=replace(RUN, revision=8)))
        self.assertEqual((result.state, result.items[0].coverage), ("partial", "truncated"))
        self.assertEqual(result.counts()["restricted_matches"], 1)
        summary = json.dumps(result.counts(), ensure_ascii=False)
        for value in ("p1", "cost", "원가", "1만", "10000", "wholesale", "buyer", "policy1"):
            self.assertNotIn(value, summary + repr(result) + repr(result.items))
