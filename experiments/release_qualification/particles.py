"""A post-hoc control for Korean grammatical particles in the original question templates."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from . import field_qualification as base
from . import prompt_controls, unit_review
from .field_qualification import present, prompt_for, rows

__all__ = ["present", "prompt_for", "rows"]
FORMAT = "question-particles-1"
MAX_TOKENS = 28


def corrected(kind, n):
    query = base.question(kind, n)
    label = base.inputs(kind, n)[1]
    if (ord(label[-1]) - ord("가")) % 28 == 0 or n % 4 == 3:
        return query
    before, after = (("는", "은"), ("를", "을"), ("가", "이"))[n % 4]
    assert query.count(label + before) == 1
    return query.replace(label + before, label + after)


def cases():
    return [row for row in prompt_controls.selected() if row[0] in ("vectors", "sqlite") and row[2] % 4 != 3]


def question(kind, n):
    result = corrected(kind, n)
    assert result != base.question(kind, n)
    return result


def contract():
    grid = [(k, b, n, prompt_for(k, n, t), question(k, n)) for k, b, n, _, t, _ in cases()]
    spec = [FORMAT, base.contract(), base.MODE, 0, MAX_TOKENS, False, grid]
    return hashlib.sha256(json.dumps(spec, ensure_ascii=False).encode()).hexdigest()


def grade(path, original, repeat):
    old = {key[:3]: r for key, r in unit_review.records(original, base)}
    initial = base.replies(repeat)
    definition = prompt_controls.Controls("repeat").contract()
    assert all(row["contract"] == definition for row in initial)
    prompt_controls.score(initial, old)
    repeated = {tuple(r["case"]): r for r in initial}
    changed = base.replies(path)
    digest = contract()
    assert all(r["contract"] == digest and r["finish"] == "stop" for r in changed)
    affected = [r for r in old if base.question(r[0], r[2]) != corrected(r[0], r[2])]
    sample = cases()

    def paired(rows):
        return prompt_controls.score([rows[row[:3]] for row in sample], old, sample=sample)

    return {
        "format": FORMAT,
        "manifest": digest,
        "affected": len(affected),
        "held_affected": sum(old[k]["answer"].strip().isdigit() for k in affected),
        "additional_calls": len(sample),
        "tokens": sum(r["tokens"] for r in changed),
        "corpus": hashlib.sha256(path.read_bytes()).hexdigest(),
        "repeated_corpus": hashlib.sha256(repeat.read_bytes()).hexdigest(),
        "original": paired(old),
        "repeat": paired(repeated),
        "corrected": prompt_controls.score(changed, old, sample=sample),
    }


def main():
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["generate", "grade"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--original", type=Path)
    parser.add_argument("--repeat", type=Path)
    parser.add_argument("--upstream", type=Path, default=Path.home() / "Desktop" / "RedRAG-apps")
    args = parser.parse_args()
    if args.action == "grade":
        if not args.original or not args.repeat:
            parser.error("both --original and --repeat are required")
        print(json.dumps(grade(args.path, args.original, args.repeat), sort_keys=True, indent=2))
        return
    base.generate(args.path, args.upstream, len(cases()), workload=sys.modules[__name__])


if __name__ == "__main__":
    main()
