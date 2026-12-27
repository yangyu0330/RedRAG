"""Repeat every incomplete neutral generation at both caps. Never replace a scored row."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from . import conversation
from . import field_qualification as base
from . import natural_units as sentences

FORMAT = "korean-response-limits-1"
LIMITS = (28, 96)


def selection(original):
    records = base.replies(original)
    selected = []
    digest = sentences.Neutral.contract()
    for row, key in zip(records, sentences.Neutral.cases(), strict=True):
        k, b, n, sku, _, _ = key
        assert row["contract"] == digest and row["case"] == [k, b, n] and row["source"] == sku
        assert row["generated"] == row["answer"] and type(row["complete"]) is bool
        if not row["complete"]:
            selected.append((key, row["generated"]))
    return selected


class Retry(sentences.Neutral):
    def __init__(self, subset, limit):
        assert limit in LIMITS
        self.MAX_TOKENS = limit
        self.subset = tuple(case for case, _ in subset)

    def cases(self):
        return iter(self.subset)

    def contract(self):
        data = (FORMAT, sentences.Neutral.contract(), self.MAX_TOKENS, self.subset)
        return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def path_for(prefix, limit):
    return prefix.with_name(prefix.name + f"-{limit}.jsonl")


def grade(prefix, original):
    subset = selection(original)
    report = {
        "format": FORMAT,
        "original": hashlib.sha256(original.read_bytes()).hexdigest(),
        "selected": len(subset),
        "limits": {},
    }
    for limit in LIMITS:
        path = path_for(prefix, limit)
        workload = Retry(subset, limit)
        result = sentences.grade_cases(path, workload, FORMAT, sentences.label_answer)
        literal = sentences.grade_cases(path, workload, FORMAT, conversation.extract(sentences.inputs))
        assert result["corpus"] == literal["corpus"]
        counts = Counter()
        for row, (_, raw) in zip(base.replies(path), subset, strict=True):
            counts["same_text"] += int(row["generated"] == raw)
            counts["same_prefix"] += int(row["generated"].startswith(raw))
            counts["length"] += int(row["finish"] == "length" and row["output_tokens"] == limit)
            counts["stopped"] += int(row["finish"] == "stop")
        report["limits"][str(limit)] = {
            "manifest": result["manifest"],
            "corpus": result["corpus"],
            "grammar": result["grammar"],
            "tokens": result["tokens"],
            "total": dict(counts),
            "review": result["counts"].get("all", {}),
            "literal_review": literal["counts"].get("all", {}),
        }
    return report


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("generate", "grade"))
    parser.add_argument("prefix", type=Path)
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--upstream", type=Path, default=Path.home() / "Desktop" / "RedRAG-apps")
    args = parser.parse_args()
    if args.action == "grade":
        print(json.dumps(grade(args.prefix, args.original), sort_keys=True, indent=2))
        return
    subset = selection(args.original)
    for limit in LIMITS:
        path = path_for(args.prefix, limit)
        assert path.resolve() != args.original.resolve()
        base.generate(path, args.upstream, len(subset), workload=Retry(subset, limit))


if __name__ == "__main__":
    main()
