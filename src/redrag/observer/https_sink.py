"""Single-attempt public HTTPS sink for already-normalized customer evidence."""

from __future__ import annotations

import json
import re

from redrag.connector.transport import Budget, ConnectorError, Limits, PublicHTTPS, _origin
from redrag.observer.export import ExportError, ExportPolicy, normalize_evidence


MAX_REQUEST_BYTES = 64 * 1024
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,256}\Z", re.ASCII)
_TRANSPORT_CODES = frozenset(("blocked_address", "connection_failed", "timeout", "tls_failed", "redirect_blocked", "target_mismatch", "response_too_large", "invalid_response", "call_limit"))


class EvidenceHttpsSink:
    """Bind one evidence credential to one public HTTPS origin and one attempt.

    A successful response proves only that the endpoint responded successfully;
    it is not proof that the service durably stored or authenticated evidence.
    """

    def __init__(self, endpoint: str, credential: str, policy: ExportPolicy, *, permitted_origin: str):
        if type(credential) is not str or _TOKEN.fullmatch(credential) is None or not isinstance(policy, ExportPolicy):
            raise ExportError("invalid_configuration")
        try:
            origin = _origin(endpoint)
            if origin != _origin(permitted_origin):
                raise ConnectorError("target_mismatch")
        except ConnectorError:
            raise ExportError("invalid_configuration") from None
        self._endpoint = endpoint
        self._origin = origin
        self._credential = credential
        self._policy = policy
        self._transport = PublicHTTPS()
        self._budget = Budget(Limits(max_calls=1, request_seconds=15, run_seconds=30, response_bytes=4096, request_bytes=MAX_REQUEST_BYTES))
        self._last_status: int | None = None

    def __repr__(self) -> str:
        return "<EvidenceHttpsSink>"

    @property
    def last_status(self) -> int | None:
        return self._last_status

    def send(self, payload: bytes) -> None:
        if type(payload) is not bytes or len(payload) > MAX_REQUEST_BYTES:
            raise ExportError("request_too_large")
        try:
            parsed = json.loads(payload)
            canonical = normalize_evidence(parsed, self._policy)
        except (ExportError, ValueError, TypeError, UnicodeError, RecursionError):
            raise ExportError("invalid_payload") from None
        # Bearer tokens are URL-safe ASCII, so canonical JSON cannot escape them.
        if canonical != payload or self._credential.encode("ascii") in payload:
            raise ExportError("invalid_payload")
        failure = None
        response = None
        try:
            response = self._transport.request(
                "POST", self._endpoint, bound_origin=self._origin,
                headers={"Authorization": "Bearer " + self._credential, "Content-Type": "application/json"},
                body=payload, budget=self._budget,
            )
        except ConnectorError as exc:
            failure = "transport_" + exc.code if exc.code in _TRANSPORT_CODES else "transport_error"
        except Exception:
            failure = "transport_error"
        if failure is not None:
            raise ExportError(failure) from None
        self._last_status = response.status
        if response.status in (401, 403):
            raise ExportError("unauthorized")
        if not 200 <= response.status < 300:
            raise ExportError("upstream_error")
