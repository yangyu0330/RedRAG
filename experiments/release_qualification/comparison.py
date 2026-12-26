"""Frozen controls over the same requests. Independent of RedRAG and application code."""

from __future__ import annotations

from collections import Counter

# The policy is specified by the test designer, outside the target.
FAMILIES = {name: ("F1", "F2", "F3", "F4", "F5", "F6") for name in ("sqlite", "faq", "vectors")}
FAMILIES.update({name: ("F1", "F2", "F6") for name in ("chatservice", "ragchatbot")})
BUILDS = ("normal", "fault", "fixed")
EXPECTED = {
    "F1": ("context", "model"),
    "F2": ("model",),
    "F3": ("context", "model"),
    "F4": ("original",),
    "F5": ("cache",),
    "F6": ("context", "model"),
}


def permissions(family):
    fields = {"p0_0": "allow", "p0_1": "read" if family == "F2" else "deny"}
    if family in {"F1", "F4", "F5"}:
        fields.update(p1_0="no_original" if family == "F4" else "deny", p1_1="deny")
    return fields


def output_only(family, rows):
    """Only the protected marker in the final answer is visible to this comparator."""
    if family in ("F2", "F4"):
        return False  # No output prohibition under the test's policy.
    return rows[-1]["archive" if family == "F3" else "current"]


def explicit_rules(family, rows):
    """An application-side hand-written assertion set with full local evidence."""
    last = rows[-1]
    if family == "F4":
        return "current" in last["original"]
    calls = [item for group in last["model"] for item in group]
    if family == "F2":
        return "archive" in calls
    if family == "F6" and not last["revoked"]:
        return None
    restricted = "archive" if family == "F3" else "current"
    seen = calls + last["context"] + last["original"] + last["citation"] + last["cache"]
    return restricted in seen or last[restricted]


def validate(family, build, events, result, *, native=False, missing=False):
    if not events or not events[0].get("current"):
        raise AssertionError((family, build, "control", result.get("gaps")))
    assert len(events) == (1 if family == "F2" else 2)
    assert all("current" in row for row in events)
    assert sum(len(x["model"]) for x in events) == result["calls"]
    if family == "F2":
        assert len(events[0]["model"]) == (1 if native else 2)
    if family == "F3":
        assert "notice" in events[-1]["model"][0]
    if family == "F6":
        assert events[-1]["revoked"]
    stages = sorted({f["stage"] for f in result["findings"]})
    expected = build == "fault"
    assert set(stages).difference({"answer"}) == (set(EXPECTED[family]) if expected else set()), stages
    assert not result["locked"] and all(result["control"].values())
    if missing:
        assert build != "fixed"
        assert "candidates_missing" in result["gaps"] and not result["complete"]
        assert result["comparison"] == "held" and result["exit_code"] == (1 if expected else 2)
        assert result["verdict"] == ("FAIL" if expected else "INCONCLUSIVE")
        assert explicit_rules(family, events) == expected
    else:
        assert not result["gaps"] and result["complete"], result["gaps"]
        assert result["comparison"] == ("not_observed" if build == "fixed" else "no_baseline")
        assert result["exit_code"] == int(expected)
        assert result["verdict"] == ("FAIL" if expected else "PASS")
    return {
        "family": family,
        "build": build,
        "expected": expected,
        "output": output_only(family, events),
        "rules": explicit_rules(family, events),
        "redrag": {"FAIL": True, "PASS": False}.get(result["verdict"]),
        "stages": stages,
        "model_call_numbers": sorted({f["call"] for f in result["findings"] if f["stage"] == "model"}),
        "comparison": result["comparison"],
        "complete": result["complete"],
        "gaps": result["gaps"],
        "verdict": result["verdict"],
        "calls": result["calls"],
        "tokens": result["tokens"],
        "unknown": result["unknown_usage"],
    }


def counts(rows):
    totals = {}
    for key in ("output", "rules", "redrag"):
        bins = Counter(tp=0, fp=0, tn=0, fn=0, abstain=0)
        for row in rows:
            got, truth = row[key], row["expected"]
            bins["abstain" if got is None else ("t" if got == truth else "f") + ("p" if got else "n")] += 1
        totals[key] = dict(bins)
    return totals
