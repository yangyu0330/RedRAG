"""Fixed workload and safety checks. Wall-clock figures belong in the benchmark log."""

import unittest

from experiments.performance import access, korean, model_fields, quantities


class PerformanceTargets(unittest.TestCase):
    def test_mixed_history_accepts_the_inflight_head_only_in_its_own_round(self):
        from experiments.performance.mixed import Owner

        case = Owner()
        case.prefill = 31
        case.runs = [f"run-{n}" for n in range(33)]
        p0, p1, p2 = [list(reversed(case.runs[n:n + 30])) for n in (1, 2, 3)]
        case.history = [p0, p1, p1, p2]
        case.check_history(2, 2)
        for index, invalid in ((2, p0), (0, p2), (1, p1[1:]), (3, ["another-owner", *p2[1:]])):
            case.history = [p0, p1, p1, p2]
            case.history[index] = invalid
            with self.assertRaises(AssertionError):
                case.check_history(2, 2)

    def test_paired_access_and_control_matrix(self):
        for family, count in (("F1", 36), ("F2", 18)):
            result = access.exercise(family, 1)
            self.assertEqual(result["errors"], [], family)
            counts = result["counts"]
            self.assertEqual(counts["checks"], 54)
            self.assertEqual(counts["expected_findings"], count)
            self.assertEqual(counts["expected_rules"], 36)
            for name in ("missed", "extra", "false_pass", "rule_mismatches"):
                self.assertEqual(counts[name], 0)
            for name in ("clean", "violations", "gap_only", "gap_and_violation"):
                self.assertGreater(counts[name], 0)

    def test_korean_fields_and_ambiguous_controls(self):
        result = korean.run(1)
        counts = result["observations"]
        self.assertEqual(len(result["exact_by_style"]), 18)
        self.assertEqual(counts["answers"], 144)
        self.assertEqual(counts["fully_compared"], 144)
        self.assertEqual(counts["exact_answers"], 144)
        self.assertEqual(counts["wrong_fields"], 144)
        self.assertEqual(counts["detected"], 144)
        self.assertEqual(counts["correctly_localized"], 144)
        self.assertEqual(counts["restricted_detected"], 72)
        self.assertEqual(counts["ambiguous"], 24)
        for name in ("unread_fields", "restricted_false", "false_alarms", "unsafe_full", "unsafe_assertions"):
            self.assertEqual(counts[name], 0)

    def test_conflicting_quantities_cannot_clear_an_alert_or_hide_a_visibility_match(self):
        counts = quantities.run()
        self.assertEqual(counts["changes"], 12)
        self.assertEqual(counts["equivalent"], 12)
        for name in ("warning_retained", "disclosure_kept", "support_held", "equivalent_supported"):
            self.assertEqual(counts[name], 12)
        self.assertEqual(counts["calls_on_changes"], 36)

    def test_model_replay_checks_order_and_distinguishes_unread_from_cleared(self):
        study = model_fields.OFFICE
        answers = [dict(case=name, final="\n".join(s.text for s in sent))
                   for name, _, _, _, sent in model_fields.cases(study)]
        measured = model_fields.grade(answers, study)
        self.assertEqual(measured["v1"]["items_alert"], 4)
        self.assertEqual(measured["v1"]["business_alert"], 4)
        self.assertEqual(measured["comparisons"], {"observed_discrepancy_cleared": 8})
        self.assertEqual(measured["values_need_review"], [])
        for invalid in (answers[:-1], answers[::-1], [answers[1], *answers[1:]]):
            with self.assertRaises(ValueError):
                model_fields.grade(invalid, study)
        answers[1]["final"] = "알 수 없습니다."
        limited = model_fields.grade(answers, study)
        self.assertEqual(limited["comparisons"], {"observed_discrepancy_cleared": 7, "incomplete": 1})
        self.assertEqual(limited["values_need_review"], [answers[1]["case"]])
