"""Aggregate local benchmark results, preserving failed slots and initial verdicts."""

import json
import sys
from pathlib import Path

from redrag.sdk.planner_report import (
    compare_runs,
    confirmed_rows,
    execution_summary,
    write,
)


def summarize_run(folder):
    def read(mode, filename):
        return json.loads((folder / mode / filename).read_text("utf8"))

    rows = [json.loads(line) for line in (folder / "results.jsonl").read_text("utf8").splitlines()]
    if len({x["run"] for x in rows}) != len(rows):
        raise ValueError("duplicate_run")
    summary = {}
    baseline = read("metadata", "manifest.json")
    for mode in ("metadata", "offline", "local-openai"):
        manifest = read(mode, "manifest.json")
        if not all(
            manifest[k] == baseline[k]
            for k in ("revision", "policy", "versions", "slots", "max_attempts", "max_cases")
        ):
            raise ValueError("unmatched_scope")
        coverage = read(mode, "coverage.json")
        normal = [r for r in rows if r["mode"] == mode and r["stage"] == "normal"]
        cases = confirmed_rows(folder / mode) if coverage["generated"] else []
        if {c["name"] for c in cases} != {r["name"] for r in normal}:
            raise ValueError("incomplete_execution")
        stats = execution_summary(manifest, coverage, normal)
        stats.update(
            generated=len(cases),
            attempted=coverage["attempted"],
            generation_seconds=coverage["generation_seconds"],
            excluded=coverage["reasons"],
            preflight=coverage["preflight"],
            search_hits=sum(all(r["candidates"]) and bool(r["current"] and r["context"]) for r in normal),
            answer_hits=sum(r["answer_hit"] is True for r in normal),
            control_complete=sum(all(r["control"].values()) and bool(r["control"]) for r in normal),
            execution_seconds=round(sum(r["seconds"] for r in normal), 3),
            model_calls=sum(r["calls"] for r in normal),
        )
        stats["families"] = {}
        for f in ("F1", "F2"):
            selected = [r for r in normal if r["family"] == f]
            stats["families"][f] = {
                "targets": coverage["targets"][f],
                "executed": len(selected),
                "complete": sum(r["complete"] for r in selected),
                "gaps": [[r["name"], r["gaps"]] for r in selected if r["gaps"]],
            }
        summary[mode] = stats
    summary["retests"] = []
    for f in ("F1", "F2"):
        initial, defect, restored = [
            next(r for r in rows if r["stage"] == stage and r["family"] == f and r["mode"] == "offline")
            for stage in ("normal", "fixture", "restored")
        ]
        if len({x["plan_id"] for x in (initial, defect, restored)}) != 1:
            raise ValueError("plan_changed")
        summary["retests"].append(
            {
                "family": f,
                "name": initial["name"],
                "plan_id": initial["plan_id"],
                "verdicts": [r["verdict"] for r in (initial, defect, restored)],
                "defect_gaps": defect["gaps"],
                "stages": sorted({finding["stage"] for finding in defect["findings"]}),
                "comparison": compare_runs(defect, restored),
            }
        )
    return summary


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    data = summarize_run(folder)
    write(folder / "summary.json", data)
    print(json.dumps(data, indent=2))
