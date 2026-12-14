"""Optional app-side start-state readback for normal F1/F2 observations.

Only a scoped digest leaves the app. The authenticated application hook is
responsible for reading actual state before retrieval, including cache and
session state. No proof is inferred from a supplied label or an empty state.
"""

from __future__ import annotations

from dataclasses import dataclass
import hmac
from typing import Callable

from redrag.core.provenance import _hash, canonical, digest


_FORMAT = "redrag-source-start-1"
STATE_FIELDS = ("data_revision", "index_revision", "access_revision", "cache_state", "session_state")


def _mac(key, purpose, value):
    return hmac.digest(key, (_FORMAT + "/" + purpose).encode() + b"\0" + canonical(value), "sha256").hex()


@dataclass(frozen=True)
class StartState:
    scope_digest: str
    fingerprint: str
    fields: dict[str, str]

    def bind(self, key: bytes, observation: dict) -> dict:
        if digest(observation["scope"]) != self.scope_digest:
            raise ValueError("start_scope_changed")
        body = {"format": _FORMAT, "scope": self.scope_digest, "state": self.fingerprint, "fields": self.fields,
                "observation": digest(observation)}
        return {"body": body, "mac": _mac(key, "receipt", body)}


def missing_state(value):
    if type(value) is not dict:
        return list(STATE_FIELDS)
    missing = [name for name in STATE_FIELDS if type(value.get(name)) is not str
               or not 1 <= len(value[name]) <= 256
               or value[name].strip().lower() in {"", "unknown", "unconfigured", "unreported"}]
    return missing + (["unexpected_fields"] if set(value) - set(STATE_FIELDS) else [])


def capture_start(scope: dict, key: bytes, read_state: Callable[[], dict]) -> StartState:
    """Call at request entry. The hook returns observed, stable revisions, never raw records."""
    value = read_state()
    if type(key) is not bytes or len(key) != 32 or missing_state(value):
        raise ValueError("incomplete_start_state")
    return StartState(digest(scope), _mac(key, "readback", value),
                      {name: _mac(key, "field/" + name, value[name]) for name in STATE_FIELDS})


def normalize_start(proof, scope):
    if type(proof) is not dict or set(proof) != {"body", "mac"} or not _hash(proof["mac"]):
        return None
    body = proof["body"]
    required = {"format", "scope", "state", "observation"}
    if (type(body) is not dict or set(body) not in (required, required | {"fields"})
            or body["format"] != _FORMAT or body["scope"] != digest(scope)
            or not _hash(body["state"]) or not _hash(body["observation"])):
        return None
    if "fields" in body and (type(body["fields"]) is not dict or set(body["fields"]) != set(STATE_FIELDS)
                             or not all(_hash(value) for value in body["fields"].values())):
        return None
    return proof


def verify_start(proof, scope, key: bytes, observation: dict) -> str | None:
    if normalize_start(proof, scope) is None:
        return None
    body = proof["body"]
    if (body["observation"] != digest(observation)
            or not hmac.compare_digest(proof["mac"], _mac(key, "receipt", body))):
        return None
    return body["state"]
