"""Offline draft of the minimal metadata boundary. No endpoint or signing."""

import json
from pathlib import Path

from jsonschema import Draft202012Validator

from redrag.sdk.answer_review import Report


SCHEMA = Path(__file__).resolve().parents[2] / "contracts/answer-review/field-result.preview.json"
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
    if state in ("not_reviewed", "budget_exceeded"):
        return not rows and not sum(other) and not body["unanswered"]
    if body["unanswered"] != [slot for slot in asked if slot not in slots]:
        return False
    if not rows and not sum(other):
        return False
    if (any(r["basis"] == "confirmation" for r in rows)
            and (len(rows) != 1 or sum(other) or slots != asked)):
        return False
    complete = bool(asked and rows and body["question_covered"] and not body["unanswered"]
                    and not sum(other) and len(slots) == len(set(slots)) and body["stage"] == "linked"
                    and all(r["input"] in KNOWN and r["business"] in KNOWN
                            and "source_binding" not in r["inspect"] for r in rows))
    return complete == (state == "compared")


def project(report):
    """Only ordinal references into an authorized local record, no exported business text."""
    if type(report) is not Report:
        raise ValueError("invalid_local_record")
    slots = {f.name: i for i, f in enumerate(report.fields, 1)}
    final = report.answer.state
    if final == "returned" and not report.answer.final.strip():
        final = "empty"
    body = dict(format="redrag-field-result-preview-1", execution=report.execution, final=final,
                stage=report.stage_state, question_covered=report.question_covered,
                requested=[slots[name] for name in report.requested],
                unanswered=[slots[name] for name in report.unanswered],
                gaps=report.gaps, refusals=report.refusals, clarifications=report.clarifications,
                claims=[dict(number=i, slot=slots[f.claim.field], basis=f.claim.basis, input=f.actual_input,
                             business=f.business, model_business=f.model_business,
                             model_to_final=f.model_to_final, input_count=len(f.input_refs),
                             reference_count=len(f.reference.refs), inspect=list(f.inspect))
                        for i, f in enumerate(report.findings, 1)])
    if not valid(body, len(slots)):
        raise ValueError("invalid_field_summary")
    return body


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _reject(number):
    raise ValueError


def decode(raw, field_count):
    """Rehearse a bounded decoder without reflecting invalid content to callers."""
    if type(raw) is bytes and 0 < len(raw) <= MAX_BYTES:
        try:
            value = json.loads(raw.decode("utf8"), object_pairs_hook=_unique,
                               parse_constant=_reject, parse_float=_reject)
            if valid(value, field_count):
                return value
        except (TypeError, ValueError, RecursionError):
            pass
    raise ValueError("invalid_field_summary")
