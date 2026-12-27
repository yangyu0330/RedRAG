"""Bind a customer's approved sources to one device and the authenticated request."""

from dataclasses import asdict, dataclass, replace
from datetime import date
import hmac

from redrag.core import answer_review as wire, grounding
from redrag.core.provenance import canonical
from redrag.sdk.answer_privacy import LocalModel
from redrag.sdk.ledger import LocalError, fingerprint, identifier

from .cloud import EFFORT, MODEL, OpenAIJudge
from .disclosure import DisclosureReview
from .faq import FAQIndex
from .fields import GRAMMAR_REVISION
from .narrative import (
    QUANTITY_REVISION, _COMPARE, _EXTRACT, _CHECK, _PARTS, _provider, _review_text, Candidates, PassageRule,
)
from .projection import _field_payload
from .review import Answer, Excerpt, Reviewer, Run, Stages
from .units import DIAGNOSTIC_REVISION


@dataclass(frozen=True, repr=False)
class LocalEvidence:
    """Short-lived, sensitive local record. Never send this object to RedRAG."""
    answer: Answer
    fields: object
    disclosure: object
    prose: object
    candidates: object
    disclosure_candidates: tuple | None


def _select(index, answer):
    if index is None:
        return None
    try:
        return index.entire_snapshot(answer) if len(index._items) <= 5 else index.search(answer)
    except LocalError as error:
        if str(error) != "unsupported_faq_query":
            raise
        return Candidates(answer.run, (), False, len(index._items), index._state)


def _stages(run, observation, catalog, entities, generated, retrieved):
    calls = [r["body"] for r in observation["receipts"] if r["body"]["kind"] == "model_use"]
    closure = observation["closure"]["body"] if observation.get("closure") else {}
    if (len(calls) != 1 or observation["rejected"] or not closure.get("completed")
            or not closure.get("flushed") or closure["calls"] != [calls[0]["call_id"]]):
        return None
    call = calls[0]
    if call["outcome"] == "cache_hit":
        return Stages(run, cache_hit=True)
    if not call["complete"] or call["outcome"] != "response" or not call["request"]:
        return None
    sent = []
    for fact in call["documents"]:
        # Only use receipts bound to a complete, unchanged catalog row. A
        # callback, search candidate or matching string is never sufficient.
        if fact["source"] is None or fact["transform"] != "exact":
            return None
        index = int(fact["source"])
        row = catalog._rows[index]
        if (entities[index] is None or fact["source_range"] != [0, len(row.text)]
                or len(row.text) > 16000 or not row.text.strip() or len(sent) >= 32):
            return None
        sent.append(Excerpt(row.key, entities[index], row.text))
    if len({x.ref for x in sent}) != len(sent):
        return None
    return Stages(run, tuple(sent), retrieved, generated, False)


def _summarize(prose):
    check = prose.countercheck
    extra = {} if check is None else dict(countercheck=dict(
        decision=check.decision, reason=check.reason, challenge=check.challenge))
    return dict(state=prose.state, kind=prose.kind, selection=prose.reference_selection,
                needs=[state for _, state in prose.needs], calls=prose.calls,
                uncovered=prose.uncovered_markers, unresolved_needs=prose.unresolved_needs,
                unresolved_claims=prose.unresolved_claims,
                claims=[dict(input=c.actual_input.label, business=c.business_candidates.label)
                        for c in prose.claims], **extra)


class LinkedReview:
    """One approved scope per user, tenant, source revision, entity and day.

    Reuse across runs on the same thread. source_entity maps an original source
    object to its business key using trusted metadata. Unknown mappings leave
    the actual-input axis unobserved. Optional FAQ excerpts must already be
    authorized and effective for this principal. No per-value rules required.
    """

    def __init__(self, *, project, collection, revision, subject, tenant_id, entity, effective, source_entity,
                 book=None, fields=(), rules=(), model=None, passages=None, expected_count=None,
                 max_calls=9, on_evidence=None, source_check=None, prose_rules=()):
        if (not callable(source_entity) or (on_evidence is not None and not callable(on_evidence))
                or (source_check is not None and not callable(source_check))
                or type(effective) is not date or not entity or not subject or type(rules) is not tuple
                or (book is None and (fields or rules or model is None))
                or (model is None and (passages is not None or expected_count is not None))
                or type(prose_rules) is not tuple or len(prose_rules) > 4096 or (prose_rules and model is None)
                or (model is not None and type(model) not in (LocalModel, OpenAIJudge))
                or type(max_calls) is not int or not 1 <= max_calls <= 9):
            raise LocalError("invalid_answer_review")
        self._tenant = None if tenant_id is None else identifier(tenant_id)
        self._scope = Run(project, collection, revision, "pending", "pending", "pending",
                          entity, effective, subject, "approved")
        self._reviewer = Reviewer(book, fields) if book is not None else None
        self._snapshot = None
        if book is not None:
            if not book.available or (book.project, book.collection, book.revision) != (project, collection, revision):
                raise LocalError("wrong_reference_scope")
            self._snapshot = book._snapshot
            if rules:
                DisclosureReview(book, fields, subject=subject, conditions="approved", rules=rules)
        self._source_entity, self._on_evidence = source_entity, on_evidence
        self._source_check = source_check
        self._rules, self._model, self._max_calls = rules, model, max_calls
        self._faq = self._seal = None
        self._pools, self._prose_rules = [], prose_rules
        self._closed = False
        if model is not None:
            self._faq = FAQIndex(run=self._scope, passages=passages, expected_count=expected_count)
            if prose_rules:
                try:
                    self._partition()
                except Exception:
                    self.close()
                    raise LocalError("invalid_prose_scope") from None

    def _partition(self):
        policy = {}
        for rule in self._prose_rules:
            if (type(rule) is not PassageRule or identifier(rule.group) in policy
                    or rule.sharing not in ("restricted", "shareable")):
                raise LocalError("invalid_prose_scope")
            policy[rule.group] = rule.sharing
        for role in ("restricted", "shareable"):
            # Partition before retrieval. A top-k result from the mixed index
            # cannot establish the absence of shared or restricted alternatives.
            rows = [r for r in self._faq._items if policy[r.group] == role]
            if not rows:
                self._pools.append(None)
            elif len(rows) == len(self._faq._items):
                self._pools.append(self._faq)
            else:
                self._pools.append(FAQIndex(run=self._scope, passages=rows, expected_count=len(rows)))

    def close(self):
        self._closed = True
        for index in (self._faq, *self._pools):
            if index is not None and not index._state.closed:
                index.close()
        self._on_evidence = self._seal = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _faq_binding(self, key):
        if self._faq is None:
            return None
        if self._faq._state.closed:
            raise LocalError("review_closed")
        tag = hmac.digest(key, b"faq-key", "sha256")
        if self._seal is None or self._seal[0] != tag:
            mac = hmac.new(key, b"answer-faq-1", "sha256")
            for item in self._faq._items:
                mac.update(canonical([item.ref, item.entity, item.text, item.group]))
            self._seal = (tag, mac.hexdigest())
        return self._seal[1]

    def _bind(self, device, catalog, sample):
        run = self._scope
        if not self._available():
            raise LocalError("review_source_changed")
        if (self._closed or device.project_id != run.project
                or sample["identity"] != dict(subject_id=run.subject, tenant_id=self._tenant)):
            raise LocalError("wrong_reference_scope")
        key = device.key("answer-review")
        book, fields = None, ()
        if self._reviewer:
            book, fields = self._reviewer.book, self._reviewer.grammar.fields
            if book._snapshot is not self._snapshot or not book.available:
                raise LocalError("review_source_changed")
        mode, model = "off", None
        if type(self._model) is LocalModel:
            mode, model = "local", [self._model.alias, self._model.revision]
        elif type(self._model) is OpenAIJudge:
            mode, model = "openai", [MODEL, EFFORT]
        try:
            entities = tuple(self._source_entity(row.original) for row in catalog._rows)
            for entity in entities:
                if entity is not None:
                    identifier(entity)
        except Exception:
            raise LocalError("invalid_source_scope") from None
        assessment = []
        if mode == "openai":
            assessment = ["grounding-1", grounding.REVIEW, grounding.REVIEW_SCHEMA,
                          grounding.CHALLENGE, grounding.CHALLENGE_SCHEMA]
        binding = fingerprint(key, wire.PLAN, [
            run.project, run.collection, run.revision, run.subject, self._tenant, run.entity,
            run.effective.isoformat(), sample["conditions"], entities, [asdict(f) for f in fields],
            [asdict(r) for r in self._rules], book._binding(key) if book else None,
            mode, model, self._faq_binding(key), self._max_calls,
            [asdict(r) for r in self._prose_rules],
            [_EXTRACT, _COMPARE, _PARTS, _CHECK, QUANTITY_REVISION] if self._faq else None,
        ] + ([GRAMMAR_REVISION, DIAGNOSTIC_REVISION] if fields else []) + assessment)
        plan = dict(format=wire.PLAN, binding=binding, fields=len(fields),
                    disclosure=bool(self._rules), prose=mode)
        if self._pools:
            plan["prose_disclosure"] = True
        if assessment:
            plan["countercheck"] = True
        return plan, entities

    def _available(self):
        try:
            return (not self._closed and (not self._reviewer or (self._reviewer.book.available
                    and self._snapshot is self._reviewer.book._snapshot))
                    and (self._source_check is None or self._source_check() is True))
        except Exception:
            return False

    def _finish(self, device, sample, catalog, observation, question, trace, completed, identity_check):
        result = dict(format=wire.RESULT, received=trace._answer_received)
        if not completed:
            return dict(result, status="interrupted")
        if trace._duplicate:
            return dict(result, status="duplicate")
        if trace._too_long:
            return dict(result, status="limit")
        try:
            spec, entities = self._bind(device, catalog, sample)
        except Exception:
            return dict(result, status="source_changed")

        def active():
            # Catalog checks source IDs, versions and text. A product/tenant key
            # in the original application's metadata can change independently.
            try:
                return (self._available() and identity_check() and catalog._unchanged()
                        and entities == tuple(self._source_entity(r.original) for r in catalog._rows))
            except Exception:
                return False

        if spec != sample["review"] or not active():
            return dict(result, status="source_changed")
        try:
            scope = observation["scope"]
            run = replace(self._scope, request=scope["request_id"], attempt=scope["attempt_id"],
                          conditions=spec["binding"], build=sample["app"])
            stage = _stages(run, observation, catalog, entities, trace._generation, trace._retrieved)
            answer = Answer(run, question, trace._final, stage, "returned" if trace._answer_seen else "missing")
            body = dict(result, status="reviewed", stage="unobserved" if stage is None
                        else "cached" if stage.cache_hit else "linked")
            fields = disclosure = prose = candidates = pools = None
            if self._reviewer:
                if self._rules:
                    rules = DisclosureReview(self._reviewer.book, self._reviewer.grammar.fields, subject=run.subject,
                                             conditions=run.conditions, rules=self._rules)
                    fields, disclosure = rules.review_with(self._reviewer, answer)
                else:
                    fields = self._reviewer.review(answer)
                # wire.valid_result below runs the same field validator against
                # the approved count, plus the receipt and disclosure constraints.
                body["fields"] = _field_payload(fields)
                if disclosure is not None:
                    body["disclosure"] = [
                        dict(form=r.form, question=r.question, coverage=r.coverage, restricted=len(r.restricted),
                             shareable=len(r.shareable), unmapped=len(r.unmapped)) for r in disclosure.items]
            if self._faq:
                # The approved index has no request-specific configuration.
                # Bind this selection to the signed request only after verifying
                # the complete source and device binding above.
                query = Answer(self._scope, answer.question, None, state="missing")
                def select(index):
                    batch = _select(index, query)
                    return replace(batch, run=run) if batch is not None else None
                candidates = select(self._faq)
                if self._pools:
                    pools = tuple(select(index) for index in self._pools)
                prose = _review_text(answer, candidates, self._max_calls, _provider(self._model),
                                     pools=pools, active=active, countercheck=spec.get("countercheck", False))
                body["prose"] = _summarize(prose)
                if pools:
                    body["prose_disclosure"] = [
                        dict(restricted=r.restricted.label, shareable=r.shareable.label,
                             question=r.question, subset=r.subset) for r in prose.disclosure]
            if not active():
                return dict(result, status="source_changed")
            if not wire.valid_result(body, spec, result["received"]):
                return dict(result, status="unavailable")
            if self._on_evidence:
                self._on_evidence(LocalEvidence(answer, fields, disclosure, prose, candidates, pools))
            if not active():
                return dict(result, status="source_changed")
            return body
        except Exception:
            # Optional review cannot erase signed, independently observed access evidence.
            return dict(result, status="unavailable")
