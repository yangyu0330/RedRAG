"""Strict validation shared between the linked project, reports and SDK."""

import json
from pathlib import Path

from jsonschema import Draft202012Validator


SCHEMA = Path(__file__).parent / "schemas/v3/field-result.schema.json"
VALIDATOR = Draft202012Validator(json.loads(SCHEMA.read_text("utf8")))
KNOWN = ("supported", "contradicted")
MAX_BYTES = 32768


def _claim(row, stage):
    actual, truth = row["input"], row["business"]
    original, transition = row["model_business"], row["model_to_final"]
    hints = row["inspect"]
    inputs, refs = row["input_count"], row["reference_count"]
    if (type(inputs) is not int or type(refs) is not int
            or (actual in KNOWN + ("source_conflict",) and not inputs)
            or (actual in ("unobserved", "insufficient") and inputs)
            or (truth in KNOWN and not refs) or (truth == "source_conflict" and refs < 2)
            or (truth not in KNOWN + ("source_conflict",) and refs)
            or (original == "unobserved") != (transition == "unobserved")
            or (original in KNOWN and truth not in KNOWN)
            or (original == "unresolved" and truth in KNOWN)
            or (original in KNOWN and transition == "same" and original != truth)
            or (stage in ("unobserved", "mismatched", "cached") and
                (actual != "unobserved" or original != "unobserved"))):
        return False
    if truth == "source_conflict":
        return hints == ["reference_owner"]
    if truth not in KNOWN:
        return hints == ["reference_scope"]
    if hints == ["source_binding"]:
        # Two different source values can both contradict the same claim.
        # The device compares those values locally. Neither value is in the DTO.
        return bool(inputs and refs) and actual not in ("unobserved", "insufficient")
    if truth == "supported":
        expected = ["input_disagreement"] if actual == "contradicted" else []
        if original == "contradicted":
            expected.append("model_output")
        return hints == expected
    if stage in ("unobserved", "mismatched"):
        return hints == ["stage_record"]
    if stage == "cached":
        return hints == ["cache"]
    if original == "supported":
        return hints == ["postprocessing"]
    if actual == "contradicted":
        if original != "contradicted":
            return hints == ["generation_or_postprocessing"]
        return hints == (["generation", "postprocessing"] if transition == "changed" else ["generation"])
    if actual == "supported":
        return (len(hints) in (1, 2) and hints[0] in ("source_version", "source_selection")
                and (len(hints) == 1 or hints[1] in ("context_assembly", "retrieval_or_index")))
    if actual == "insufficient":
        return hints in (["stage_record"], ["context_assembly"], ["retrieval_or_index"])
    return hints == ["stage_record"]


def unit_counts(observation=None):
    """Keep the local SDK, HTML and CI counters identical.

    A displayed claim with a real unit is already counted in the field review.
    Model-only omissions never count a second time as numeric hints.
    """
    unit = observation or {}
    final, model = unit.get("final"), unit.get("model")
    numeric = final == "missing" and unit.get("reason") == "numbers_only"
    different = numeric and unit.get("business") == "different"
    # A version difference is a lead to inspect. Do not date a version or
    # diagnose an outdated index from an opaque reference alone.
    check_version = (different and unit["source"] == "other_version"
                     and unit["input"] == unit["model_to_final"] == "equal")
    return dict(missing_units=int(final == "missing"), unexpected_units=int(final == "unexpected"),
                model_missing_units=int(model == "missing"), model_unexpected_units=int(model == "unexpected"),
                display_unit_losses=int(model == "explicit" and final == "missing"),
                display_unit_additions=int(model == "missing" and final == "explicit"),
                numeric_checks=int(numeric), numeric_differences=int(different),
                numeric_input_matches=int(numeric and unit["input"] == "equal"),
                numeric_version_checks=int(check_version))


def _unit_review(body):
    """Numeric equality is advisory. It cannot fill a missing claim or an evidence gap."""
    review = body["unit_review"]
    final, model, reason = review["final"], review["model"], review["reason"]
    rows = body["claims"]
    if (body["final"] != "returned" or not body["question_covered"] or len(body["requested"]) != 1
            or body["refusals"] or body["clarifications"]):
        return False
    if final == "explicit":
        if (model not in ("missing", "unexpected") or body["gaps"] or len(rows) != 1
                or rows[0]["slot"] != body["requested"][0] or rows[0]["basis"] == "confirmation"
                or rows[0]["model_business"] != "unobserved"):
            return False
    elif rows or body["execution"] != "partial" or body["gaps"] != 1:
        return False
    if body["stage"] != "linked" and (model != "unknown" or reason not in ("scope_missing", "not_linked")):
        return False
    wrong_unit = "unexpected" in (model, final)
    numbers = [review[key] for key in ("business", "input", "model_to_final", "source")]
    if reason != "numbers_only":
        if any(value != "unknown" for value in numbers):
            return False
        if reason in ("scope_missing", "not_linked"):
            return True
        if wrong_unit or reason == "unit_mismatch":
            return wrong_unit and reason == "unit_mismatch"
        return (model == "unknown") == (reason == "model_unclear")
    if wrong_unit or model == "unknown" or "unknown" in numbers:
        return False
    if review["source"] == "same_part" and review["business"] != review["input"]:
        return False
    if rows:
        row = rows[0]
        expected = {"equal": "supported", "different": "contradicted"}
        if (body["execution"] != "compared" or row["input_count"] != 1 or row["reference_count"] != 1
                or any(row[k] != expected[review[k]] for k in ("business", "input"))):
            return False
    return True


def valid(body, field_count):
    """Validate closed shape and cross-field constraints against an approved field count."""
    if (type(field_count) is not int or not 1 <= field_count <= 32
            or not VALIDATOR.is_valid(body)):
        return False
    rows = body["claims"]
    state = body["execution"]
    asked = body["requested"]
    slots = [r["slot"] for r in rows]
    if (any(type(i) is not int or i > field_count for i in asked + slots + body["unanswered"])
            or any(type(r["number"]) is not int or r["number"] != i or not _claim(r, body["stage"])
                   for i, r in enumerate(rows, 1))):
        return False
    other = [body[k] for k in ("refusals", "clarifications", "gaps")]
    if any(type(i) is not int for i in other) or sum(other) + len(rows) > 64:
        return False
    if (body["final"] != "returned") != (state == "not_reviewed"):
        return False
    if "unit_review" in body and not _unit_review(body):
        return False
    if "text_issue" in body and (
            state != "partial" or rows or not body["question_covered"] or len(asked) != 1
            or "unit_review" in body or body["refusals"] or body["clarifications"] or not body["gaps"]):
        return False
    if state in ("not_reviewed", "budget_exceeded"):
        return not rows and not sum(other) and not body["unanswered"]
    if body["unanswered"] != [slot for slot in asked if slot not in slots]:
        return False
    if not rows and not sum(other):
        return False
    if (any(r["basis"] in {"confirmation", "quantity"} for r in rows)
            and (len(rows) != 1 or sum(other) or slots != asked or not body["question_covered"])):
        return False
    complete = bool(asked and rows and body["question_covered"] and not body["unanswered"]
                    and not sum(other) and len(slots) == len(set(slots)) and body["stage"] == "linked"
                    and all(r["input"] in KNOWN and r["business"] in KNOWN
                            and "source_binding" not in r["inspect"] for r in rows))
    return complete == (state == "compared")


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _reject(number):
    raise ValueError


def decode(raw, field_count):
    """Decode a bounded result without reflecting invalid content to callers."""
    if type(raw) is bytes and 0 < len(raw) <= MAX_BYTES:
        try:
            value = json.loads(raw.decode("utf8"), object_pairs_hook=_unique,
                               parse_constant=_reject, parse_float=_reject)
            if valid(value, field_count):
                return value
        except (TypeError, ValueError, RecursionError):
            pass
    raise ValueError("invalid_field_summary")
