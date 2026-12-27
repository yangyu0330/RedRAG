"""Bounded advice for an omitted or unexpected Korean unit.

Compare the digits on three independently selected records. Never construct a
business claim, pick an origin by value or repair a reply here. The local report
retains the original answer. Only this small set of codes can leave the device.
"""

from __future__ import annotations

from dataclasses import dataclass

DIAGNOSTIC_REVISION = "unit-observations-2"


@dataclass(frozen=True)
class UnitReview:
    final: str
    model: str
    reason: str
    business: str = "unknown"
    actual_input: str = "unknown"
    model_to_final: str = "unknown"
    source: str = "unknown"

    def codes(self):
        """Only the explicitly supported codes, even if new local evidence is added."""
        return {
            "final": self.final,
            "model": self.model,
            "reason": self.reason,
            "business": self.business,
            "input": self.actual_input,
            "model_to_final": self.model_to_final,
            "source": self.source,
        }


def _number_relation(a, b):
    return "equal" if a == b else "different"


def _link(ref, approved):
    if ref[0] != approved[0]:
        return "other_document"
    if ref[1] != approved[1]:
        return "other_version"
    return "same_part" if ref == approved else "other_part"


def inspect_units(grammar, book, answer, question, parsed, state, sources):
    """Only a single unqualified field and an exact integer can get this advice."""
    # A real final claim can produce a diagnostic only if a different,
    # observed model output lost or changed the unit before display.
    if parsed.claims and (
        state != "linked" or answer.stages.generated is None or answer.stages.generated == answer.final
    ):
        return None
    field = grammar.single_property(question)
    if not field:
        return None

    def observed(text):
        return grammar.scalar(text, field, entity=answer.run.entity, diagnose_repetition=True)

    final = observed(answer.final)
    if not final or parsed.refusals or parsed.clarifications:
        return None
    stage = answer.stages
    model = observed(stage.generated) if state == "linked" else None
    if final[0] == "explicit":
        # Keep real final claims, including real contradictions, intact when the
        # displayed response restored a unit that the original model text lacked.
        if (
            not model
            or model[0] == "explicit"
            or parsed.gaps
            or len(parsed.claims) != 1
            or parsed.claims[0].field != field
            or parsed.claims[0].value != final[1]
        ):
            return None
    elif parsed.claims or parsed.gaps != 1:
        return None

    def hold(reason):
        return UnitReview(final[0], model[0] if model else "unknown", reason)

    run = answer.run
    if not (run.subject and run.entity and run.effective and run.conditions):
        return hold("scope_missing")
    if state != "linked" or stage.cache_hit is not False:
        return hold("not_linked")
    if final[0] == "unexpected" or (model and model[0] == "unexpected"):
        return hold("unit_mismatch")
    if not model:
        return hold("model_unclear")
    if not stage.sent or len(stage.sent) != 1 or stage.sent[0].entity != run.entity:
        return hold("input_unclear")
    excerpt = stage.sent[0]
    row = grammar.scalar(grammar.scoped(excerpt.text, run.entity), field, require_label=True)
    if not row or row[0] != "explicit":
        return hold("input_unclear")
    # Resolve by the independent request binding, date and approved revision,
    # before doing any numeric comparisons. No fallback to another source.
    source = sources.get(field)
    if source is None:
        source = book.lookup(revision=run.revision, entity=run.entity, effective=run.effective, field=field)
    if source.state != "resolved" or len(source.refs) != 1:
        return hold("reference_unclear")
    link = _link(excerpt.ref, source.refs[0])
    if link == "same_part" and row[1] != source.value:
        return hold("source_binding")
    return UnitReview(
        final[0],
        model[0],
        "numbers_only",
        _number_relation(final[1], source.value),
        _number_relation(final[1], row[1]),
        _number_relation(final[1], model[1]),
        link,
    )
