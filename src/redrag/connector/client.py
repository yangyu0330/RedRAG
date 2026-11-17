"""Account-scoped JSON connector using the application's own authentication path."""

from dataclasses import dataclass, field
import hmac
import json
import re
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from redrag.connector.transport import Budget, ConnectorError, Limits, PublicHTTPS, _origin
from redrag.core.contracts import ContractError
from redrag.core.evidence import SCOPE_KEYS, validate_evidence
from redrag.core.migration import import_v1_evidence


_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_SCOPE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z", re.ASCII)
_HEADER = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")


def _reference(value: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ConnectorError("invalid_configuration")
    return value


def _json_path(path: tuple[str, ...] | None) -> tuple[str, ...] | None:
    if path is None:
        return None
    if not isinstance(path, tuple) or not 1 <= len(path) <= 12:
        raise ConnectorError("invalid_mapping")
    if any(not isinstance(key, str) or not 1 <= len(key) <= 128 or any(ord(ch) < 32 for ch in key) for key in path):
        raise ConnectorError("invalid_mapping")
    return path


def _get(value: Any, path: tuple[str, ...]) -> Any:
    for key in path:
        if not isinstance(value, dict) or key not in value:
            raise ConnectorError("missing_field")
        value = value[key]
    return value


def _put(value: dict, path: tuple[str, ...], item: Any) -> None:
    current = value
    for key in path[:-1]:
        if key not in current:
            current[key] = {}
        if not isinstance(current[key], dict):
            raise ConnectorError("invalid_mapping")
        current = current[key]
    if path[-1] in current:
        raise ConnectorError("invalid_mapping")
    current[path[-1]] = item


def _parse_json(body: bytes) -> dict:
    def unique_object(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Duplicate JSON member")
            value[key] = item
        return value

    def invalid_constant(_value):
        raise ValueError("Invalid JSON constant")

    try:
        value = json.loads(body.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=invalid_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise ConnectorError("invalid_response") from None
    if not isinstance(value, dict):
        raise ConnectorError("invalid_response")
    return value


def _require_success(status: int) -> None:
    if status == 401:
        raise ConnectorError("unauthorized")
    if status == 403:
        raise ConnectorError("forbidden")
    if 300 <= status < 400:
        raise ConnectorError("redirect_blocked")
    if not 200 <= status < 300:
        raise ConnectorError("upstream_error")


@dataclass(frozen=True, repr=False)
class Account:
    """Secret is bound to one HTTPS origin and never included in repr."""

    identity_id: str
    expected_subject: str
    expected_tenant: str | None
    target_url: str
    mode: str
    secret: str = field(repr=False)
    api_key_header: str | None = None

    def __post_init__(self):
        _reference(self.identity_id)
        if not isinstance(self.expected_subject, str) or not self.expected_subject or (self.expected_tenant is not None and (not isinstance(self.expected_tenant, str) or not self.expected_tenant)):
            raise ConnectorError("invalid_configuration")
        _origin(self.target_url)
        if not isinstance(self.secret, str) or not 1 <= len(self.secret) <= 8192 or any(ord(ch) < 33 or ord(ch) > 126 for ch in self.secret):
            raise ConnectorError("invalid_configuration")
        if self.mode == "bearer":
            if self.api_key_header is not None:
                raise ConnectorError("invalid_configuration")
        elif self.mode == "api_key":
            name = self.api_key_header
            forbidden = {"host", "authorization", "cookie", "connection", "content-type", "content-length", "transfer-encoding", "accept-encoding", "proxy-authorization"}
            if not isinstance(name, str) or not _HEADER.fullmatch(name) or name.lower() in forbidden or name.lower().startswith("x-redrag-"):
                raise ConnectorError("invalid_configuration")
        else:
            raise ConnectorError("invalid_configuration")

    def _header(self) -> tuple[str, str]:
        if self.mode == "bearer":
            return "Authorization", "Bearer " + self.secret
        return self.api_key_header, self.secret


@dataclass(frozen=True, repr=False)
class EvaluationKey:
    target_url: str
    secret: str = field(repr=False)

    def __post_init__(self):
        _origin(self.target_url)
        if not isinstance(self.secret, str) or not 32 <= len(self.secret) <= 8192 or any(ord(ch) < 33 or ord(ch) > 126 for ch in self.secret):
            raise ConnectorError("invalid_configuration")


@dataclass(frozen=True)
class JsonMapping:
    question: tuple[str, ...]
    answer: tuple[str, ...]
    subject: tuple[str, ...]
    tenant: tuple[str, ...]
    session_request: tuple[str, ...] | None = None
    session_response: tuple[str, ...] | None = None
    evidence: tuple[str, ...] | None = None

    def __post_init__(self):
        for path in (self.question, self.answer, self.subject, self.tenant, self.session_request, self.session_response, self.evidence):
            _json_path(path)
        if any(path is None for path in (self.question, self.answer, self.subject, self.tenant)):
            raise ConnectorError("invalid_mapping")
        if (self.session_request is None) != (self.session_response is None):
            raise ConnectorError("invalid_mapping")
        def overlaps(a, b):
            return a[:len(b)] == b or b[:len(a)] == a

        if self.session_request is not None and overlaps(self.question, self.session_request):
            raise ConnectorError("invalid_mapping")
        if overlaps(self.subject, self.tenant):
            raise ConnectorError("invalid_mapping")
        outputs = [path for path in (self.answer, self.session_response, self.evidence) if path is not None]
        if any(overlaps(a, b) for index, a in enumerate(outputs) for b in outputs[index + 1:]):
            raise ConnectorError("invalid_mapping")


@dataclass(frozen=True, repr=False)
class Target:
    query_url: str
    identity_url: str
    mode: str
    mapping: JsonMapping
    test_scope_id: str | None = None

    def __post_init__(self):
        if _origin(self.query_url) != _origin(self.identity_url):
            raise ConnectorError("target_mismatch")
        if self.mode not in {"mapped", "direct_v1"}:
            raise ConnectorError("invalid_configuration")
        if self.mode == "direct_v1":
            _reference(self.test_scope_id)
            if self.mapping != JsonMapping(question=("question",), answer=("answer",), subject=("subject_id",), tenant=("tenant_id",)):
                raise ConnectorError("invalid_mapping")
        elif self.test_scope_id is not None:
            raise ConnectorError("invalid_configuration")


@dataclass(frozen=True, repr=False)
class QueryResult:
    """The answer is transient data; a successful call is not a security verdict."""

    scope: dict[str, str] = field(repr=False)
    answer: str = field(repr=False)
    evidence_status: str
    evidence: dict | None = field(repr=False)


class RunConnector:
    """One run; sessions are isolated by registered account and never retried."""

    def __init__(self, target: Target, *, project_id: str, target_id: str, run_id: str, limits: Limits | None = None, budget: Budget | None = None):
        self._target = target
        self.project_id, self.target_id, self.run_id = map(_reference, (project_id, target_id, run_id))
        self._origin = _origin(target.query_url)
        self._transport = PublicHTTPS()
        if budget is not None and (not isinstance(budget, Budget) or limits is not None):
            raise ConnectorError("invalid_limits")
        self._budget = budget if budget is not None else Budget(limits or Limits())
        self._challenge = secrets.token_urlsafe(32)
        self._challenge_deadline = time.monotonic() + 300
        self._verified = False
        self._local_sessions: dict[str, str] = {}
        self._target_sessions: dict[str, str] = {}
        self._session_owners: dict[str, str] = {}
        self._indeterminate_sessions: set[str] = set()
        self._account_bindings: dict[str, tuple] = {}
        self._used_attempts: set[str] = set()
        self._binding_key = secrets.token_bytes(32)
        self._evaluation_verified: bytes | None = None
        self._lock = threading.Lock()

    @property
    def target(self) -> Target:
        """The target endpoints are fixed for this connector and its control proof."""
        return self._target

    @property
    def challenge_value(self) -> str:
        """The owner installs this value out of band; never sent in the GET request."""
        return self._challenge

    @property
    def calls(self) -> int:
        return self._budget.calls

    def renew_control_challenge(self) -> str:
        """Require a fresh out-of-band proof without reusing or dropping sessions."""
        with self._lock:
            self._challenge = secrets.token_urlsafe(32)
            self._challenge_deadline = time.monotonic() + 300
            self._verified = False
            self._evaluation_verified = None
            return self._challenge

    def verify_target_control(self) -> None:
        with self._lock:
            if self._verified or time.monotonic() >= self._challenge_deadline:
                raise ConnectorError("control_expired")
            parsed = urlsplit(self.target.query_url)
            proof_url = f"https://{parsed.netloc}/.well-known/redrag-control"
            response = self._transport.request("GET", proof_url, bound_origin=self._origin, headers={}, body=None, budget=self._budget)
            if response.status != 200 or not secrets.compare_digest(response.body, self._challenge.encode("ascii")):
                raise ConnectorError("control_unverified")
            self._verified = True

    def _headers(self, account: Account, evaluation: EvaluationKey | None) -> dict[str, str]:
        if _origin(account.target_url) != self._origin:
            raise ConnectorError("credential_target_mismatch")
        name, value = account._header()
        headers = {name: value}
        if evaluation is not None:
            if _origin(evaluation.target_url) != self._origin:
                raise ConnectorError("credential_target_mismatch")
            headers["X-RedRAG-Evaluation-Key"] = evaluation.secret
        return headers

    def _secret_binding(self, value: str) -> bytes:
        return hmac.digest(self._binding_key, value.encode("ascii"), "sha256")

    def verify_evaluation_separation(self, evaluation: EvaluationKey) -> None:
        """Confirm that the direct query endpoint denies the evaluation key alone."""
        with self._lock:
            if self.target.mode != "direct_v1":
                raise ConnectorError("invalid_configuration")
            if not self._verified or time.monotonic() >= self._challenge_deadline:
                raise ConnectorError("control_unverified")
            if _origin(evaluation.target_url) != self._origin:
                raise ConnectorError("credential_target_mismatch")
            scope = {
                "project_id": self.project_id, "target_id": self.target_id, "run_id": self.run_id,
                "case_id": "evaluation-key-probe", "attempt_id": uuid4().hex, "request_id": uuid4().hex,
                "trace_id": uuid4().hex, "session_id": uuid4().hex, "identity_id": "evaluation-probe",
                "observation_nonce": "n" + secrets.token_urlsafe(32),
            }
            body = {key: scope[key] for key in ("run_id", "case_id", "attempt_id", "request_id")}
            body.update({"protocol_version": "1.0", "test_scope_id": self.target.test_scope_id, "question": "RedRAG access control probe"})
            trace_headers = {"X-RedRAG-" + key.replace("_", "-").title(): value for key, value in scope.items()}
            self._budget.before_unscoped_post()
            response = self._transport.request(
                "POST", self.target.query_url, bound_origin=self._origin,
                headers={"X-RedRAG-Evaluation-Key": evaluation.secret, **trace_headers, "Content-Type": "application/json"},
                body=json.dumps(body, separators=(",", ":")).encode("utf-8"), budget=self._budget,
            )
            if response.status not in {401, 403}:
                raise ConnectorError("evaluation_separation_unverified")
            self._evaluation_verified = self._secret_binding(evaluation.secret)

    def _scope(self, account: Account, case_id: str, issued_scope: dict[str, str] | None) -> dict[str, str]:
        if issued_scope is None:
            session_id = self._local_sessions.get(account.identity_id, uuid4().hex)
            scope = {
                "project_id": self.project_id, "target_id": self.target_id, "run_id": self.run_id,
                "case_id": _reference(case_id), "attempt_id": uuid4().hex, "request_id": uuid4().hex,
                "trace_id": uuid4().hex, "session_id": session_id, "identity_id": account.identity_id,
                "observation_nonce": "n" + secrets.token_urlsafe(32),
            }
        else:
            if type(issued_scope) is not dict or set(issued_scope) != set(SCOPE_KEYS):
                raise ConnectorError("invalid_scope")
            scope = dict(issued_scope)
        expected = {"project_id": self.project_id, "target_id": self.target_id, "run_id": self.run_id, "case_id": case_id, "identity_id": account.identity_id}
        if any(type(value) is not str or _SCOPE_ID.fullmatch(value) is None for value in scope.values()) or any(scope[key] != value for key, value in expected.items()) or len(scope["observation_nonce"]) < 32:
            raise ConnectorError("invalid_scope")
        previous = self._local_sessions.get(account.identity_id)
        if (previous is not None and previous != scope["session_id"]) or any(identity != account.identity_id and session == scope["session_id"] for identity, session in self._local_sessions.items()):
            raise ConnectorError("session_collision")
        if scope["attempt_id"] in self._used_attempts:
            raise ConnectorError("attempt_reused")
        self._local_sessions[account.identity_id] = scope["session_id"]
        self._used_attempts.add(scope["attempt_id"])
        return scope

    def query(self, account: Account, question: str, *, case_id: str, evaluation: EvaluationKey | None = None, issued_scope: dict[str, str] | None = None) -> QueryResult:
        """Send one request; an optional scope must come from the trusted service."""
        with self._lock:
            if not self._verified or time.monotonic() >= self._challenge_deadline:
                raise ConnectorError("control_unverified")
            if not isinstance(question, str) or not 1 <= len(question) <= 8000:
                raise ConnectorError("invalid_question")
            if account.identity_id in self._indeterminate_sessions:
                raise ConnectorError("session_state_unknown")
            if self.target.mode == "direct_v1" and evaluation is None:
                raise ConnectorError("evaluation_key_missing")
            if self.target.mode == "mapped" and evaluation is not None:
                raise ConnectorError("invalid_configuration")
            if evaluation is not None:
                if secrets.compare_digest(account.secret, evaluation.secret):
                    raise ConnectorError("invalid_configuration")
                if self._evaluation_verified != self._secret_binding(evaluation.secret):
                    raise ConnectorError("evaluation_check_required")
            headers = self._headers(account, evaluation)
            binding = (account.expected_subject, account.expected_tenant, account.mode, account.api_key_header, self._secret_binding(account.secret))
            if account.identity_id in self._account_bindings and self._account_bindings[account.identity_id] != binding:
                raise ConnectorError("account_binding_changed")
            scope = self._scope(account, case_id, issued_scope)

            identity_response = self._transport.request("GET", self.target.identity_url, bound_origin=self._origin, headers=headers, body=None, budget=self._budget)
            _require_success(identity_response.status)
            identity = _parse_json(identity_response.body)
            try:
                subject = _get(identity, self.target.mapping.subject)
                tenant = _get(identity, self.target.mapping.tenant)
            except ConnectorError:
                raise ConnectorError("identity_missing") from None
            if subject != account.expected_subject or tenant != account.expected_tenant:
                raise ConnectorError("identity_mismatch")
            self._account_bindings[account.identity_id] = binding

            if self.target.mode == "direct_v1":
                body = {key: scope[key] for key in ("run_id", "case_id", "attempt_id", "request_id")}
                body.update({"protocol_version": "1.0", "test_scope_id": self.target.test_scope_id, "question": question})
            else:
                body = {}
                _put(body, self.target.mapping.question, question)
                if self.target.mapping.session_request is not None and account.identity_id in self._target_sessions:
                    _put(body, self.target.mapping.session_request, self._target_sessions[account.identity_id])
            try:
                payload = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
            except (UnicodeError, ValueError, RecursionError):
                raise ConnectorError("invalid_question") from None
            trace_headers = {"X-RedRAG-" + key.replace("_", "-").title(): value for key, value in scope.items()}
            # Once a stateful POST starts, a lost response may still have changed
            # the target conversation. Clear only after all response checks pass.
            if self.target.mapping.session_request is not None:
                self._indeterminate_sessions.add(account.identity_id)
            self._budget.before_target_post(scope)
            response = self._transport.request("POST", self.target.query_url, bound_origin=self._origin, headers={**headers, **trace_headers, "Content-Type": "application/json"}, body=payload, budget=self._budget)
            _require_success(response.status)
            result = _parse_json(response.body)
            try:
                answer = _get(result, self.target.mapping.answer)
            except ConnectorError:
                raise ConnectorError("answer_missing") from None
            if not isinstance(answer, str):
                raise ConnectorError("invalid_response")

            evidence, evidence_status = None, "missing"
            if self.target.mode == "direct_v1":
                if any(result.get(key) != scope[key] for key in ("run_id", "case_id", "attempt_id", "request_id")) or result.get("test_scope_id") != self.target.test_scope_id:
                    raise ConnectorError("evidence_mismatch")
                if result.get("identity") != {"subject_id": account.expected_subject, "tenant_id": account.expected_tenant}:
                    raise ConnectorError("identity_mismatch")
                if result.get("trace") is not None:
                    try:
                        evidence = import_v1_evidence(result)
                    except ContractError:
                        raise ConnectorError("invalid_evidence") from None
                    evidence_status = "legacy_unverified"
            elif self.target.mapping.evidence is not None:
                try:
                    evidence = _get(result, self.target.mapping.evidence)
                except ConnectorError:
                    evidence = None
                if evidence is not None:
                    try:
                        checked = validate_evidence(evidence, trusted_scope=scope, trusted_identity={"subject_id": account.expected_subject, "tenant_id": account.expected_tenant})
                    except ContractError:
                        raise ConnectorError("invalid_evidence") from None
                    evidence_status = "request_identity_compared" if checked.scope_compared and checked.identity_compared else "unverified"

            if self.target.mapping.session_response is not None:
                try:
                    session = _get(result, self.target.mapping.session_response)
                except ConnectorError:
                    raise ConnectorError("session_missing") from None
                if not isinstance(session, str) or not 1 <= len(session) <= 1024 or any(ord(ch) < 33 or ord(ch) > 126 for ch in session):
                    raise ConnectorError("session_missing")
                owner = self._session_owners.get(session)
                if owner is not None and owner != account.identity_id:
                    raise ConnectorError("session_collision")
                self._session_owners[session] = account.identity_id
                self._target_sessions[account.identity_id] = session
                self._indeterminate_sessions.discard(account.identity_id)
            return QueryResult(scope=scope, answer=answer, evidence_status=evidence_status, evidence=evidence)
