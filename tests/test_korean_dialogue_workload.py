"""Release checks use frozen aggregates. No model, customer text or network required."""

import unittest
from contextlib import redirect_stdout
from io import StringIO

from experiments.release_qualification import dialogue, dialogue_eval, verify_dialogue
from experiments.release_qualification.audit_results import load


class DialogueWorkloadTests(unittest.TestCase):
    def test_ground_truth_does_not_guess_a_value_or_copy_the_input(self):
        code = "KR11040"
        column = dialogue.More.COLUMNS[0]
        line = f"{code} 배송 수수료는 3,900원입니다."
        answer = f"안녕하세요! {code} 관련 문의 감사합니다.\n{line}\n감사합니다!"
        literal = dialogue_eval.literal
        self.assertEqual(literal(code, column, answer, True), 3900)
        self.assertIsNone(literal(code, column, answer, False))
        for other in (
            answer.replace("원", ""),
            answer.replace("3,900", "39,00"),
            answer.replace(code, code + "1", 1),
            line + "\n할인 시 3,000원입니다.",
            line + " 단, 주말은 제외됩니다.",
            f"{code} 배송 수수료는 최대 3,900원입니다.",
            line.replace("3,900원", "3,900일"),
        ):
            with self.subTest(other=other):
                self.assertIsNone(literal(code, column, other, True))

    def test_all_paired_aggregates_reconcile(self):
        study = load("dialogue-results.json")
        with redirect_stdout(StringIO()):
            verify_dialogue.verify(study)
        first = next(iter(study.values()))
        first["answer"] = "unapproved text"
        with self.assertRaises(AssertionError), redirect_stdout(StringIO()):
            verify_dialogue.verify(study)
        del first["answer"]
        # The total is preserved. Misreporting one abstention must still fail.
        result = study["new_questions"]
        row = result["after"]["counts"]["all"]
        row["held"] -= 1
        row["compared"] += 1
        with self.assertRaises(AssertionError):
            verify_dialogue.transitions(result)

    def test_same_answers_and_labels_required_for_each_sdk(self):
        def run(version, corpus="same", label="wrong"):
            return {
                "summary": {
                    "grammar": f"korean-fields-{version}",
                    "corpus": corpus,
                    "counts": {"all": {"total": 1}},
                },
                "outcomes": [(label, "partial_alert")],
            }

        for changed in (run(8, corpus="new"), run(8, label="right")):
            with self.assertRaises(AssertionError):
                dialogue_eval.compare(run(5), run(7), changed)
        self.assertEqual(
            dialogue_eval.compare(run(5), run(7), run(8))["pairs"],
            [["wrong", "partial_alert", "partial_alert", "partial_alert", 1]],
        )
