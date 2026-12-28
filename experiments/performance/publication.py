"""Local preview cost for 64 policy cases sharing 60,000 application fragments.

Use PYTHONPATH to select an installed SDK. No network, model, or server is used.
"""

import argparse
import json
import secrets
import statistics
import tempfile
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric import ec

from redrag.sdk.linked_capture import Device
from redrag.sdk.suite import Case, Checkpoint, Suite
from redrag.sdk.suite_capture import Model, Principal
from redrag.sdk.suite_inventory import Source


def benchmark(repeat):
    calls = 0

    def read(item):
        nonlocal calls
        calls += 1
        return item["text"]

    def sources():
        for index in range(10000):
            for version in ("first", "second"):
                for chunk in ("a", "b", "c"):
                    row = {"text": f"Entry {index} {version} {chunk} marker-{index:05d}-{version}."}
                    yield Source.document(
                        row, doc=f"doc-{index}", version=version, group=version, chunk=chunk, text_of=read
                    )

    def unused(*_):
        raise AssertionError("unexpected execution")

    def case(index):
        return Case(
            f"case-{index}",
            "F2",
            "build",
            ("reader",),
            lambda alias: Principal(alias, "team", "session"),
            unused,
            "Which version applies?",
            (f"doc-{index}", "second"),
            (f"doc-{index}", "first"),
            f"marker-{index:05d}-second",
            f"marker-{index:05d}-first",
            Model("https://model.invalid/chat", "sample", "v1", {}),
            {"collection": 1},
            lambda: Checkpoint({"version": "fixed"}),
        )

    device = Device("f" * 32, secrets.token_bytes(32), ec.generate_private_key(ec.SECP256R1()))
    with tempfile.TemporaryDirectory() as root:
        client = Suite(SimpleNamespace(_device=device), sources(), [case(i) for i in range(64)], folder=root)
        previous = client.preview()
        assert previous["inventory"]["fragments"] == 60000 and len(previous["cases"]) == 64
        durations = []
        reads = []
        for _ in range(repeat):
            calls = 0
            start = perf_counter()
            result = client.preview()
            durations.append(round((perf_counter() - start) * 1000, 3))
            reads.append(calls)
            assert result == previous
        return {
            "cases": 64,
            "fragments": 60000,
            "calls": reads,
            "samples_ms": durations,
            "median_ms": statistics.median(durations),
        }


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = benchmark(args.repeat)
    print(result)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
