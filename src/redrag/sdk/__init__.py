"""Local RedRAG integration. The app owns authentication, retrieval and inference."""

from __future__ import annotations

from contextlib import contextmanager
import secrets
import time

from redrag.core.evidence import SCOPE_KEYS
from redrag.core.judge import fingerprint_conditions, fingerprint_question
from redrag.core.provenance import ProvenanceError
from redrag.sdk.catalog import Catalog
from redrag.sdk.ledger import Ledger, LocalError, fingerprint, identifier
from redrag.sdk.observation import ADAPTER, Observation
from redrag.sdk.policy import approve, assess, compare, recheck
from redrag.sdk.readiness import comparison_state, preflight, readiness


__all__ = ["Catalog", "LocalError", "Project", "preflight", "init"]


def init(app, *, config="redrag-project.json", **options):
    """Initialize one existing synchronous Python test app, without starting any requests."""
    from redrag.sdk.automatic import init as initialize
    return initialize(app, config=config, **options)


class Project:
    """Use Project() from the same app folder, or the id from the local web UI."""

    def __init__(self, project_id: str | None = None):
        self._ledger = Ledger(project_id)
        self.id = self._ledger.project_id

    @contextmanager
    def trace(self, *, account: str, tenant: str | None, question: str, catalog: Catalog | None = None,
              case: str | None = None, app_version: str | None = None, conditions: dict | None = None,
              baseline: str | None = None, require_comparison: bool = False):
        """Observe a single ordinary request, after authentication.

        account/tenant must be stable aliases supplied by the app's trusted
        authentication hook. Use tenant=None only for an app without tenants.
        No prompt or answer is persisted. Optional comparison references must
        come from the actual test setup, not from an expected outcome.
        """
        check = preflight(app_version=app_version, baseline=baseline, conditions=conditions)
        if require_comparison and not check["ready"]:
            raise LocalError("comparison_setup_required: " + ", ".join(check["missing"]))
        ledger = self._ledger
        identity = {"subject_id": identifier(account), "tenant_id": None if tenant is None else identifier(tenant)}
        if type(question) is not str or not 1 <= len(question) <= 8000:
            raise LocalError("invalid_question")
        if catalog is not None and type(catalog) is not Catalog:
            raise LocalError("invalid_catalog")
        profile = catalog._profile(ledger, ADAPTER) if catalog is not None else None
        qid = fingerprint_question(question, ledger.key("question"))
        case = identifier(case) if case is not None else "request-" + qid[:10]
        group = fingerprint(ledger.key("group"), "case", [case, identity])
        if conditions is None:
            # Only the local adapter scope is fixed. Full run comparison is
            # deliberately unavailable until the app supplies its settings.
            settings = fingerprint(ledger.key("settings"), "local-scope", ADAPTER)
        else:
            settings = fingerprint_conditions(conditions, ledger.key("settings"))
        scope = {field: secrets.token_hex(16) for field in SCOPE_KEYS}
        scope.update(project_id=self.id, target_id="local-sdk", identity_id=account, case_id=case)
        # Approvals are read at request entry, never after seeing its result.
        approval = ledger.approval(group)
        item = {
            "id": scope["run_id"], "group_id": group, "created": int(time.time()), "scope": scope,
            "case": case, "identity": identity, "question": qid, "conditions": settings,
            "app": identifier(app_version) if app_version is not None else None,
            "full_conditions": conditions is not None,
            "baseline": (fingerprint(ledger.key("baseline"), "start", identifier(baseline))
                         if baseline is not None and "baseline" not in check["missing"] else None),
            "dataset": profile.snapshot_digest if profile else None,
            "profile": profile.fingerprint if profile else None,
            "resources": [list(p) for p in sorted({row[1:3] for row in profile.sources})] if profile else [],
            "approval": approval["id"] if approval else None,
        }
        revision = approval["policy"]["revision"] if approval else "preview"
        run = Observation(ledger, item, question, catalog, revision)
        completed = False
        try:
            yield run
            completed = True
        finally:
            try:
                try:
                    envelope = run._finish(completed)
                except ProvenanceError:
                    envelope = None
                    item["signals"].append("observation_limit")
                assess(ledger, item, approval, profile, envelope)
                item["evidence"] = envelope
                item["source_profile"] = profile.to_dict() if profile else None
                ledger.append(item, reference=approval["prior"] if approval else None, compare=compare)
                run.result = self.report(item["id"])
            except Exception:
                # Never replace the host application's original exception.
                if completed:
                    raise LocalError("recording_failed") from None

    def record(self, run_id: str) -> dict:
        return self._ledger.get(run_id)

    def records(self, *, group_id: str | None = None, limit: int = 30) -> list[dict]:
        return self._ledger.recent(group_id=group_id, limit=limit)

    def latest(self, approval: str | None = None) -> str | None:
        return self._ledger.latest(approval)

    def current(self, record: dict) -> dict | None:
        return self._ledger.approval(record["group_id"])

    def suggested_permissions(self, record: dict) -> list[str] | None:
        return self._ledger.suggestion(record)

    def approve(self, run_id: str, permissions: dict, *, expected: str = ""):
        """Freeze decisions from an independent policy for future requests only."""
        sample = self.record(run_id)
        previous = self.current(sample)
        item = approve(sample, permissions, previous)
        self._ledger.set_approval(sample["group_id"], item, expected)
        return item["id"]

    def compare_next(self, run_id: str, *, expected: str):
        sample = self.record(run_id)
        item = recheck(sample, self.current(sample))
        self._ledger.set_approval(sample["group_id"], item, expected)
        return item["id"]

    def pause(self, run_id: str, *, expected: str):
        self._ledger.set_approval(self.record(run_id)["group_id"], None, expected)

    def report(self, run_id: str) -> dict:
        """Minimal, case-specific export. No private key, raw trace or model data."""
        record = self.record(run_id)
        fields = ("id", "case", "app", "created", "status", "coverage", "signals", "issues", "changes",
                  "observed", "findings", "complete", "comparison", "policy_revision", "policy_fingerprint")
        return {"format": "redrag-local-report-1", "boundaries": ["context_read", "model_use"],
                "readiness": readiness(record), "comparison_state": comparison_state(record),
                **{field: record[field] for field in fields}}
