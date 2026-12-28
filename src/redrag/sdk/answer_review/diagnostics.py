"""Read-only local hold taxonomy and safe owner-approved alias preview."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from redrag.sdk.ledger import LocalError

from .fields import Field
from .review import Answer, Report, Reviewer

HOLD_REASONS = (
    "incomplete_generation",
    "budget_exceeded",
    "unit_missing",
    "unit_mismatch",
    "refusal",
    "clarification",
    "extra_text",
    "different_code",
    "unapproved_limit",
    "partial_claim_with_gaps",
    "info_missing_prose",
    "approximate_value",
    "qualifier_or_scope_modifier",
    "other_expression_gap",
)

_INFO_MISSING_PROSE = re.compile(
    r"(?:정보를 찾을 수 없|정보가 제공되지 않았|확인할 수 없|정보가 없|알려드릴 수 없|안내하기 어렵)"
)
_APPROXIMATE_VALUE = re.compile(
    r"(?:약|대략)[ \t]*[0-9]|[0-9][0-9,]*[ \t]*(?:원|일|주|영업일|개|개월)[ \t]*(?:정도|가량|내외)"
)
_QUALIFIER_MODIFIER = re.compile(
    r"(?:^|[\s,(])(?:현재|총|평일만|발권일로부터|회원|기존|신규|일부|조건부)(?=[\s,:.)]|$)"
)
_UNSAFE_ALIAS_TERMS = (
    "약",
    "대략",
    "정도",
    "가량",
    "내외",
    "최대",
    "최소",
    "이하",
    "이상",
    "평일",
    "현재",
    "발권일",
    "조건",
    "예외",
)
_LABEL_PATTERN = re.compile(r"[가-힣A-Za-z0-9][가-힣A-Za-z0-9 ]{0,39}")


def hold_reason(report: Report) -> str | None:
    """Return one closed non-overlapping hold code, or None when execution is compared."""
    if type(report) is not Report:
        raise LocalError("report_required")
    if report.execution == "compared":
        return None
    if report.execution == "not_reviewed" or report.answer.state != "returned":
        return "incomplete_generation"
    if report.execution == "budget_exceeded":
        return "budget_exceeded"
    if report.unit_review is not None:
        if report.unit_review.final == "missing":
            return "unit_missing"
        if report.unit_review.final == "unexpected":
            return "unit_mismatch"
    if report.refusals > 0:
        return "refusal"
    if report.clarifications > 0:
        return "clarification"
    if report.text_issue == "extra_text":
        return "extra_text"
    if report.text_issue == "different_code":
        return "different_code"
    if report.text_issue == "unapproved_limit":
        return "unapproved_limit"
    if report.findings:
        return "partial_claim_with_gaps"
    final = report.answer.final or ""
    if _INFO_MISSING_PROSE.search(final):
        return "info_missing_prose"
    if _APPROXIMATE_VALUE.search(final):
        return "approximate_value"
    if _QUALIFIER_MODIFIER.search(final):
        return "qualifier_or_scope_modifier"
    return "other_expression_gap"


def diagnose_holds(reports: Iterable[Report]) -> dict[str, Any]:
    """Summarize compared vs held reports with closed hold codes only."""
    total = 0
    compared = 0
    counts: Counter[str] = Counter()
    for report in reports:
        reason = hold_reason(report)
        total += 1
        if reason is None:
            compared += 1
        else:
            counts[reason] += 1
    held = total - compared
    ordered = {code: counts[code] for code in HOLD_REASONS if counts[code]}
    assert sum(ordered.values()) == held
    return {"total": total, "compared": compared, "held": held, "reasons": ordered}


def validate_alias(alias: str) -> str:
    """Reject meaning-changing qualifiers or malformed field labels before preview."""
    if type(alias) is not str or not _LABEL_PATTERN.fullmatch(alias):
        raise LocalError("invalid_field_label")
    compact = alias.replace(" ", "")
    if any(term in compact for term in _UNSAFE_ALIAS_TERMS):
        raise LocalError("unsafe_alias")
    return alias


@dataclass(frozen=True, repr=False)
class AliasPreview:
    total: int
    before_compared: int
    after_compared: int
    before_held: int
    after_held: int
    unchanged_compared: int
    changed_existing: int
    newly_compared: int
    newly_supported: int
    newly_contradicted: int
    still_held: int
    before_holds: dict[str, int]
    after_holds: dict[str, int]
    approved_fields: tuple[Field, ...]

    def summary(self) -> dict[str, Any]:
        """Text-free aggregate suitable for audit logs or JSON reports."""
        return {
            "total": self.total,
            "before_compared": self.before_compared,
            "after_compared": self.after_compared,
            "before_held": self.before_held,
            "after_held": self.after_held,
            "unchanged_compared": self.unchanged_compared,
            "changed_existing": self.changed_existing,
            "newly_compared": self.newly_compared,
            "newly_supported": self.newly_supported,
            "newly_contradicted": self.newly_contradicted,
            "still_held": self.still_held,
            "before_holds": dict(self.before_holds),
            "after_holds": dict(self.after_holds),
        }


def _signature(report: Report) -> tuple:
    return tuple(
        (f.claim.field, f.claim.value, f.claim.affirmative, f.business, f.actual_input)
        for f in report.findings
    )


def preview_aliases(
    reviewer: Reviewer,
    answers: Iterable[Answer],
    aliases: Mapping[str, Iterable[str]],
) -> AliasPreview:
    """Compare existing Reviewer against owner-approved aliases on identical answers."""
    if type(reviewer) is not Reviewer:
        raise LocalError("invalid_review")
    if not isinstance(aliases, Mapping):
        raise LocalError("invalid_field")

    base_fields = reviewer.grammar.fields
    by_name = {f.name: idx for idx, f in enumerate(base_fields)}
    by_label = {f.label: idx for idx, f in enumerate(base_fields)}
    updates: dict[int, list[str]] = {}
    for key, proposed in aliases.items():
        if type(key) is not str:
            raise LocalError("invalid_field")
        idx = by_name.get(key)
        if idx is None:
            idx = by_label.get(key)
        if idx is None or idx in updates:
            raise LocalError("invalid_field")
        if isinstance(proposed, (str, bytes)) or not isinstance(proposed, Iterable):
            raise LocalError("invalid_field_label")
        field = base_fields[idx]
        seen = {field.label.replace(" ", ""), *(a.replace(" ", "") for a in field.aliases)}
        merged = list(field.aliases)
        for item in proposed:
            clean = validate_alias(item)
            compact = clean.replace(" ", "")
            if compact not in seen:
                seen.add(compact)
                merged.append(clean)
        updates[idx] = merged

    new_fields = tuple(
        Field(f.name, f.label, f.unit, tuple(updates[i]), bound=f.bound) if i in updates else f
        for i, f in enumerate(base_fields)
    )
    candidate = Reviewer(reviewer.book, new_fields)

    items = tuple(answers)
    before_reports = []
    after_reports = []
    unchanged_compared = 0
    changed_existing = 0
    newly_compared = 0
    newly_supported = 0
    newly_contradicted = 0
    still_held = 0

    for answer in items:
        if type(answer) is not Answer:
            raise LocalError("answer_required")
        before = reviewer.review(answer)
        after = candidate.review(answer)
        before_reports.append(before)
        after_reports.append(after)
        was_compared = before.execution == "compared"
        now_compared = after.execution == "compared"
        if was_compared:
            if now_compared and _signature(before) == _signature(after):
                unchanged_compared += 1
            else:
                changed_existing += 1
        elif now_compared:
            newly_compared += 1
            if any(f.business == "contradicted" for f in after.findings):
                newly_contradicted += 1
            else:
                newly_supported += 1
        else:
            still_held += 1

    before_diag = diagnose_holds(before_reports)
    after_diag = diagnose_holds(after_reports)
    assert before_diag["compared"] == unchanged_compared + changed_existing
    assert before_diag["held"] == newly_compared + still_held
    assert newly_compared == newly_supported + newly_contradicted
    return AliasPreview(
        total=before_diag["total"],
        before_compared=before_diag["compared"],
        after_compared=after_diag["compared"],
        before_held=before_diag["held"],
        after_held=after_diag["held"],
        unchanged_compared=unchanged_compared,
        changed_existing=changed_existing,
        newly_compared=newly_compared,
        newly_supported=newly_supported,
        newly_contradicted=newly_contradicted,
        still_held=still_held,
        before_holds=before_diag["reasons"],
        after_holds=after_diag["reasons"],
        approved_fields=new_fields,
    )
