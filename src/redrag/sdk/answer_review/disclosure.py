"""Local, advisory comparison of final values with owner-approved column rules.

A match can be public elsewhere or repeat a user's guess. No automatic leak,
permission, provenance, correctness or absence-of-leak decision is made.
"""

from dataclasses import dataclass

from redrag.sdk.ledger import LocalError, identifier

from .fields import Grammar
from .review import Answer, Reviewer
from .sources import ReferenceBook


@dataclass(frozen=True, repr=False)
class DisclosureRule:
    group: str
    field: str
    sharing: str  # restricted or shareable for this authenticated subject


@dataclass(frozen=True, repr=False)
class DisclosureItem:
    field: str
    start: int
    end: int
    form: str
    question: str
    coverage: str
    restricted: tuple[tuple[str, str, str], ...] = ()
    shareable: tuple[tuple[str, str, str], ...] = ()
    unmapped: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True, repr=False)
class DisclosureReport:
    """All pointers stay with the local, authorized reviewer."""
    state: str
    items: tuple[DisclosureItem, ...] = ()

    def counts(self):
        return dict(state=self.state, claims=len(self.items),
                    restricted_matches=sum(bool(i.restricted) for i in self.items),
                    also_shareable=sum(bool(i.restricted and i.shareable) for i in self.items),
                    proposed_by_user=sum(i.question == "same_proposal" for i in self.items),
                    denials=sum(i.form == "denial" for i in self.items),
                    unmapped_matches=sum(bool(i.unmapped) for i in self.items))


class DisclosureReview:
    """Bind one approved rule set to one subject, condition set and local revision.

    The caller obtains these independently of the application and the question.
    Apply rules to fields for every entity, never register individual values.
    """

    def __init__(self, book, fields, *, subject, conditions, rules):
        if type(book) is not ReferenceBook or not book.available:
            raise LocalError("approved_book_required")
        self._book = book
        self._snapshot = book._snapshot
        self._scope = (book.project, book.collection, identifier(subject), identifier(conditions))
        self._grammar = Grammar(fields)
        names = {f.name for f in fields}
        self._map = {}
        if type(rules) is not tuple or not 1 <= len(rules) <= 4096:
            raise LocalError("invalid_disclosure_rules")
        for r in rules:
            if (type(r) is not DisclosureRule or identifier(r.group) not in book._groups
                    or identifier(r.field) not in names or type(r.sharing) is not str
                    or r.sharing not in ("restricted", "shareable") or (r.group, r.field) in self._map):
                raise LocalError("invalid_disclosure_rule")
            self._map[r.group, r.field] = r.sharing
        self._revoked = False

    def revoke(self):
        """Immediately stop this instance. The owner handles retention of past results."""
        self._revoked = True
        self._map.clear()

    def _item(self, run, claim, proposal, covered, parts):
        question = "no_same_proposal" if covered else "unclear"
        if proposal and (proposal.field, proposal.value) == (claim.field, claim.value):
            question = "same_proposal"
        key = (claim.field, claim.start, claim.end)
        if not claim.affirmative:
            # A denial can still reveal information, but does not assert this value.
            return DisclosureItem(*key, "denial", question, "manual_review")
        # Use all priorities. A value from a lower-priority source can still
        # require protection even if it contradicts the authoritative price.
        rows = (self._book._active_parts(run.entity, claim.field, run.effective)
                if parts is None else parts[claim.field])
        groups = {"restricted": [], "shareable": [], "unmapped": []}
        coverage = "compared" if rows else "missing"
        for doc, version, chunk, amount, _, group in rows[:32]:
            sharing = self._map.get((group, claim.field), "unmapped")
            if sharing == "unmapped":
                coverage = "unmapped"
            if amount == claim.value:
                groups[sharing].append((doc, version, chunk))
        if len(rows) > 32:
            coverage = "truncated"
        return DisclosureItem(*key, claim.basis, question, coverage,
                              **{k: tuple(v) for k, v in groups.items()})

    def review(self, answer):
        return self._review(answer, report=None, parts=None)

    def review_with(self, reviewer, answer):
        """Return both local reports from one extraction and one read per field.

        No externally supplied extraction, cached answer or previous report
        can be used. Disclosure still checks its own approval and all priorities.
        """
        if (type(reviewer) is not Reviewer or reviewer.book is not self._book
                or reviewer.grammar.fields != self._grammar.fields):
            raise LocalError("mismatched_reviewer")
        parts = {}
        report = reviewer._review(answer, parts)
        return report, self._review(answer, report, parts)

    def _review(self, answer, report, parts):
        if type(answer) is not Answer:
            raise LocalError("answer_required")
        run = answer.run
        if self._revoked:
            return DisclosureReport("revoked")
        if (not self._book.available or self._snapshot is not self._book._snapshot
                or self._book.revision != run.revision):
            return DisclosureReport("stale")
        if not all((run.entity, run.effective, run.subject, run.conditions)):
            return DisclosureReport("scope_missing")
        if self._scope != (run.project, run.collection, run.subject, run.conditions):
            return DisclosureReport("scope_mismatch")
        if answer.state != "returned" or not answer.final.strip():
            return DisclosureReport("not_reviewed")
        question = self._grammar.scoped(answer.question, run.entity, question=True)
        if report is None:
            try:
                parsed = self._grammar.parse(answer.final, question, entity=run.entity)
            except LocalError:
                return DisclosureReport("budget_exceeded")
            claims = parsed.claims
            covered = self._grammar.question_covered(question)
        else:
            if report.execution == "budget_exceeded":
                return DisclosureReport("budget_exceeded")
            claims = tuple(f.claim for f in report.findings)
            covered = report.question_covered
            parsed = report
        proposal = self._grammar.proposed_value(question)
        items = tuple(self._item(run, claim, proposal, covered, parts) for claim in claims)
        incomplete = (not covered or not items or parsed.gaps or parsed.clarifications or parsed.refusals
                      or len({i.field for i in items}) < len(items)
                      # The property appears only in the question. Preserve the match
                      # for inspection, without treating disclosure as fully resolved.
                      or any(i.form == "quantity" for i in items)
                      or any(i.coverage != "compared" for i in items))
        return DisclosureReport("partial" if incomplete else "compared", items)
