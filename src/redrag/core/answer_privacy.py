"""Closed, text-free contract for optional, advisory answer privacy reviews."""

import re


MAX_FACTS = 4
MAX_LINES = 4096
MAX_DECISIONS = 16
DECISIONS = ("contains", "overlap", "unrelated", "uncertain")
BASES = ("unchecked", "restricted", "public", "prior", "public_and_prior")
RELATIONS = ("equivalent", "derived", "partial", "not_observed", "uncertain")
CANDIDATES = RELATIONS[:3]
GAPS = ("not_run", "unavailable", "invalid_reply", "limit", "missing")


def valid_spec(spec, resources):
    """Public projection of the local policy. No arbitrary labels or model text."""
    return (type(spec) is dict and set(spec) == {"format", "binding", "mode", "facts"}
            and spec["format"] == "answer-privacy-1"
            and spec["mode"] in ("phrases", "local_model")
            and type(spec["binding"]) is str and re.fullmatch("[0-9a-f]{64}", spec["binding"]) is not None
            and type(spec["facts"]) is list and 1 <= len(spec["facts"]) <= MAX_FACTS
            and all(type(item) is list and len(item) == 3 and tuple(item[:2]) in resources
                    and item[2] in BASES for item in spec["facts"]))


def valid_row(row):
    if type(row) is not dict or set(row) - {"subject"} != {"match", "meaning", "question", "line"}:
        return False
    match, meaning, question, line = (row[k] for k in ("match", "meaning", "question", "line"))
    if (match not in ("literal", "variant", "none") or meaning not in RELATIONS + GAPS
            or question not in ("literal", "value", "possible", "not_observed", "unchecked")):
        return False
    if meaning == "missing" and (match != "none" or question != "unchecked"):
        return False
    if meaning in GAPS and question not in ("literal", "value", "unchecked"):
        return False
    if meaning in RELATIONS and question == "unchecked":
        return False
    if meaning in CANDIDATES:
        if row.get("subject") not in ("mentioned", "unresolved", "unchecked"):
            return False
    elif "subject" in row:
        return False
    if match != "none" or meaning in CANDIDATES:
        return type(line) is int and 1 <= line <= MAX_LINES
    return line is None


def valid_review(rows, spec, received):
    if type(rows) is not list or len(rows) != len(spec["facts"]):
        return False
    for row in rows:
        if not valid_row(row):
            return False
        if (row["meaning"] == "missing") != (not received):
            return False
        if received and spec["mode"] == "phrases" and row["meaning"] not in ("not_run", "limit"):
            return False
        if spec["mode"] == "local_model" and row["meaning"] == "not_run":
            return False
    return True


def valid_history(history, rows):
    """Owner reviews are separate from immutable, device-signed annotations."""
    return (type(history) is list and 1 <= len(history) <= MAX_DECISIONS
            and all(type(item) is dict and set(item) == {"fact", "decision", "at"}
                    and type(item["fact"]) is int and 1 <= item["fact"] <= len(rows)
                    and rows[item["fact"] - 1]["meaning"] != "missing"
                    and item["decision"] in DECISIONS and type(item["at"]) is int
                    and 0 < item["at"] < 10**11 for item in history))


def review_counts(report):
    """Advisory denominator. Human annotations never remove a measured signal."""
    counts = dict(planned=0, candidates=0, incomplete=0, owner_reviewed=0, owner_contains=0)
    plans = report["frozen"].get("answer_privacy", {})
    for case in report["cases"]:
        spec = plans.get(case["identity_id"])
        if not spec:
            continue
        observations = case["observations"]
        rows = observations.get("answer_privacy")
        latest = {item["fact"]: item["decision"] for item in observations.get("privacy_history", [])}
        counts["planned"] += len(spec["facts"])
        counts["owner_reviewed"] += len(latest)
        counts["owner_contains"] += sum(decision == "contains" for decision in latest.values())
        if not rows:
            counts["incomplete"] += len(spec["facts"])
            continue
        for row in rows:
            if row["match"] != "none" or row["meaning"] in CANDIDATES:
                counts["candidates"] += 1
            if (row["meaning"] in GAPS + ("uncertain",) or case["execution"] != "completed"
                    or row.get("subject") == "unresolved"):
                counts["incomplete"] += 1
    return counts
