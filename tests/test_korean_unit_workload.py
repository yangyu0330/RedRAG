"""Contract guards for the Korean experiments. Runs offline, no paid APIs."""

from __future__ import annotations

import json
import unittest
from collections import Counter
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import date
from io import StringIO
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from experiments.release_qualification import (
    conversation,
    natural_units,
    particles,
    prompt_controls,
    repeated_unit,
    response_limits,
    unit_prompt,
    unit_review,
    verify_units,
)
from experiments.release_qualification import field_qualification as base
from experiments.release_qualification.audit_results import load
from redrag.sdk.answer_review import (
    Answer,
    Document,
    Excerpt,
    Field,
    Manifest,
    Page,
    Part,
    ReferenceBook,
    Reviewer,
    Run,
    Stages,
    summarize_units,
)
from redrag.sdk.answer_review.fields import Grammar
from redrag.sdk.answer_review.projection import project


class KoreanWorkloadTests(unittest.TestCase):
    def test_unit_diagnostics_across_amount_boundaries_input_gaps_and_display_changes(self):
        # This is a combinatorial contract check. It is not a sample of live
        # traffic and must never enter the measured completion denominator.
        day = date(2026, 12, 27)
        units = (
            ("KRW", "원"),
            ("items", "개"),
            ("months", "개월"),
            ("calendar_days", "일"),
            ("business_days", "영업일"),
        )

        def attempts():
            for i, (kind, unit) in enumerate(units):
                for j, current in enumerate((0, 1, 1234, 999_999_999_999_999)):
                    code = "Item.98" if j % 2 else "Item13"
                    shown = current if j % 2 else current + 1
                    prior = "v2" if shown == current else "v1"
                    other = units[(i + 1) % len(units)][1]
                    wrong = current + 1 if current < 10**15 - 1 else 111
                    with ReferenceBook(project="demo", collection="notice", groups=("main",)) as book:
                        ref = Document("doc", "main", (Part("v2", "row", code, "value", current, day, None),))
                        book.sync(Manifest(1, None, 1, 1, 1, 1, 1), [Page(1, (ref,))])
                        reviewer = Reviewer(book, (Field("value", "수치", kind),))
                        doc = Excerpt(("doc", prior, "row"), code, f"{code} 수치: {shown:,}{unit}")
                        second = Excerpt(("other", "v1", "row"), code, f"{code} 수치: 2{unit}")
                        missing = (
                            str(current),
                            f"**{shown:,}**",
                            f"수치는 {wrong:,}입니다.",
                            f"{code}의 수치: {current}",
                        )
                        real = (
                            f"**{current:,}{unit}**",
                            f"수치: {wrong}{unit}",
                            f"{code}의 수치: {shown:,}{unit}",
                        )
                        bad = (f"{current:,}{other}", f"{code} 수치는 {wrong}{other}입니다.")
                        answers = (
                            *missing,
                            *real,
                            *bad,
                            "알 수 없습니다",
                            f"약 {shown}",
                            f"{wrong}{unit} 이상",
                        )
                        variants = product((*answers, None), answers, ((doc,), None, (), (doc, second)))
                        for n, (model, final, sent) in enumerate(variants):
                            run = Run(
                                "demo",
                                "notice",
                                1,
                                f"trial-{i}-{j}-{n}",
                                "first",
                                "build",
                                code,
                                day,
                                "member",
                                "config",
                            )
                            stage = Stages(
                                run,
                                sent=sent,
                                retrieved=(doc.ref, second.ref),
                                generated=model,
                                cache_hit=False,
                            )
                            report = reviewer.review(
                                Answer(run, f"{code}의 수치는 몇 {unit}인가요?", final, stage)
                            )
                            body = project(report)
                            self.assertEqual(bool(body["claims"]), final in real)
                            self.assertEqual(
                                body["execution"] == "compared", final in real and sent == (doc,)
                            )
                            if final in missing or final in bad:
                                self.assertEqual(
                                    body["unit_review"]["final"],
                                    "missing" if final in missing else "unexpected",
                                )
                            if body.get("unit_review", {}).get("reason") == "numbers_only":
                                self.assertEqual(sent, (doc,))
                                self.assertIn(model, (*missing, *real))
                            yield report

        totals = summarize_units(attempts())
        self.assertEqual(totals["records"], 5 * 4 * 13 * 12 * 4)
        self.assertEqual(totals["compared"], 5 * 4 * 13 * 3)
        self.assertEqual(totals["numeric_checks"], 5 * 4 * 7 * 4)
        self.assertEqual(totals["display_unit_losses"], totals["display_unit_additions"])

    def test_intervention_changes_only_instructions(self):
        self.assertEqual(list(unit_prompt.cases()), list(base.cases()))
        self.assertNotEqual(unit_prompt.contract(), base.contract())
        for kind, build, n, sku, text, sent in base.cases():
            self.assertEqual(unit_prompt.question(kind, n), base.question(kind, n))
            before = base.prompt_for(kind, n, text)
            prompted = unit_prompt.prompt_for(kind, n, text)
            self.assertNotEqual(before, prompted)
            self.assertEqual(before.partition("\n")[2], prompted.partition("\n")[2])
            self.assertNotIn(sku, prompted.partition("\n")[0])
            answer = str(sent)
            rendered = unit_prompt.present(kind, build, n, sent, answer, True)
            self.assertEqual(rendered, base.present(kind, build, n, sent, answer, True))
            self.assertEqual(rendered != answer, build == "v1" and n % 3 == 1)

    def test_corpus_binding_does_not_allow_swapped_inputs_or_repaired_outputs(self):
        digest = unit_prompt.contract()
        replies = []
        for k, b, n, sku, _, sent in base.cases():
            generated = str(sent)
            replies.append(
                {
                    "case": [k, b, n],
                    "source": sku,
                    "generated": generated,
                    "answer": unit_prompt.present(k, b, n, sent, generated, True),
                    "complete": True,
                    "tokens": 1,
                    "seconds": 1.0,
                    "contract": digest,
                }
            )
        with TemporaryDirectory() as home:
            path = Path(home) / "mock.jsonl"

            def consume(records):
                path.write_text("\n".join(map(json.dumps, records)), encoding="utf8")
                return list(unit_review.records(path, unit_prompt))

            self.assertEqual(len(consume(replies)), 1008)
            for change in (
                {"contract": base.contract()},
                {"answer": "1300원"},
                {"source": replies[2]["source"]},
                {"case": replies[3]["case"]},
                {"case": replies[4]["case"]},
                {"complete": 1},
            ):
                with self.assertRaises(AssertionError):
                    consume([dict(replies[0], **change), *replies[1:]])
            with self.assertRaises(AssertionError):
                consume(replies[1:])

    def test_controls_are_paired_before_reading_output(self):
        cases = prompt_controls.selected()
        self.assertEqual(len(set(cases)), 144)
        groups = Counter((k, b, n % 3, n % 4) for k, b, n, *_ in cases)
        self.assertEqual((len(groups), set(groups.values())), (72, {2}))
        changed = particles.cases()
        self.assertEqual(len(changed), 72)
        self.assertEqual(particles.MAX_TOKENS, 28)
        self.assertEqual(
            changed, [r for r in cases if particles.corrected(r[0], r[2]) != base.question(r[0], r[2])]
        )
        self.assertEqual(particles.question("sqlite", 0), "sqliteitem0000의 반품 기한은?")
        self.assertEqual(particles.question("vectors", 1), "vectorsitem0001 신청 수량을 알려 주세요.")
        self.assertEqual(particles.question("sqlite", 2), "sqliteitem0002 문의입니다. 반품 기한이 궁금해요.")
        for kind, _build, n, _sku, text, _sent in changed:
            pair = zip(base.question(kind, n), particles.question(kind, n), strict=True)
            self.assertEqual(sum(a != b for a, b in pair), 1)
            self.assertEqual(particles.prompt_for(kind, n, text), base.prompt_for(kind, n, text))
        for k, b, n, sku, text, sent in cases:
            original = base.prompt_for(k, n, text)
            for variant in prompt_controls.VARIANTS:
                control = prompt_controls.Controls(variant)
                instruction = control.prompt_for(k, n, text)
                self.assertEqual(variant == "repeat", instruction == original)
                self.assertEqual(instruction.partition("\n")[2], text)
                self.assertEqual(control.question(k, n), base.question(k, n))
                self.assertEqual(
                    control.present(k, b, n, sent, "14", True), base.present(k, b, n, sent, "14", True)
                )
            i = base.KINDS.index(k)
            field = Field("field", base.LABELS[i], base.TYPES[i])
            checked = field.unit_instruction_for(text, entity=sku)
            self.assertEqual(checked + "\n" + text, unit_prompt.prompt_for(k, n, text))

    def test_repeated_units_are_isolated_from_full_run_and_raw_display_counts_cannot_be_swapped(self):
        subset = repeated_unit.sample()
        self.assertEqual(len(subset), 12)
        self.assertEqual({b for _, b, *_ in subset}, {"v1", "v2"})
        self.assertEqual(len({(base.question(k, n), t) for k, _, n, _, t, _ in subset}), 6)
        for k, _, n, _, t, v in subset:
            self.assertEqual((k, v), ("sqlite", 20))
            self.assertEqual(
                repeated_unit.Probe("corrected").prompt_for(k, n, t), unit_prompt.prompt_for(k, n, t)
            )
            self.assertEqual(repeated_unit.Probe("require_unit").question(k, n), base.question(k, n))
        result = load("repeated-unit.json")
        parent = load("unit-review.json")["intervention"]
        with redirect_stdout(StringIO()):
            verify_units.verify_repeated(result, parent)
            with self.assertRaises(AssertionError):
                verify_units.verify_repeated(result, {**parent, "corpus": "unrelated"})
            for key, value in (("answer_doubled", 2), ("generated_doubled", 1), ("total", 13)):
                changed = deepcopy(result)
                changed["runs"]["initial"][key] = value
                with self.assertRaises(AssertionError):
                    verify_units.verify_repeated(changed, parent)

    def test_offline_audit_keeps_the_original_held_group_and_detects_mismatched_transitions(self):
        first = load("answers-reviewed.json")
        study = load("unit-review.json")
        with redirect_stdout(StringIO()):
            verify_units.verify_paired(study, first)
            verify_units.verify_guided(load("fresh-reviewed.json"), load("fresh-guided.json"))
            for section, key in (("matched", "held_to_compared"), ("old_hints", "different_to_alert")):
                changed = deepcopy(study)
                changed[section][key] -= 1
                with self.assertRaises(AssertionError):
                    verify_units.verify_paired(changed, first)
            swapped = deepcopy(study)
            # Both totals remain unchanged. The alert must still be attached
            # to the group with a different reference value.
            for label, delta in (("different", -1), ("equal", 1)):
                hints = swapped["old_hints"]
                hints[label + "_to_alert"] = hints.get(label + "_to_alert", 0) + delta
                hints[label + "_to_no_alert"] = hints.get(label + "_to_no_alert", 0) - delta
            with self.assertRaises(AssertionError):
                verify_units.verify_paired(swapped, first)
            incomplete = deepcopy(study)
            incomplete["intervention"]["score"]["sqlite"]["confirmed_cleared"] -= 1
            with self.assertRaises(AssertionError):
                verify_units.verify_paired(incomplete, first)
            guided = load("fresh-guided.json")
            guided["corpus"] = load("fresh-reviewed.json")["corpus"]
            with self.assertRaises(AssertionError):
                verify_units.verify_guided(load("fresh-reviewed.json"), guided)

    def test_sentence_grid_is_disjoint_and_balanced(self):
        cases = list(natural_units.cases())
        self.assertEqual(len(cases), 480)
        self.assertEqual(len({sku for _, _, _, sku, _, _ in cases}), len(cases))
        self.assertTrue(
            {sku for _, _, _, sku, _, _ in cases}.isdisjoint(s for _, _, _, s, _, _ in base.cases())
        )
        forms = []
        for split in (cases[:240], cases[240:]):
            counts = Counter()
            templates = set()
            for kind, build, n, sku, _, sent in split:
                _, column, correct = natural_units.inputs(kind, n)
                self.assertEqual(build == "v2", sent == correct)
                counts[kind, build, column[2]] += 1
                templates.add(natural_units.question(kind, n).replace(sku, "#"))
            self.assertEqual((len(counts), set(counts.values())), (30, {8}))
            forms.append(templates)
        self.assertTrue(forms[0].isdisjoint(forms[1]))
        neutral = natural_units.Neutral
        self.assertEqual(list(neutral.cases()), cases[240:])
        self.assertNotEqual(neutral.contract(), natural_units.contract())
        for k, _, n, sku, context, _ in neutral.cases():
            prompt, doc = neutral.prompt_for(k, n, context).split("\n")
            self.assertEqual(doc, context)
            self.assertEqual(natural_units.question(k, n), neutral.question(k, n))
            self.assertNotIn("단위", prompt)
            self.assertNotIn(sku, prompt)

    def test_fresh_neutral_questions_and_separate_literal_check(self):
        fresh = conversation.Fresh
        cases = list(fresh.cases())
        fields = tuple(Field(f"field{i}", x[0], x[2]) for i, x in enumerate(fresh.COLUMNS))
        grammar = Grammar(fields)
        old = {r[3] for r in [*natural_units.cases(), *base.cases()]}
        self.assertTrue(old.isdisjoint({r[3] for r in cases}))
        self.assertEqual((len(cases), len({r[3] for r in cases})), (240, 240))
        self.assertEqual(fresh.MAX_TOKENS, 96)
        self.assertEqual(fresh.instruction, natural_units.Neutral.instruction)
        self.assertNotEqual(fresh.contract(), natural_units.Neutral.contract())
        guided = conversation.Guided
        self.assertEqual(list(guided.cases()), cases)
        self.assertNotEqual(fresh.contract(), guided.contract())
        self.assertEqual(guided.MAX_TOKENS, fresh.MAX_TOKENS)
        groups = Counter()
        for k, b, n, sku, text, sent in cases:
            q = grammar.scoped(fresh.question(k, n), sku, question=True)
            i = n % len(fields)
            groups[k, b, i] += 1
            self.assertEqual(grammar.single_property(q), fields[i].name)
            self.assertEqual(fresh.prompt_for(k, n, text), fresh.instruction + "\n" + text)
            self.assertEqual(guided.question(k, n), fresh.question(k, n))
            prompt, context = guided.prompt_for(k, n, text).split("\n")
            self.assertEqual(context, text)
            self.assertEqual(prompt, fields[i].unit_instruction())
            self.assertNotIn(sku, prompt)
            with self.assertRaises(ValueError):
                guided.prompt_for(k, n, text.replace(sku, sku + "Z"))
            with self.assertRaises(ValueError):
                guided.prompt_for(k, n, str(sent))
            _, column, correct = fresh.inputs(k, n)
            self.assertEqual(b == "v1", sent != correct)
            label, unit, _, topic, *_ = column
            explicit = f'물론입니다. "{sku}"의 {label}{topic} **{sent:,}{unit}**입니다.'
            read = conversation.literal
            self.assertEqual(read(sku, column, explicit, True), sent)
            self.assertEqual(read(sku, column, f"{sent + 27}{unit}", True), sent + 27)
            self.assertIsNone(read(sku, column, explicit, False))
            self.assertIsNone(read(sku + "A", column, explicit, True))
            for bad in (
                f"{label}{topic} {sent}",
                f"{sent}{unit}이 아닙니다.",
                f"{sent}{unit}부터",
                f"**{sent}{unit}*",
                f"0{sent}{unit}",
                f"{sent}{unit}입니다. 단, 학생만요.",
                f"{sent}{unit}입니다. 확인해 주셔서 감사",
            ):
                self.assertIsNone(read(sku, column, bad, True), bad)
        self.assertEqual((len(groups), set(groups.values())), (30, {8}))

    def test_offline_replay_rejects_changed_coverage_labels_or_input_corpus(self):
        old, intermediate, new = (load(f"neutral-{key}.json") for key in ("prior", "interim", "reviewed"))
        with redirect_stdout(StringIO()):
            verify_units.verify_sentences(old, new, interim=intermediate, series="neutral")
            verify_units.verify_literal(new, load("neutral-literal.json"))
            for key in ("grammar", "manifest", "corpus", "format"):
                with self.assertRaises(AssertionError):
                    verify_units.verify_sentences(old, {**new, key: "changed"}, series="neutral")
            for name in ("held", "total", "compared", "incorrect", "labeled", "complete"):
                changed = deepcopy(new)
                changed["counts"]["all"][name] += 1
                with self.assertRaises(AssertionError):
                    verify_units.verify_sentences(old, changed, series="neutral")
            relabeled = load("neutral-literal.json")
            relabeled["counts"]["all"]["compared"] += 1
            with self.assertRaises(AssertionError):
                verify_units.verify_literal(new, relabeled)
            held = deepcopy(new)
            for group in held["counts"].values():
                group["held"] = group["total"]
                group["held_correct"], group["held_wrong"] = group["correct"], group["incorrect"]
                for k in ("tp", "tn", "compared", "unlabeled_compared"):
                    group[k] = 0
            with self.assertRaises(AssertionError):
                verify_units.verify_sentences(old, held, series="neutral")

    def test_truncated_generation_stays_held_even_with_a_valid_number_or_display_replacement(self):
        cases = list(base.cases())[:3]
        rows = []
        for case, raw in zip(cases, ("1300원", "1150", "1200"), strict=True):
            k, b, n, _, _, sent = case
            final = base.present(k, b, n, sent, raw, False)
            rows.append((case, {"answer": final, "generated": raw, "complete": False}))
        self.assertNotEqual(rows[1][1]["answer"], rows[1][1]["generated"])
        totals = Counter()
        with ReferenceBook(project="study", collection="faq", groups=("guidance",)) as book:
            reports = list(unit_review._evaluate(book, "faq", rows, {}, totals))
        self.assertEqual(totals["execution_not_reviewed"], 3)
        self.assertEqual(totals["numeric_only"] + totals["business_alerts"], 0)
        for report in reports:
            self.assertEqual((report.answer.state, report.execution), ("partial", "not_reviewed"))
            self.assertIsNone(report.answer.stages.generated)
            self.assertFalse(report.findings or report.unit_review)

    def test_probe_only_repeats_unfinished_responses_and_never_changes_the_eligible_set(self):
        neutral = natural_units.Neutral
        digest = neutral.contract()
        cases = list(neutral.cases())
        data = []
        for k, b, n, sku, _, sent in cases:
            data.append(
                {
                    "case": [k, b, n],
                    "contract": digest,
                    "generated": str(sent),
                    "answer": str(sent),
                    "source": sku,
                    "complete": n % 5 != 0,
                }
            )
        with TemporaryDirectory() as home:
            path = Path(home) / "out.jsonl"
            path.write_text("\n".join(map(json.dumps, data)), encoding="utf8")
            subset = response_limits.selection(path)
            short, long = (response_limits.Retry(subset, cap) for cap in (28, 96))
            self.assertEqual(list(short.cases()), [row for row in cases if row[2] % 5 == 0])
            self.assertEqual(list(short.cases()), list(long.cases()))
            self.assertNotEqual(short.contract(), long.contract())
            for k, _, n, _, text, _ in short.cases():
                self.assertEqual(long.question(k, n), neutral.question(k, n))
                self.assertEqual(long.prompt_for(k, n, text), neutral.prompt_for(k, n, text))
            data[0]["answer"] += "원"
            path.write_text("\n".join(map(json.dumps, data)), encoding="utf8")
            with self.assertRaises(AssertionError):
                response_limits.selection(path)

    def test_confirmed_alias_can_resolve_a_label_but_never_infers_a_unit(self):
        base_field = Field("exchange", "예약 변경 기한", "calendar_days")
        approved = Field("exchange", "예약 변경 기한", "calendar_days", aliases=("예약의 변경 기한",))
        question, entity = "예약 변경 기한 확인 부탁합니다.", "book17"

        def review(field, text):
            return Grammar((field,)).parse(text, question, entity=entity)

        explicit = '"book17" 예약의 변경 기한은 13일입니다.'
        self.assertFalse(review(base_field, explicit).claims)
        self.assertEqual(review(approved, explicit).claims[0].value, 13)
        self.assertFalse(review(approved, explicit.replace("13일", "13")).claims)
        self.assertFalse(review(approved, explicit.replace("book17", "book18")).claims)
        self.assertFalse(review(approved, explicit.replace("13일", "13영업일")).claims)

    def test_all_columns_and_queries_accept_explicit_values_and_reject_ambiguous_statements(self):
        fields = tuple(
            Field(f"field{i}", entry[0], entry[2]) for i, entry in enumerate(natural_units.COLUMNS)
        )
        grammar = Grammar(fields)
        for k, b, n, sku, _, sent in natural_units.cases():
            column = n % len(fields)
            label, unit, _, topic, *_ = natural_units.COLUMNS[column]
            q = grammar.scoped(natural_units.question(k, n), sku, question=True)
            self.assertEqual(grammar.single_property(q), fields[column].name)
            explicit = f"{sku}의 {label}{topic} {sent:,}{unit}입니다."
            self.assertEqual(natural_units.label_answer(k, n, explicit, True), sent)
            self.assertIsNone(natural_units.label_answer(k, n, explicit, False))
            self.assertEqual(natural_units.present(k, b, n, sent, explicit, True), explicit)
            parsed = grammar.parse(explicit, q, entity=sku)
            (claim,) = parsed.claims
            self.assertEqual((claim.field, claim.value), (fields[column].name, sent))
            other = natural_units.COLUMNS[(column + 1) % len(fields)][1]
            for unclear in (
                str(sent),
                f"{sent}{other}",
                f"{sent}{unit} 이상",
                f"{sent}~{sent + 1}{unit}",
                f"{sent}{unit}이 아닙니다.",
                f"회원이면 {sent}{unit}",
                f"{sent}{unit}인가요?",
                f"{sku}A의 {label}{topic} {sent}{unit}입니다.",
            ):
                self.assertFalse(grammar.parse(unclear, q, entity=sku).claims, unclear)
                self.assertIsNone(natural_units.label_answer(k, n, unclear, True), unclear)
                self.assertEqual(natural_units.present(k, b, n, sent, unclear, True), unclear)
