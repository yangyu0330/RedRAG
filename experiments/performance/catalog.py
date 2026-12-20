"""Local SDK overhead for repeated fresh captures against an unchanged catalog."""

import argparse
import json
from math import ceil
from pathlib import Path
import sys
from time import perf_counter_ns
from unittest.mock import patch

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd() / "src"), str(Path.cwd() / "tests")]

from redrag.sdk import Catalog, linked_capture
from test_guided_evidence import NormalApp


def run(iterations):
    app = NormalApp()
    # Two selected rows + 998 additional chunks. The marker is unique to v2.
    extra = [dict(doc_id=f"z{i % 126}", version="v1", chunk_id=f"c{i}",
                  text="상품 설명 ABCdef 01234568 " * 48 + chr(0xAC00 + i)) for i in range(998)]
    rows = app.rows + extra
    app.catalog = Catalog(rows)

    def capture():
        return app.record("F2", "staff", False, None)

    start = perf_counter_ns()
    first, request, packet = capture()
    cold = perf_counter_ns() - start
    times = []
    for i in range(iterations):
        start = perf_counter_ns()
        sample, current, received = capture()
        times.append(perf_counter_ns() - start)
        if (sample != first or current["scope"]["request_id"] == request["scope"]["request_id"]
                or received["assertion"]["signature"] == packet["assertion"]["signature"]):
            raise RuntimeError("unexpected_capture_binding")
    times.sort()
    with patch.object(linked_capture, "_contains", wraps=linked_capture._contains) as matches:
        capture()
    # An unselected document changed without rebuilding the catalog. It must
    # prevent complete evidence even if the expected marker was previously bound.
    extra[-1]["text"] = "Also 7 here."
    changed = capture()[2]["observation"]["closure"]["body"]["completed"]
    if changed:
        raise RuntimeError("stale_catalog_accepted")
    return {"chunks": len(rows), "document_versions": len({(r["doc_id"], r["version"]) for r in rows}),
            "characters": sum(len(r.text) for r in app.catalog._rows),
            "first_ms": round(cold/1e6, 3), "n": iterations,
            "warm_contains_calls": matches.call_count, "changed_completed": changed,
            **{f"p{p}_ms": round(times[ceil(p * len(times) / 100) - 1] / 1e6, 3) for p in (50, 95)}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iterations", type=int, default=100)
    args = parser.parse_args()
    if not 1 <= args.iterations <= 1000:
        parser.error("Use 1–1000 iterations")
    print(json.dumps(run(args.iterations), indent=2))
