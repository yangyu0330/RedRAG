"""Trusted, bounded connector-to-judge composition for one planned case.

The operator must provide the target control proof and trusted configuration.
This module does not start an autonomous worker service or secret manager.
"""

from __future__ import annotations

from dataclasses import replace
import hashlib
import hmac
import json
import secrets
import time

from redrag.connector.client import Account, EvaluationKey, RunConnector, Target
from redrag.connector.transport import Budget, ConnectorError, Limits
from redrag.service.store import StoreError, WorkerLease, _id, _target_hash


class _DurableBudget(Budget):
    """Reserve every attempted outbound call before the transport sends it."""

    def __init__(self, lease: WorkerLease, project_id: str, target_id: str, run_id: str, limits: Limits):
        super().__init__(limits)
        self._lease = lease
        self._scope = (project_id, target_id, run_id)

    def claim(self) -> float:
        deadline = super().claim()
        try:
            self._lease.reserve_call(*self._scope)
        except StoreError:
            raise ConnectorError("call_limit") from None
        except Exception:
            raise ConnectorError("budget_unavailable") from None
        return deadline

    def before_target_post(self, scope: dict[str, str]) -> None:
        if (scope.get("project_id"), scope.get("target_id"), scope.get("run_id")) != self._scope:
            raise ConnectorError("invalid_scope")
        try:
            self._lease.mark_target_post(scope)
        except Exception:
            raise ConnectorError("budget_unavailable") from None

    def before_unscoped_post(self) -> None:
        try:
            self._lease.mark_unscoped_post(*self._scope)
        except Exception:
            raise ConnectorError("budget_unavailable") from None


def make_connector(lease: WorkerLease, project_id: str, target_id: str, run_id: str, target: Target, *, limits: Limits | None = None) -> RunConnector:
    """Bind the registered target and persistent budget before control proof."""
    lease._check()
    project_id, target_id, run_id = map(_id, (project_id, target_id, run_id))
    digest = _target_hash(target)
    started = time.monotonic()
    with lease._store._connect() as db:
        row = db.execute("SELECT r.status,r.call_limit,r.run_seconds,extract(epoch FROM (r.deadline_at - clock_timestamp())) AS remaining,t.target_config_hash FROM redrag.runs r JOIN redrag.targets t USING(project_id,target_id) WHERE r.project_id=%s AND r.target_id=%s AND r.run_id=%s", (project_id, target_id, run_id)).fetchone()
    if row is None:
        raise StoreError("not_found")
    remaining = float(row["remaining"] or 0) - (time.monotonic() - started)
    if row["status"] != "running" or remaining <= 0:
        raise StoreError("invalid_state")
    if row["target_config_hash"] is None or not secrets.compare_digest(bytes(row["target_config_hash"]), digest):
        raise StoreError("target_mismatch")
    if limits is None:
        limits = Limits(max_calls=row["call_limit"], run_seconds=min(row["run_seconds"], remaining))
    if not isinstance(limits, Limits) or limits.max_calls > row["call_limit"] or limits.run_seconds > row["run_seconds"]:
        raise StoreError("invalid_budget")
    limits = replace(limits, run_seconds=min(limits.run_seconds, remaining))
    budget = _DurableBudget(lease, project_id, target_id, run_id, limits)
    return RunConnector(target, project_id=project_id, target_id=target_id, run_id=run_id, budget=budget)


def run_case(lease: WorkerLease, connector: RunConnector, account: Account, *, case_id: str, question: str, expected_versions: dict, registrations: dict, question_key: bytes, conditions: dict, conditions_key: bytes, markers: dict | None = None, evaluation: EvaluationKey | None = None, evidence_wait_seconds: float = 5, observation_key: bytes | None = None) -> dict:
    """Run one predeclared case; unsuccessful calls never manufacture a pass."""
    if not isinstance(connector, RunConnector) or not isinstance(connector._budget, _DurableBudget) or connector._budget._lease is not lease or connector._budget._scope != (connector.project_id, connector.target_id, connector.run_id):
        raise StoreError("invalid_configuration")
    project_id, target_id, run_id = connector._budget._scope
    if not isinstance(account, Account):
        raise StoreError("invalid_configuration")
    if type(evidence_wait_seconds) not in (int, float) or not 0 <= evidence_wait_seconds <= 30:
        raise StoreError("invalid_configuration")
    if type(question_key) is not bytes or len(question_key) < 32:
        raise StoreError("invalid_configuration")
    bound = json.dumps([account.mode, account.api_key_header, account.target_url, account.secret], ensure_ascii=True, separators=(",", ":")).encode("ascii")
    credential_binding = hmac.new(question_key, b"redrag-credential-v1\0" + bound, hashlib.sha256).hexdigest()
    scope = lease.open_attempt(project_id, target_id, run_id, case_id, account.identity_id, expected_identity={"subject_id": account.expected_subject, "tenant_id": account.expected_tenant}, expected_versions=expected_versions, registrations=registrations, credential_binding=credential_binding)
    failure = None
    try:
        result = connector.query(account, question, case_id=case_id, evaluation=evaluation, issued_scope=scope)
    except ConnectorError as exc:
        failure = "budget_exceeded" if exc.code == "call_limit" else "worker_error" if exc.code == "budget_unavailable" else "connector_error"
    except Exception:
        failure = "connector_error"
    if failure is not None:
        status = lease.finish_without_success(project_id, target_id, run_id, reason=failure)
        return {"execution": status, "reason": "cancelled" if status == "cancelled" else failure}
    try:
        deadline = time.monotonic() + evidence_wait_seconds
        while True:
            state = lease.evidence_state(project_id, target_id, run_id, scope["attempt_id"])
            if state != "pending" or time.monotonic() >= deadline:
                break
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
        if state == "closed":
            status = lease.finish_without_success(project_id, target_id, run_id, reason="budget_exceeded")
            return {"execution": status, "reason": "cancelled" if status == "cancelled" else "budget_exceeded"}
        return lease.finish_case(project_id, target_id, run_id, scope["attempt_id"], response=result, account=account, question=question, question_key=question_key, conditions=conditions, conditions_key=conditions_key, markers=markers, observation_key=observation_key)
    except Exception:
        try:
            status = lease.finish_without_success(project_id, target_id, run_id, reason="judge_error")
        except Exception:
            raise StoreError("execution_incomplete") from None
        return {"execution": status, "reason": "cancelled" if status == "cancelled" else "judge_error"}
