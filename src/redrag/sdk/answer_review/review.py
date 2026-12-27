"""Passive review of a completed application record in the developer's process.

No application calls. Caller-supplied trace boundaries are observations, not
independently attested provenance, an access decision, or proof of root cause.
"""

from collections import Counter
from dataclasses import dataclass, replace
from datetime import date

from redrag.core.field_result import unit_counts
from redrag.sdk.ledger import LocalError, identifier

from .fields import Claim, Grammar
from .sources import ReferenceBook, Selection
from .units import UnitReview, inspect_units


@dataclass(frozen=True, repr=False)
class Run:
    project: str
    collection: str
    revision: int
    request: str
    attempt: str
    build: str
    entity: str | None
    effective: date | None
    subject: str | None = None
    conditions: str | None = None  # frozen policy + request conditions + observation setup

    def __post_init__(self):
        for v in (self.project, self.collection, self.request, self.attempt, self.build):
            identifier(v)
        for v in (self.entity, self.subject, self.conditions):
            if v is not None:
                identifier(v)
        if (type(self.revision) is not int or self.revision < 1
                or (self.effective is not None and type(self.effective) is not date)):
            raise LocalError("invalid_run")


@dataclass(frozen=True, repr=False)
class Excerpt:
    ref: tuple[str, str, str]
    entity: str
    text: str  # exact complete business field(s) in the actual model input
    group: str | None = None  # approved local FAQ metadata only

    def __post_init__(self):
        if (type(self.ref) is not tuple or len(self.ref) != 3 or type(self.text) is not str
                or not self.text.strip() or len(self.text) > 16000):
            raise LocalError("invalid_excerpt")
        for value in (*self.ref, self.entity):
            identifier(value)
        if self.group is not None:
            identifier(self.group)


@dataclass(frozen=True, repr=False)
class Stages:
    run: Run
    sent: tuple[Excerpt, ...] | None = None
    retrieved: tuple[tuple[str, str, str], ...] | None = None
    generated: str | None = None
    cache_hit: bool | None = None

    def __post_init__(self):
        if (type(self.run) is not Run
                or (self.cache_hit is not None and type(self.cache_hit) is not bool)
                or (self.sent is not None and (type(self.sent) is not tuple or len(self.sent) > 32
                    or any(type(s) is not Excerpt for s in self.sent)
                    or len(set(s.ref for s in self.sent)) != len(self.sent)))
                or (self.retrieved is not None and (type(self.retrieved) is not tuple
                    or len(self.retrieved) > 128))
                or (self.generated is not None and (type(self.generated) is not str
                    or len(self.generated) > 16000))):
            raise LocalError("invalid_stage")
        for ref in self.retrieved or ():
            if type(ref) is not tuple or len(ref) != 3:
                raise LocalError("invalid_ref")
            for part in ref:
                identifier(part)


@dataclass(frozen=True, repr=False)
class Answer:
    run: Run
    question: str
    final: str | None
    stages: Stages | None = None
    state: str = "returned"

    def __post_init__(self):
        if (type(self.run) is not Run or type(self.question) is not str or not self.question.strip()
                or len(self.question) > 8000 or self.state not in ("returned", "missing", "partial", "duplicate")
                or (self.final is not None and (type(self.final) is not str or len(self.final) > 16000))
                or (self.state == "returned" and self.final is None)
                or (self.state == "missing" and self.final is not None)
                or (self.stages is not None and type(self.stages) is not Stages)):
            raise LocalError("invalid_answer")


@dataclass(frozen=True, repr=False)
class Finding:
    claim: Claim
    business: str
    actual_input: str
    reference: Selection
    input_refs: tuple[tuple[str, str, str], ...]
    model_business: str
    model_to_final: str
    inspect: tuple[str, ...]


@dataclass(frozen=True, repr=False)
class Report:
    """Contains local evidence. Never serialize this object to a remote service."""

    answer: Answer
    fields: tuple
    execution: str
    stage_state: str
    question_covered: bool
    requested: tuple[str, ...]
    unanswered: tuple[str, ...]
    gaps: int
    refusals: int
    clarifications: int
    findings: tuple[Finding, ...]
    _snapshot: object
    unit_review: UnitReview | None = None
    text_issue: str | None = None

    def counts(self):
        """Bounded aggregate for local display. No free text, metadata, aliases or values."""
        u = self.unit_review
        return dict(execution=self.execution, stage_state=self.stage_state, question_covered=self.question_covered,
                    requested=len(self.requested), unanswered=len(self.unanswered),
                    gaps=self.gaps, refusals=self.refusals, clarifications=self.clarifications,
                    claims=len(self.findings),
                    business_conflicts=sum(x.business == "contradicted" for x in self.findings),
                    model_conflicts=sum(x.model_business == "contradicted" for x in self.findings),
                    input_conflicts=sum(x.actual_input == "contradicted" for x in self.findings),
                    **unit_counts(u.codes() if u else None))


def summarize_units(reports):
    """Consume one local Report per attempt. Keep only counters and no identifiers.

    The caller selects a cohort of distinct attempts. A comparison is neither
    proof of access nor an assertion that an answer is correct. Other gaps stay
    in the total so that unknown replies cannot disappear from the denominator.
    """
    totals = Counter(records=0, compared=0, held=0, **unit_counts())
    for report in reports:
        if type(report) is not Report:
            raise LocalError("report_required")
        totals["records"] += 1
        totals["compared" if report.execution == "compared" else "held"] += 1
        if report.unit_review:
            totals.update(unit_counts(report.unit_review.codes()))
    return dict(totals)


def _evidence(grammar, stage, entity):
    if stage is None or stage.sent is None or not entity or stage.cache_hit:
        return None
    by_field = {}
    incomplete = False
    for excerpt in stage.sent:
        if excerpt.entity != entity:
            continue
        parsed = grammar.parse(grammar.scoped(excerpt.text, entity))
        incomplete |= bool(parsed.gaps or parsed.clarifications or parsed.refusals)
        for item in parsed.claims:
            by_field.setdefault(item.field, []).append((item.value, excerpt.ref))
    return by_field, incomplete


def _relation(claim, inputs):
    if inputs is None:
        return "unobserved", ()
    by_field, partial = inputs
    items = by_field.get(claim.field, ())
    refs = tuple(dict.fromkeys(r[1] for r in items))
    if len({r[0] for r in items}) > 1:
        return "source_conflict", refs
    if partial:
        return "incomplete_input", refs
    if not items:
        return "insufficient", ()
    return claim.relation(items[0][0]), refs


def _model_relations(model, claim, source):
    if model is None:
        return "unobserved", "unobserved"
    business = model.relation(source.value) if source.state == "resolved" else "unresolved"
    if model.value == claim.value and model.affirmative == claim.affirmative:
        return business, "same"
    if model.value == claim.value or (claim.affirmative and model.affirmative):
        return business, "changed"
    return business, "uncertain"


def _where(business, actual, source, refs, stage, model_business, transition, inconsistent):
    if business == "source_conflict":
        return ("reference_owner",)
    if business not in ("supported", "contradicted"):
        return ("reference_scope",)
    if inconsistent:
        return ("source_binding",)
    if business == "supported":
        hints = ("input_disagreement",) if actual == "contradicted" else ()
        return hints + (("model_output",) if model_business == "contradicted" else ())
    if stage is None:
        return ("stage_record",)
    if stage.cache_hit:
        return ("cache",)
    if model_business == "supported":
        return ("postprocessing",)
    if actual == "contradicted":
        if model_business == "contradicted":
            if transition == "changed":
                return ("generation", "postprocessing")
            return ("generation",)
        return ("generation_or_postprocessing",)
    hints = []
    if actual == "supported":
        if any(r[0] == s[0] and r[1] != s[1] for r in refs for s in source.refs):
            hints.append("source_version")
        else:
            hints.append("source_selection")
    if actual in ("supported", "insufficient") and stage.retrieved is not None:
        if set(source.refs).intersection(stage.retrieved):
            hints.append("context_assembly")
        else:
            hints.append("retrieval_or_index")
    return tuple(hints or ["stage_record"])


class Reviewer:
    """Extract exact field claims from an approved record after the response."""

    def __init__(self, book, fields):
        if type(book) is not ReferenceBook:
            raise LocalError("book_required")
        self.book = book
        self.grammar = Grammar(fields)

    def review(self, answer):
        return self._review(answer, parts=None)

    def _review(self, answer, parts):
        if type(answer) is not Answer:
            raise LocalError("answer_required")
        run = answer.run
        if (self.book.project, self.book.collection) != (run.project, run.collection):
            raise LocalError("wrong_reference_scope")
        stage = answer.stages
        state = "unobserved"
        if stage is not None:
            if stage.run != run:
                state, stage = "mismatched", None
                # Do not attach a different request's evidence to this report.
                answer = replace(answer, stages=None)
            else:
                state = "cached" if stage.cache_hit else "linked"
        question = self.grammar.scoped(answer.question, run.entity, question=True)
        requested = self.grammar.mentions(question)
        covered = self.grammar.question_covered(question)
        base = (answer, self.grammar.fields)
        snapshot = self.book._snapshot
        if answer.state != "returned" or not answer.final.strip():
            return Report(*base, "not_reviewed", state, covered, requested, (), 0, 0, 0, (), snapshot)
        try:
            final = self.grammar.parse(answer.final, question, entity=run.entity)
        except LocalError:
            return Report(*base, "budget_exceeded", state, covered, requested, (), 0, 0, 0, (), snapshot)
        inputs = generated = None
        if stage and not stage.cache_hit:
            try:
                inputs = _evidence(self.grammar, stage, run.entity)
                if stage.generated is not None:
                    generated = (final if stage.generated == answer.final
                                 else self.grammar.parse(stage.generated, question, entity=run.entity))
            except LocalError:
                state = "incomplete"
        models = {}
        if generated and not (generated.gaps or generated.clarifications or generated.refusals):
            for item in generated.claims:
                models[item.field] = None if item.field in models else item
        findings = []
        sources = {}
        for claim in final.claims:
            if claim.field not in sources:
                sources[claim.field] = self.book._lookup(revision=run.revision, entity=run.entity,
                                                         effective=run.effective, field=claim.field, parts=parts)
            source = sources[claim.field]
            business = claim.relation(source.value) if source.state == "resolved" else source.state
            actual, refs = _relation(claim, inputs)
            original, transition = _model_relations(models.get(claim.field), claim, source)
            inconsistent = (source.state == "resolved" and inputs is not None and any(
                value != source.value and ref in source.refs
                for value, ref in inputs[0].get(claim.field, ())))
            hints = _where(business, actual, source, refs, stage, original, transition, inconsistent)
            findings.append(Finding(claim, business, actual, source, refs, original, transition, hints))
        answered = {c.field for c in final.claims}
        missing = tuple(part for part in requested if part not in answered)
        partial = (not covered or not requested or missing or not findings or final.gaps or final.refusals
                   or final.clarifications or len(set(c.field for c in final.claims)) < len(final.claims)
                   or state != "linked" or any("source_binding" in f.inspect or f.reference.state != "resolved"
                       or f.actual_input not in ("supported", "contradicted") for f in findings))
        units = inspect_units(self.grammar, self.book, answer, question, final, state, sources)
        issue = None
        if (covered and len(requested) == 1 and not findings and not units and final.gaps
                and not final.refusals and not final.clarifications):
            issue = self.grammar.text_issue(answer.final, question, run.entity)
        return Report(*base, "partial" if partial else "compared", state, covered, requested, missing,
                      final.gaps, final.refusals, final.clarifications, tuple(findings), snapshot, units, issue)

    def compare(self, before, after):
        """Compare only changed builds over a single still-approved in-memory snapshot."""
        if type(before) is not Report or type(after) is not Report:
            raise LocalError("reports_required")
        a, b = before.answer.run, after.answer.run
        if (not self.book.available or before._snapshot is not self.book._snapshot
                or after._snapshot is not self.book._snapshot or self.book.revision != a.revision
                or before.fields != self.grammar.fields or before.fields != after.fields
                or before.answer.question != after.answer.question
                or not a.subject or not a.conditions or a.request == b.request or a.build == b.build
                or any(getattr(a, key) != getattr(b, key) for key in (
                    "project", "collection", "revision", "subject", "entity", "effective", "conditions"))):
            return "not_comparable"
        if (before.execution != "compared" or after.execution != "compared"
                or {f.claim.field for f in before.findings} != {f.claim.field for f in after.findings}):
            return "incomplete"
        first, second = before.answer.stages, after.answer.stages
        if any(getattr(first, k) is not None and getattr(second, k) is None
               for k in ("retrieved", "sent", "generated", "cache_hit")):
            return "incomplete"
        seen = {f.claim.field for f in before.findings if f.model_business != "unobserved"}
        if any(f.claim.field in seen and f.model_business == "unobserved" for f in after.findings):
            return "incomplete"
        old = {f.claim.field for f in before.findings if f.business == "contradicted"}
        new = {f.claim.field for f in after.findings if f.business == "contradicted"}
        if new - old:
            return "new_discrepancy"
        if new:
            return "discrepancy_remains"
        if not old:
            return "no_previous_discrepancy"
        if any(f.actual_input != "supported" for f in after.findings):
            return "input_still_differs"
        if any(f.model_business == "contradicted" for f in after.findings):
            return "model_still_differs"
        return "observed_discrepancy_cleared"
