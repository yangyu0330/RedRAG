"""Accounting for predefined independent sample units, not model performance."""

from dataclasses import replace
from math import comb
import unittest

from experiments.answer_review.audit_size import first_size_90, missed_upper_95
from experiments.answer_review.release_metrics import Outcome, Unit, assess


def report(*rows):
    return assess([r.unit for r in rows], rows)


def record(i, gold=(), flags=(), status="complete"):
    return Outcome(Unit("app-" + str(i % 3), "f" + str(i), str(i)),
                   None if gold is None else frozenset(gold), frozenset(flags), status)


class ReleaseMetricsTests(unittest.TestCase):
    def test_finite_zero_miss_limit_and_minimal_audit_size_by_enumeration(self):
        for total in range(30):
            limits = []
            for n in range(total+1):
                limit = missed_upper_95(total, n, misses=0, unresolved=0)
                limits.append(limit)
                # Enumerate the chance that the entire missed set lies outside the sample.
                expected = max(k for k in range(total+1) if 20 * comb(total-n, k) > comb(total, k))
                self.assertEqual(limit, expected)
            for hits in (1, 9, 18, 99, 1000):
                self.assertEqual(first_size_90(total, hits), next(i for i, v in enumerate(limits) if 9*v <= hits))
        for misses, unresolved in ((1, 0), (0, 1), (0, False)):
            with self.assertRaises(ValueError):
                missed_upper_95(100, 10, misses=misses, unresolved=unresolved)
        with self.assertRaises(ValueError):
            missed_upper_95(10, 11, misses=0, unresolved=0)
        with self.assertRaises(ValueError):
            first_size_90(100, 0)

    def test_partial_credits_do_not_hide_wrong_reason_or_missed_claim(self):
        result = report(record(1, ["fee", "days"], ["fee"], "partial"),
                        record(2, ["fee"], ["days"]),
                        record(3, ["fee"], ["fee", "days"]),
                        record(4, [], []))["overall"]
        self.assertEqual(result["answer_precision"]["estimate"], 1/3)
        self.assertEqual(result["answer_recall"]["estimate"], 1/3)
        self.assertEqual(result["issues"], {"tp": 2, "fp": 2, "fn": 2})
        self.assertEqual(result["false_alert_answers_per_1000"], 500.)
        self.assertEqual(result["incomplete"]["estimate"], .25)

    def test_missing_and_dependent_units_are_invalid(self):
        a = record(1)
        for plan, results in [
            ([a.unit], []), ([], [a]), ([a.unit], [a, a]), ([a.unit, a.unit], [a]),
            ([a.unit, replace(record(2).unit, family=a.unit.family)], []),
            ([a.unit], [replace(a, status="held", alerts=frozenset(["fee"]))]),
            ([a.unit], [replace(a, status="invalid")]),
        ]:
            with self.assertRaises(ValueError):
                assess(plan, results)

    def test_unknown_gold_blocks_and_zero_denominators_are_not_perfect(self):
        result = report(record(1, None, ["fee"]), record(2, [], [], "not_run"))
        self.assertIn("unresolved_gold", result["metric_blockers"])
        self.assertIsNone(result["overall"]["answer_precision"]["estimate"])
        self.assertIsNone(result["overall"]["answer_recall"]["estimate"])
        self.assertEqual(result["overall"]["incomplete"]["count"], 1)
        self.assertIn("incomplete_upper_bound", assess([], [])["metric_blockers"])

    def test_nonexecution_and_holds_are_missed_errors(self):
        result = report(*(record(i, ["fee"], ["fee"] if i < 80 else [],
                                 "complete" if i < 80 else "held" if i < 90 else "not_run")
                          for i in range(100)))
        self.assertEqual(result["overall"]["answer_recall"]["estimate"], .8)
        self.assertEqual(result["overall"]["issues"]["fn"], 20)
        self.assertIn("incomplete_upper_bound", result["metric_blockers"])
        self.assertIn("fewer_than_1000_answers", result["metric_blockers"])

    def test_extremely_rare_or_concentrated_errors_do_not_qualify(self):
        rare = report(*(record(i, ["fee"], ["fee"]) if i < 10 else record(i) for i in range(1000)))
        self.assertLess(rare["overall"]["answer_precision"]["lower"], .95)
        self.assertIn("precision_lower_bound", rare["metric_blockers"])
        uneven = report(*(record(i) if i % 3 == 1 else record(i, ["fee"], ["fee"]) for i in range(1000)))
        self.assertEqual(uneven["overall"]["blockers"], [])
        self.assertIn("app_metric_failed", uneven["metric_blockers"])

    def test_even_passing_numeric_conditions_cannot_release_a_product(self):
        result = report(*(record(i, ["fee"], ["fee"]) if i < 300 else record(i) for i in range(1200)))
        self.assertEqual(result["metric_blockers"], [])
        self.assertIn("requires_independent", result["scope"])
        self.assertNotIn("approved", result)
