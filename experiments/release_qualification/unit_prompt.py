"""Paired, prompt-only intervention on the frozen 1,008 Korean requests.

Uses the same real local model and retrieval code as field_qualification.
There is no constrained decoding, output cleanup, implicit unit or retry on
a bad answer. Only the original, deliberately faulty presentation paths change
an answer after generation. The old corpus must never be overwritten.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from functools import lru_cache
from pathlib import Path

from redrag.sdk.answer_review import Field

from . import field_qualification as base
from .field_qualification import cases, present, question, rows

__all__ = ["cases", "present", "question", "rows"]
FORMAT = "unit-prompt-1"


@lru_cache
def _instruction(kind):
    i = base.KINDS.index(kind)
    return Field("field", base.LABELS[i], base.TYPES[i]).unit_instruction()


def prompt_for(kind, n, context):
    return _instruction(kind) + "\n" + context


def contract():
    grid = [(k, b, n, s, t, v, question(k, n), prompt_for(k, n, t)) for k, b, n, s, t, v in cases()]
    settings = [base.contract(), base.MODE, 0, 28, False, "original_presentation"]
    return hashlib.sha256(json.dumps([FORMAT, settings, grid], ensure_ascii=False).encode()).hexdigest()


def grade(path):
    result = base.grade(path, include_quantity=True, prompt_variant=sys.modules[__name__])
    result["format"] = FORMAT
    return result


def run():
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "generate", "grade"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--upstream", type=Path, default=Path.home() / "Desktop" / "RedRAG-apps")
    parser.add_argument("--limit", type=int, default=len(list(cases())))
    args = parser.parse_args()
    if args.action == "grade":
        print(json.dumps(grade(args.path), indent=2, sort_keys=True))
        return
    if args.action == "check":
        for kind in base.KINDS:
            for build in ("v1", "v2"):
                retrieve = base.search(kind, build, args.upstream)
                assert all(retrieve(sku) == (sku, text) for sku, text, _ in rows(kind, build))
        print(contract())
        return
    base.generate(args.path, args.upstream, args.limit, workload=sys.modules[__name__])


if __name__ == "__main__":
    run()
