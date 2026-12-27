"""Signed review metadata. Never serialize the original report or excerpts."""

from redrag.core.field_result import valid
from .review import Report


def _field_payload(report):
    """Build the allowlisted fields. The enclosing result must be validated before use."""
    if type(report) is not Report:
        raise ValueError("invalid_local_record")
    slots = {f.name: i for i, f in enumerate(report.fields, 1)}
    final = report.answer.state
    if final == "returned" and not report.answer.final.strip():
        final = "empty"
    body = dict(format="redrag-field-result-1", execution=report.execution, final=final,
                stage=report.stage_state, question_covered=report.question_covered,
                requested=[slots[name] for name in report.requested],
                unanswered=[slots[name] for name in report.unanswered],
                gaps=report.gaps, refusals=report.refusals, clarifications=report.clarifications,
                claims=[dict(number=i, slot=slots[f.claim.field], basis=f.claim.basis, input=f.actual_input,
                             business=f.business, model_business=f.model_business,
                             model_to_final=f.model_to_final, input_count=len(f.input_refs),
                             reference_count=len(f.reference.refs), inspect=list(f.inspect))
                        for i, f in enumerate(report.findings, 1)])
    if report.unit_review is not None:
        body["unit_review"] = report.unit_review.codes()
    if report.text_issue is not None:
        body["text_issue"] = report.text_issue
    return body


def project(report):
    """Only ordinal references into an authorized local record, no exported business text."""
    body = _field_payload(report)
    if not valid(body, len(report.fields)):
        raise ValueError("invalid_field_summary")
    return body
