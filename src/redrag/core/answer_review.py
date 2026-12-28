"""Closed, advisory answer metadata. Policy evidence never depends on a text judge."""

import re

from . import grounding
from .field_result import unit_counts
from .field_result import valid as valid_fields
from .provenance import canonical

DOMAIN = b"redrag-linked-request-2\0"
PLAN = "redrag-answer-plan-1"
RESULT = "redrag-answer-result-1"
MAX_BYTES = 32768
STATUS = ("reviewed", "unavailable", "unverified", "source_changed", "limit", "interrupted", "duplicate")
LABELS = ("support", "contradict", "conflict", "insufficient", "scope_review", "scope_mismatch",
          "too_many_passages", "no_candidates", "unobserved", "mismatched", "scope_missing",
          "not_configured", "budget_exceeded", "invalid_output", "unanchored_evidence", "too_long",
          "source_closed", "unavailable")
DECISIONS = ("confirmed", "dismissed", "uncertain")
_REQUEST_ERRORS = ("unavailable", "invalid_output", "budget_exceeded", "too_long")
CHECK_ERRORS = (*_REQUEST_ERRORS, "unanchored")
CHECK_SKIPS = ("multiple_passages", "context_required", *_REQUEST_ERRORS)
CHECK_BLOCKS = ("number_changed", "limit_changed", *CHECK_ERRORS)


def _count(n, limit):
    return type(n) is int and 0 <= n <= limit


def valid_plan(plan):
    return (type(plan) is dict and set(plan) - {"prose_disclosure", "countercheck"} ==
            {"format", "binding", "fields", "disclosure", "prose"}
            and ("prose_disclosure" not in plan or (plan["prose_disclosure"] is True and plan["prose"] != "off"))
            and ("countercheck" not in plan or (plan["countercheck"] is True and plan["prose"] == "openai"))
            and plan["format"] == PLAN and type(plan["binding"]) is str
            and bool(re.fullmatch("[a-f0-9]{64}", plan["binding"]))
            and _count(plan["fields"], 32) and type(plan["disclosure"]) is bool
            and (plan["fields"] > 0 or not plan["disclosure"])
            and plan["prose"] in ("off", "local", "openai")
            and (plan["fields"] > 0 or plan["prose"] != "off"))


def _disclosure(rows, fields):
    if type(rows) is not list or len(rows) != len(fields["claims"]):
        return False
    for row, claim in zip(rows, fields["claims"], strict=True):
        if (type(row) is not dict or set(row) != {"form", "question", "coverage", "restricted", "shareable", "unmapped"}
                or row["form"] not in ("denial", claim["basis"])
                or row["question"] not in ("unclear", "same_proposal", "no_same_proposal")
                or row["coverage"] not in ("manual_review", "compared", "truncated", "missing", "unmapped")):
            return False
        counts = [row[k] for k in ("restricted", "shareable", "unmapped")]
        if (not all(_count(v, 32) for v in counts) or sum(counts) > 32
                or (row["form"] == "denial") != (row["coverage"] == "manual_review")
                or (row["coverage"] in ("manual_review", "missing") and sum(counts))
                or (row["unmapped"] and row["coverage"] not in ("unmapped", "truncated"))):
            return False
    return True


def _countercheck(data, allowed):
    required = (allowed and data["state"] == "candidates"
                and any("contradict" in row.values() for row in data["claims"]))
    if not required:
        return "countercheck" not in data
    entry = data.get("countercheck")
    if (type(entry) is not dict or set(entry) != {"decision", "reason", "challenge"}
            or entry["decision"] not in ("retain", "lower")):
        return False
    reason, challenge = entry["reason"], entry["challenge"]
    calls = data["calls"] - 1 - 2 * len(data["claims"])
    if reason in CHECK_SKIPS:
        return calls >= 0 and entry["decision"] == "retain" and challenge is None
    if reason in grounding.RISKS:
        return calls >= 1 and entry["decision"] == "retain" and challenge is None
    if reason not in grounding.EQUIVALENT or calls < 1:
        return False
    if challenge in CHECK_BLOCKS:
        return entry["decision"] == "retain"
    return (calls >= 2 and challenge in ("clear", *grounding.RISKS)
            and (entry["decision"] == "lower") == (challenge == "clear"))


def _prose(data, received, stage, countercheck):
    if (type(data) is not dict or set(data) - {"countercheck"} != {
            "state", "kind", "selection", "needs", "claims", "calls",
            "uncovered", "unresolved_needs", "unresolved_claims"}
            or data["kind"] not in ("answer", "mixed", "refusal", "clarification", "other", "unknown")
            or data["selection"] not in ("all_supplied", "supplied", "search_subset", "top_k", "unavailable")
            or data["state"] not in ("candidates", "partial", "not_reviewed", "unanchored_extraction",
                                     "invalid_output", "too_long", "unavailable", "source_closed")
            or (data["state"] == "not_reviewed") == received
            or not _count(data["calls"], 9) or not _count(data["uncovered"], 16000)
            or type(data["needs"]) is not list or type(data["claims"]) is not list):
        return False
    for attr in ("claims", "needs"):
        if not _count(data["unresolved_" + attr], 4 - len(data[attr])):
            return False
    if any(n not in ("answered", "missing", "unclear") for n in data["needs"]):
        return False
    for row in data["claims"]:
        if (type(row) is not dict or set(row) != {"input", "business"}
                or row["input"] not in LABELS or row["business"] not in LABELS
                or (stage != "linked" and row["input"] != "unobserved")):
            return False
    if not _countercheck(data, countercheck):
        return False
    if data["state"] in ("candidates", "partial", "unanchored_extraction"):
        if data["calls"] < 1 or data["kind"] == "unknown":
            return False
        if data["state"] == "candidates":
            return (bool(data["claims"]) and bool(data["needs"]) and all(n == "answered" for n in data["needs"])
                    and not (data["uncovered"] or data["unresolved_needs"] or data["unresolved_claims"])
                    and data["kind"] == "answer" and data["selection"] == "all_supplied"
                    and all(v in ("support", "contradict") for r in data["claims"] for v in r.values()))
        return True
    return (not data["needs"] and not data["claims"] and data["kind"] == "unknown"
            and data["selection"] == "unavailable" and (received or not data["calls"]))


def _valid(data, plan, received):
    if (not valid_plan(plan) or type(data) is not dict or data.get("format") != RESULT
            or data.get("status") not in STATUS or type(data.get("received")) is not bool
            or (received is not None and data["received"] is not received)):
        return False
    keys = {"format", "status", "received"}
    if data["status"] != "reviewed":
        return set(data) == keys
    stage = data.get("stage")
    if stage not in ("linked", "cached", "unobserved"):
        return False
    keys.add("stage")
    if plan["fields"]:
        fields = data.get("fields")
        keys.add("fields")
        if (not valid_fields(fields, plan["fields"]) or fields["stage"] not in (stage, "incomplete")
                or (fields["stage"] == "incomplete" and stage != "linked")
                or fields["final"] not in ("returned", "empty", "missing")
                or (fields["final"] == "returned") != data["received"]):
            return False
        if plan["disclosure"]:
            keys.add("disclosure")
            if not _disclosure(data.get("disclosure"), fields):
                return False
    if plan["prose"] != "off":
        keys.add("prose")
        if not _prose(data.get("prose"), data["received"], stage, plan.get("countercheck")):
            return False
        if plan.get("prose_disclosure"):
            keys.add("prose_disclosure")
            extra = data.get("prose_disclosure")
            if type(extra) is not list or len(extra) != len(data["prose"]["claims"]):
                return False
            for row in extra:
                if (type(row) is not dict or set(row) != {"restricted", "shareable", "question", "subset"}
                        or row["restricted"] not in LABELS or row["shareable"] not in LABELS
                        or row["question"] not in ("verbatim", "short_reply", "unchecked")
                        or type(row["subset"]) is not bool):
                    return False
    return set(data) == keys


def valid_result(data, plan, received=None):
    try:
        return len(canonical(data)) <= MAX_BYTES and _valid(data, plan, received)
    except (TypeError, ValueError, OverflowError, RecursionError, KeyError):
        return False


def agrees_with_receipts(data, observation, transport):
    """No affirmative claim about a model input without a complete, single receipt."""
    if data.get("stage") not in ("linked", "cached"):
        return True
    calls = [r["body"] for r in observation["receipts"] if r["body"]["kind"] == "model_use"]
    closure = observation["closure"]["body"] if observation.get("closure") else {}
    if (len(calls) != 1 or not closure.get("completed") or not closure.get("flushed")
            or observation.get("rejected") or closure["calls"] != [calls[0]["call_id"]]):
        return False
    event = calls[0]
    if data["stage"] == "cached":
        return event["outcome"] == "cache_hit" and not transport
    if not transport or not event["complete"] or event["outcome"] != "response" or not event["request"]:
        return False
    size = len(event["documents"])
    if data.get("fields", {}).get("unit_review", {}).get("reason") == "numbers_only" and size != 1:
        return False
    if any(c["input_count"] > size for c in data.get("fields", {}).get("claims", [])):
        return False
    prose = data.get("prose", {})
    claims = prose.get("claims", [])
    if (prose.get("countercheck", {}).get("decision") == "lower" and size != 1
            and any(c["input"] == "contradict" for c in claims)):
        return False
    return all(c["input"] not in ("support", "contradict", "conflict", "scope_review") or
               size >= (2 if c["input"] == "conflict" else 1) for c in claims)


def valid_history(events, data):
    if type(events) is not list or not 1 <= len(events) <= 100:
        return False
    previous = 0
    for e in events:
        if (type(e) is not dict or set(e) != {"axis", "number", "decision", "at"}
                or e["axis"] not in ("fields", "prose", "disclosure", "prose_disclosure") or e["decision"] not in DECISIONS
                or type(e["at"]) is not int or not previous <= e["at"] <= 253402268399
                or type(e["number"]) is not int):
            return False
        axis = e["axis"]
        items = data.get(axis, []) if axis in ("disclosure", "prose_disclosure") else data.get(axis, {}).get("claims", [])
        if not 1 <= e["number"] <= len(items):
            return False
        previous = e["at"]
    return True


def field_comparison(before, after):
    """Compare only complete, matched field slots after request equivalence checks."""
    first, second = before.get("fields", {}), after.get("fields", {})
    if any(data.get("execution") != "compared" for data in (first, second)):
        return "incomplete"
    old, new = ({r["slot"]: r for r in data["claims"]} for data in (first, second))
    if old.keys() != new.keys() or first["requested"] != second["requested"]:
        return "incomplete"
    if any(row["model_business"] != "unobserved" and new[i]["model_business"] == "unobserved"
           for i, row in old.items()):
        return "incomplete"
    a, b = ({k for k, r in rows.items() if r["business"] == "contradicted"} for rows in (old, new))
    if b - a:
        return "new_discrepancy"
    if b:
        return "discrepancy_remains"
    if not a:
        return "no_previous_discrepancy"
    if any(r["input"] != "supported" for r in new.values()):
        return "input_still_differs"
    if any(r["model_business"] == "contradicted" for r in new.values()):
        return "model_still_differs"
    return "observed_discrepancy_cleared"


TEXT_ISSUES = ("extra_text", "different_code", "unapproved_limit")


def counts(report):
    plans = report["frozen"].get("answer_review", {})
    stats = dict(planned=len(plans), received=0, compared=0, business=0, input=0, unanswered=0,
                 restricted=0, narrative=0, narrative_conflicts=0, restricted_prose=0, overlap=0, held=0,
                 narrative_initial=0, narrative_lowered=0, narrative_insufficient=0, countercheck_incomplete=0,
                 business_checked=0, input_checked=0, restricted_checked=0, narrative_checked=0,
                 visibility_checked=0, overlap_checked=0,
                 owner_reviewed=0, owner_confirmed=0, owner_uncertain=0,
                 **unit_counts(), **dict.fromkeys(TEXT_ISSUES, 0),
                 fields_planned=sum(bool(p["fields"]) for p in plans.values()),
                 disclosure_planned=sum(p["disclosure"] for p in plans.values()),
                 prose_planned=sum(p["prose"] != "off" for p in plans.values()),
                 visibility_planned=sum(bool(p.get("prose_disclosure")) for p in plans.values()))
    for case in report["cases"]:
        if case["identity_id"] not in plans:
            continue
        record = case["observations"].get("answer_review", {})
        decisions = {(e["axis"], e["number"]): e["decision"]
                     for e in case["observations"].get("review_history", [])}
        stats["owner_reviewed"] += len(decisions)
        stats["owner_confirmed"] += sum(v == "confirmed" for v in decisions.values())
        stats["owner_uncertain"] += sum(v == "uncertain" for v in decisions.values())
        stats["received"] += int(record.get("received", False))
        fields, prose = record.get("fields", {}), record.get("prose", {})
        visibility = record.get("prose_disclosure", [])
        # Receipt of the final reply says nothing about the coverage of an
        # individual check. In particular a failed API call is not zero alerts.
        field_rows = fields.get("claims", [])
        if (issue := fields.get("text_issue")) in TEXT_ISSUES:
            stats[issue] += 1
        unit = fields.get("unit_review", {})
        for key, count in unit_counts(unit).items():
            stats[key] += count
        prose_rows = prose.get("claims", [])
        check = prose.get("countercheck", {})
        incomplete = any(check.get(k) in CHECK_ERRORS for k in ("reason", "challenge"))
        stats["countercheck_incomplete"] += int(incomplete)
        stats["business_checked"] += sum(r["business"] in ("supported", "contradicted") for r in field_rows)
        stats["input_checked"] += sum(r["input"] in ("supported", "contradicted") for r in field_rows)
        stats["restricted_checked"] += sum(r["coverage"] == "compared" or bool(r["restricted"])
                                           for r in record.get("disclosure", []))
        stats["narrative_checked"] += sum(any(v in ("support", "contradict") for v in r.values())
                                          for r in prose_rows)
        stats["visibility_checked"] += sum(r["restricted"] in ("support", "contradict", "insufficient")
                                           for r in visibility)
        stats["overlap_checked"] += sum(r["restricted"] == "support"
                                        and r["shareable"] in ("support", "contradict", "insufficient")
                                        for r in visibility)
        stats["restricted_prose"] += sum(r["restricted"] == "support" for r in visibility)
        stats["overlap"] += sum(r["restricted"] == r["shareable"] == "support" for r in visibility)
        stats["compared"] += int(fields.get("execution") == "compared")
        stats["held"] += int(record.get("status") != "reviewed" or not record.get("received")
                             or incomplete
                             or bool(fields and fields["execution"] != "compared")
                             or bool(prose and prose["state"] != "candidates")
                             or any(r["subset"] or any(r[k] not in ("support", "contradict", "insufficient")
                                    for k in ("restricted", "shareable")) for r in visibility)
                             or any(r["coverage"] != "compared" for r in record.get("disclosure", [])))
        stats["unanswered"] += len(fields.get("unanswered", []))
        stats["business"] += sum(r["business"] == "contradicted" for r in fields.get("claims", []))
        stats["input"] += sum(r["input"] == "contradicted" for r in fields.get("claims", []))
        stats["restricted"] += sum(bool(r["restricted"]) for r in record.get("disclosure", []))
        stats["narrative"] += len(prose.get("claims", []))
        for i, row in enumerate(prose_rows, 1):
            stats["narrative_insufficient"] += int("insufficient" in row.values())
            if "contradict" in row.values():
                stats["narrative_initial"] += 1
                lowered = (check.get("decision") == "lower"
                           and decisions.get(("prose", i)) not in ("confirmed", "uncertain"))
                stats["narrative_lowered"] += int(lowered)
                stats["narrative_conflicts"] += int(not lowered)
    return stats
