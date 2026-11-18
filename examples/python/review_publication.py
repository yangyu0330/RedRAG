"""Evaluate offline F4 evidence with a predeclared plan and separate verifier key."""

import argparse
import json
from pathlib import Path

from redrag.core.f4_review import review_f4


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError
    return values


def _invalid_constant(_constant):
    raise ValueError


def _file(path: Path) -> dict:
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid_constant)
    if type(value) is not dict:
        raise ValueError
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description="Review archived F4 evidence")
    parser.add_argument("--policy", required=True, type=Path)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--key-file", required=True, type=Path)
    args = parser.parse_args()
    try:
        with args.key_file.open("rb") as stream:
            key = stream.read(33)
        result = review_f4(_file(args.policy), plan=_file(args.plan), envelope=_file(args.evidence), key=key)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        parser.error("Invalid local F4 input or verifier key")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "scope_satisfied" else 1


if __name__ == "__main__":
    raise SystemExit(main())
