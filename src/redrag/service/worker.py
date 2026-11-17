"""Bounded single-worker loop for a trusted local configuration provider.

The provider is operator code, not an API-supplied plugin. It supplies secrets
and questions in process memory; this module does not persist or log them.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hmac
import threading

from redrag.connector.client import Account, EvaluationKey, Target
from redrag.connector.transport import ConnectorError
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import fingerprint_conditions, fingerprint_question
from redrag.core.provenance import ObservationProfile
from redrag.service.runner import make_connector, run_case
from redrag.service.store import Store, StoreError, WorkerLease


@dataclass(frozen=True, repr=False)
class CaseInput:
    case_id: str
    account: Account
    question: str
    expected_versions: dict
    registrations: dict
    question_key: bytes
    conditions: dict
    conditions_key: bytes
    markers: dict | None = None
    evidence_wait_seconds: float = 5
    observation_key: bytes | None = None


@dataclass(frozen=True, repr=False)
class RunInput:
    target: Target
    cases: tuple[CaseInput, ...]
    evaluation: EvaluationKey | None = None


class LocalWorker:
    """Poll one DB queue using only run material supplied by trusted code."""

    def __init__(self, store: Store, resolve_run, *, poll_seconds: float = 0.2):
        if not isinstance(store, Store) or not callable(resolve_run) or type(poll_seconds) not in (int, float) or not 0.05 <= poll_seconds <= 10:
            raise StoreError("invalid_configuration")
        self._store = store
        self._resolve_run = resolve_run
        self._poll_seconds = poll_seconds

    def __repr__(self) -> str:
        return "<LocalWorker>"

    @staticmethod
    def _checked_inputs(spec: RunInput, plans) -> dict[str, CaseInput]:
        if not isinstance(spec, RunInput) or not isinstance(spec.target, Target) or type(spec.cases) is not tuple or not 1 <= len(spec.cases) <= 200 or any(not isinstance(case, CaseInput) for case in spec.cases):
            raise StoreError("invalid_configuration")
        if (spec.target.mode == "direct_v1") != isinstance(spec.evaluation, EvaluationKey):
            raise StoreError("invalid_configuration")
        by_id = {case.case_id: case for case in spec.cases}
        if len(by_id) != len(spec.cases) or set(by_id) != {plan.case_id for plan in plans}:
            raise StoreError("invalid_manifest")
        for plan in plans:
            case = by_id[plan.case_id]
            profile = ObservationProfile.from_dict(case.registrations["provenance"]) if "provenance" in case.registrations else None
            if (profile.fingerprint if profile else None) != plan.observation_profile or (profile is not None and (type(case.observation_key) is not bytes or len(case.observation_key) != 32 or case.observation_key in (case.question_key, case.conditions_key))):
                raise StoreError("invalid_manifest")
            if not isinstance(case.account, Account) or case.account.identity_id != plan.identity_id or type(case.question) is not str or not 1 <= len(case.question) <= 8000 or type(case.expected_versions) is not dict or tuple(case.expected_versions.get(key) for key in VERSION_KEYS) != plan.versions:
                raise StoreError("invalid_manifest")
            question = fingerprint_question(case.question, case.question_key)
            conditions = fingerprint_conditions(case.conditions, case.conditions_key)
            if not hmac.compare_digest(question, plan.question_fingerprint) or not hmac.compare_digest(conditions, plan.conditions_fingerprint):
                raise StoreError("invalid_manifest")
        return by_id

    def run_one(self, lease: WorkerLease, stop: threading.Event) -> bool:
        claimed = lease.claim()
        if claimed is None:
            return False
        project_id, target_id, run_id = (claimed[key] for key in ("project_id", "target_id", "run_id"))
        try:
            spec = deepcopy(self._resolve_run(project_id, target_id, run_id))
            plans, pending = lease.execution_plans(project_id, target_id, run_id)
            cases = self._checked_inputs(spec, plans)
            if not pending:
                raise StoreError("invalid_manifest")
            if stop.is_set():
                lease.interrupt(project_id, target_id, run_id)
                return True
            connector = make_connector(lease, project_id, target_id, run_id, spec.target)
            challenge_id = lease.publish_control_challenge(project_id, target_id, run_id, connector.challenge_value)
            while True:
                if stop.is_set():
                    lease.interrupt(project_id, target_id, run_id)
                    return True
                state = lease.control_challenge_state(project_id, target_id, run_id, challenge_id)
                if state == "ready":
                    break
                if state != "waiting":
                    lease.finish_without_success(project_id, target_id, run_id, reason="budget_exceeded")
                    return True
                stop.wait(self._poll_seconds)
            connector.verify_target_control()
            lease.close_control_challenge(project_id, target_id, run_id, challenge_id, verified=True)
            if spec.evaluation is not None:
                connector.verify_evaluation_separation(spec.evaluation)
            for case_id in pending:
                if stop.is_set():
                    lease.interrupt(project_id, target_id, run_id)
                    return True
                case = cases[case_id]
                result = run_case(lease, connector, case.account, case_id=case_id, question=case.question, expected_versions=case.expected_versions, registrations=case.registrations, question_key=case.question_key, conditions=case.conditions, conditions_key=case.conditions_key, markers=case.markers, evaluation=spec.evaluation, evidence_wait_seconds=case.evidence_wait_seconds, observation_key=case.observation_key)
                if result.get("execution") != "completed":
                    return True
            if self._store.get_run(project_id, run_id)["status"] == "running":
                raise StoreError("execution_incomplete")
        except Exception as exc:
            reason = "connector_error" if isinstance(exc, ConnectorError) else "worker_error"
            try:
                lease.finish_without_success(project_id, target_id, run_id, reason=reason)
            except Exception:
                raise StoreError("worker_state_unavailable") from None
        return True

    def serve(self, stop: threading.Event) -> None:
        if not isinstance(stop, threading.Event):
            raise StoreError("invalid_configuration")
        with self._store.worker() as lease:
            while not stop.is_set():
                if not self.run_one(lease, stop):
                    stop.wait(self._poll_seconds)
