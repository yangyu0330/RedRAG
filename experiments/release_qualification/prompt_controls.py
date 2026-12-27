"""Paired controls for diagnosing unit omissions, sampled by input metadata.

Within each retrieval path, build, question form and old fault group select
two cases without reading either output. The unit of analysis is the raw model
response. These additional calls are never included in the 1,008 final answers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from . import field_qualification as base
from . import unit_prompt, unit_review

FORMAT = "unit-controls-1"
VARIANTS = ("repeat", "no_comma_rule", "require_unit")


def selected():
    cells = defaultdict(list)
    for case in base.cases():
        kind, build, n, *_ = case
        cells[kind, build, n % 4, n % 3].append(case)
    assert len(cells) == 72 and all(len(rows) == 14 for rows in cells.values())

    def key(case):
        return hashlib.sha256(json.dumps([FORMAT, *case[:3]]).encode()).digest()

    return sorted([case for rows in cells.values() for case in sorted(rows, key=key)[:2]])


class Controls:
    cases = staticmethod(selected)
    rows = staticmethod(base.rows)
    question = staticmethod(base.question)
    present = staticmethod(base.present)

    def __init__(self, variant):
        if variant not in VARIANTS:
            raise ValueError("unknown variant")
        self.variant = variant

    def prompt_for(self, kind, n, context):
        instruction, _, content = base.prompt_for(kind, n, context).partition("\n")
        assert content == context
        if self.variant == "no_comma_rule":
            suffix = " 숫자에 쉼표를 쓰지 마세요."
            assert instruction.endswith(suffix)
            instruction = instruction.removesuffix(suffix)
        elif self.variant == "require_unit":
            unit = base.inputs(kind, n)[2]
            instruction += f' 맨 끝에 한글 단위 "{unit}"까지 꼭 쓰세요.'
        return instruction + "\n" + content

    def contract(self):
        grid = [(k, b, n, self.prompt_for(k, n, t)) for k, b, n, s, t, v in self.cases()]
        spec = [FORMAT, self.variant, base.contract(), base.MODE, 0, 28, False, grid]
        return hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()


def score(rows, original, *, sample=None):
    totals, per_route = Counter(), defaultdict(Counter)
    sample = selected() if sample is None else sample
    assert len(rows) == len(sample)
    for case, item in zip(sample, rows, strict=True):
        k, b, n, sku, _, sent = case
        assert item["case"] == [k, b, n] and item["source"] == sku and type(item["complete"]) is bool
        raw = item["generated"]
        assert item["answer"] == base.present(k, b, n, sent, raw, item["complete"])
        prior = original[k, b, n]["generated"]
        _, label, unit, _ = base.inputs(k, n)
        shape = unit_review.shape(raw, label, unit)
        old = unit_review.shape(prior, label, unit)
        counts = Counter(["total", shape])
        counts["complete"] = int(item["complete"])
        counts["same_text"] = int(raw == prior)
        counts["bare_to_unit"] = int(old == "bare" and shape in ("field", "quantity"))
        counts["unit_to_bare"] = int(old in ("field", "quantity") and shape == "bare")
        if shape != "other":
            number = re.search(r"[0-9][0-9,]*", raw)[0]
            counts["comma"] = int("," in number)
            counts["number_changed"] = int(int(number.replace(",", "")) != sent)
        totals.update(counts)
        per_route[k].update(counts)
    return {"total": dict(totals), "routes": {k: dict(v) for k, v in per_route.items()}}


def grade(prefix, original, intervention):
    old = {case[:3]: row for case, row in unit_review.records(original, base)}
    new = {case[:3]: row for case, row in unit_review.records(intervention, unit_prompt)}
    shots = {}
    for key, records in (("original", old), ("new", new)):
        shots[key] = score([records[case[:3]] for case in selected()], old)
    for variant in VARIANTS:
        path = Path(f"{prefix}-{variant}.jsonl")
        rows = base.replies(path)
        contract = Controls(variant).contract()
        assert all(row["contract"] == contract for row in rows)
        shots[variant] = {
            **score(rows, old),
            "manifest": contract,
            "tokens": sum(row["tokens"] for row in rows),
            "corpus": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    return {
        "format": FORMAT,
        "unique_requests": len(selected()),
        "additional_calls": 3 * len(selected()),
        "raw_outputs": shots,
    }


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["generate", "grade"])
    parser.add_argument("prefix", type=Path)
    parser.add_argument("--original", type=Path)
    parser.add_argument("--intervention", type=Path)
    parser.add_argument("--upstream", type=Path, default=Path.home() / "Desktop" / "RedRAG-apps")
    args = parser.parse_args()
    if args.action == "grade":
        if not args.original or not args.intervention:
            parser.error("both --original and --intervention are required")
        print(json.dumps(grade(args.prefix, args.original, args.intervention), sort_keys=True, indent=2))
        return
    for variant in VARIANTS:
        print("raw comparison", variant, flush=True)
        base.generate(
            Path(f"{args.prefix}-{variant}.jsonl"), args.upstream, len(selected()), workload=Controls(variant)
        )


if __name__ == "__main__":
    main()
