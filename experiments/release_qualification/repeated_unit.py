"""Post-hoc check of the one input family with a repeated unit. No rescoring."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from . import field_qualification as base
from . import particles, prompt_controls, unit_prompt, unit_review

FORMAT = "repeated-unit-1"
VARIANTS = ("repeat", "corrected", "require_unit")


def sample():
    # Freeze all questions that used this value in a return-policy document,
    # including the questions on which the first new prompt worked.
    return [c for c in base.cases() if c[0] == "sqlite" and c[-1] == 20]


class Probe:
    cases = staticmethod(sample)
    present = staticmethod(base.present)
    rows = staticmethod(base.rows)
    MAX_TOKENS = 28

    def __init__(self, variant):
        if variant not in VARIANTS:
            raise ValueError("unknown variant")
        self.variant = variant
        self.question = particles.corrected if variant == "corrected" else base.question
        self.prompt_for = (
            prompt_controls.Controls(variant).prompt_for
            if variant == "require_unit"
            else unit_prompt.prompt_for
        )

    def contract(self):
        items = [
            (k, b, n, self.question(k, n), self.prompt_for(k, n, t)) for k, b, n, _, t, _ in self.cases()
        ]
        spec = [FORMAT, self.variant, unit_prompt.contract(), base.MODE, 0, self.MAX_TOKENS, False, items]
        return hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()


def grade(prefix, original):
    initial = {key[:3]: r for key, r in unit_review.records(original, unit_prompt)}
    cases = sample()
    requests = {(base.question(k, n), t) for k, _, n, _, t, _ in cases}
    assert len(cases) == 12 and len(requests) == 6
    result = {
        "format": FORMAT,
        "parent": hashlib.sha256(original.read_bytes()).hexdigest(),
        "unique_inputs": len(requests),
        "additional_calls": len(cases) * len(VARIANTS),
        "runs": {},
    }
    for name in ("initial", *VARIANTS):
        if name == "initial":
            data = [initial[case[:3]] for case in cases]
            metadata = {}
        else:
            path = Path(f"{prefix}-{name}.jsonl")
            data = base.replies(path)
            digest = Probe(name).contract()
            assert all(r["contract"] == digest and r["finish"] == "stop" for r in data)
            metadata = {"manifest": digest, "corpus": hashlib.sha256(path.read_bytes()).hexdigest()}
        totals = prompt_controls.score(data, initial, sample=cases)["total"]
        assert totals["complete"] == len(cases)
        counts = Counter()
        for (k, b, n, _, _, sent), row in zip(cases, data, strict=True):
            _, label, unit, _ = base.inputs(k, n)
            expected = str(sent) + unit
            for side in ("generated", "answer"):
                text = row[side].strip()
                if text == expected + unit:
                    counts[side + "_doubled"] += 1
                if text in (expected, f"{label}: {expected}"):
                    counts[side + "_matches_source"] += 1
            if initial[k, b, n]["generated"].strip() == expected + unit:
                counts["initially_doubled"] += 1
                if row["generated"].strip() in (expected, f"{label}: {expected}"):
                    counts["now_exact"] += 1
        result["runs"][name] = {**metadata, **totals, **counts}
    return result


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["generate", "grade"])
    parser.add_argument("prefix", type=Path)
    parser.add_argument("--original", type=Path)
    args = parser.parse_args()
    if args.action == "grade":
        if not args.original:
            parser.error("--original must point to the full intervention file")
        print(json.dumps(grade(args.prefix, args.original), sort_keys=True, indent=2))
        return
    for variant in VARIANTS:
        path = Path(f"{args.prefix}-{variant}.jsonl")
        base.generate(path, None, len(sample()), workload=Probe(variant))


if __name__ == "__main__":
    main()
