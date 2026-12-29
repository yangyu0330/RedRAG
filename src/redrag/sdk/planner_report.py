import csv
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .ledger import LocalError, identifier
from .suite_cases import load_cases
from .suite_inventory import require


def fingerprint(data):
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    ).hexdigest()


def assign(rows, reserved):
    names = set(reserved)
    for r in sorted(
        rows,
        key=lambda r: json.dumps(
            [r[x] for x in ("family", "normal", "focus", "accounts", "style")],
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    ):
        style = r.pop("style")
        h = fingerprint([r["family"], r["normal"], r["focus"], r["accounts"], style])
        alias = re.sub("[^a-zA-Z0-9]+", "_", r["normal"][0]).strip("_") or "doc"
        for length in range(12, 61, 4):
            size = 64 - 5 - len(style) - length
            if size < 1:
                break
            name = f"{r['family'].lower()}_{alias[:size]}_{style}_{h[:length]}"
            if name not in names:
                names.add(identifier(name))
                r["name"] = name
                break
        else:
            raise LocalError("duplicate_case")
        require("name" in r, "duplicate_case")


def write(path, data):
    with path.open("x", encoding="utf8") as f:
        if os.name == "posix":
            os.chmod(path, 0o600)
        if path.suffix == ".jsonl":
            for item in data:
                print(json.dumps(item, ensure_ascii=False), file=f)
        else:
            json.dump(data, f, ensure_ascii=False, indent=2)


def confirmed_rows(path):
    d = Path(path)
    rows = json.loads((d / "cases.json").read_text("utf8"))
    manifest = json.loads((d / "manifest.json").read_text("utf8"))
    expected = manifest.get("confirmed_cases", manifest["cases"])
    require(fingerprint(rows) == expected, "cases_changed")
    return rows


def execution_summary(manifest, coverage, records):
    """Count reviewed initial outcomes only. Retests must be compared separately.

    Promoted exploratory cases are validated and reported separately so they
    never fill missing required style slots in complete_targets.
    """
    names = manifest["names"]
    exp_names = manifest.get("exploratory_names", {})
    promoted_allowed = set(manifest.get("promoted", ())) & set(exp_names)
    expected = {fingerprint(t): t["family"] for t, _ in manifest["slots"]}
    expected_exp = {
        fingerprint(t): t["family"] for t in (manifest.get("exploratory_targets") or [])
    }
    required = Counter("F2" if s == "version_conflict" else "F1" for s in manifest["styles"])
    by_target = defaultdict(list)
    seen = set()
    runs = set()
    verdicts = Counter()
    promoted_verdicts = Counter()
    promoted_seen = set()
    promoted_violations = promoted_incomplete = 0
    for row in records:
        name = row["name"]
        require(name not in seen and name not in promoted_seen and row["run"] not in runs, "duplicate_or_unknown_result")
        is_promoted = name in promoted_allowed and name not in names
        if is_promoted:
            target = exp_names[name]
            expected_family = expected_exp.get(target, expected.get(target, row["family"]))
        elif name in names:
            target = names[name]
            expected_family = expected[target]
        else:
            raise LocalError("duplicate_or_unknown_result")
        require(
            row["family"] == expected_family
            and row["verdict"] in ("PASS", "FAIL", "INCONCLUSIVE")
            and type(row["complete"]) is bool
            and row["run"]
            and row["plan_id"],
            "invalid_result",
        )
        require(row["verdict"] != "PASS" or row["complete"], "invalid_result")
        runs.add(row["run"])
        if is_promoted:
            promoted_seen.add(name)
            promoted_verdicts[row["verdict"]] += 1
            if row["verdict"] == "FAIL":
                promoted_violations += 1
                if not row["complete"]:
                    promoted_incomplete += 1
        else:
            seen.add(name)
            verdicts[row["verdict"]] += 1
            by_target[target].append(row)
    complete = violations = incomplete_failures = 0
    for key, items in by_target.items():
        if len(items) == required[expected[key]] and all(
            r["complete"] and r["verdict"] in ("PASS", "FAIL") for r in items
        ):
            complete += 1
        failures = [r for r in items if r["verdict"] == "FAIL"]
        violations += bool(failures)
        incomplete_failures += any(not r["complete"] for r in failures)
    return {
        "targets": coverage["total"],
        "required_slots": coverage["required"],
        "executed": len(seen),
        "unexecuted": coverage["required"] - len(seen),
        "executed_targets": len(by_target),
        "complete_targets": complete,
        "violation_targets": violations,
        "incomplete_violation_targets": incomplete_failures,
        "verdicts": dict(verdicts),
        "promoted": {
            "executed": len(promoted_seen),
            "verdicts": dict(promoted_verdicts),
            "violations": promoted_violations,
            "incomplete_violations": promoted_incomplete,
        },
    }


def compare_runs(before, after):
    """Conservative local reconciliation. Never upgrade a held server verdict."""
    if (
        not before.get("plan_id")
        or before["plan_id"] != after.get("plan_id")
        or not before.get("run")
        or not after.get("run")
        or before["run"] == after["run"]
        or before["name"] != after["name"]
        or not before.get("build")
        or not after.get("build")
        or not before["complete"]
        or not after["complete"]
    ):
        return "held"
    if before["build"] == after["build"]:
        return "repeat"
    if (
        before["verdict"] == "FAIL"
        and after["verdict"] == "PASS"
        and after.get("comparison") == "not_observed"
    ):
        return "not_observed"
    return "held"


@dataclass
class PlanResult:
    cases: list
    attempts: list
    summary: dict
    manifest: dict
    exploratory: list = field(default_factory=list)

    def to_suite_rows(self):
        return json.loads(json.dumps(self.cases))

    def write_draft(self, path):
        d = Path(path)
        d.mkdir(mode=0o700, parents=True)
        write(d / "coverage.json", self.summary)
        write(d / "attempts.jsonl", self.attempts)
        write(d / "manifest.json", self.manifest)
        if self.cases:
            write(d / "draft.json", self.cases)
        if self.exploratory:
            write(d / "exploratory.json", self.exploratory)

    def finalize(self, path, *, suite_factory, csv_output=False, include_exploratory=()):
        return finalize(path, suite_factory, csv_output, include_exploratory=include_exploratory)


_EXPLORATORY_META = ("suite_eligible", "exploratory", "style")


def finalize(path, suite_factory, csv_output=False, include_exploratory=()):
    d = Path(path)

    def read(name):
        return json.loads((d / name).read_text("utf8"))

    manifest = read("manifest.json")
    include_exploratory = tuple(include_exploratory)
    if include_exploratory:
        require(len(set(include_exploratory)) == len(include_exploratory), "duplicate_case")
        require((d / "exploratory.json").is_file(), "empty_exploratory")
        exp_items = read("exploratory.json")
        require(fingerprint(exp_items) == manifest.get("exploratory"), "exploratory_changed")
        by_name = {item["name"]: item for item in exp_items}
        promoted_rows = []
        for name in include_exploratory:
            require(name in by_name, "unknown_exploratory")
            item = by_name[name]
            require(
                item.get("suite_eligible") is True
                and isinstance(item.get("normal_marker"), str)
                and item["normal_marker"]
                and isinstance(item.get("protected_marker"), str)
                and item["protected_marker"],
                "ineligible_exploratory",
            )
            promoted_rows.append({k: v for k, v in item.items() if k not in _EXPLORATORY_META})
        base_rows = read("draft.json") if (d / "draft.json").is_file() else []
        if base_rows:
            require(fingerprint(base_rows) == manifest["cases"], "draft_changed")
        rows = base_rows + promoted_rows
        require(0 < len(rows) <= 64, "invalid_suite")
        require(len({r["name"] for r in rows}) == len(rows), "duplicate_case")
    else:
        require((d / "draft.json").is_file(), "empty_plan")
        rows = read("draft.json")
        require(fingerprint(rows) == manifest["cases"], "draft_changed")
    suite = suite_factory(rows)
    suite.doctor()
    require(
        all(
            r["name"] in suite.cases
            and all(
                getattr(suite.cases[r["name"]], k) == (tuple(v) if isinstance(v, list) else v)
                for k, v in r.items()
            )
            for r in rows
        ),
        "invalid_suite",
    )
    if include_exploratory:
        manifest["promoted"] = list(include_exploratory)
        manifest["confirmed_cases"] = fingerprint(rows)
        manifest_path = d / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf8")
    else:
        require(fingerprint(rows) == manifest["cases"], "draft_changed")
    if csv_output:
        with (d / "cases.csv").open("x", encoding="utf-8", newline="") as f:
            for i, row in enumerate(rows):
                item = {**row, "accounts": ";".join(row["accounts"])}
                for k in ("normal", "focus"):
                    item[k + "_doc"], item[k + "_version"] = item.pop(k)
                if not i:
                    writer = csv.DictWriter(f, list(item))
                    writer.writeheader()
                writer.writerow(item)
        for c, r in zip(
            load_cases(
                d / "cases.csv",
                build="check",
                identify=None,
                ask=None,
                model=None,
                settings={"check": 1},
                read_state=None,
            ),
            rows,
            strict=True,
        ):
            require(all(getattr(c, k) == (tuple(v) if isinstance(v, list) else v) for k, v in r.items()))
    write(d / "cases.json", rows)
    return suite
