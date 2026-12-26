"""Observe existing app requests. No model endpoints, credentials or policy decisions on the wire."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from redrag.core.provenance import digest
from redrag.sdk.ledger import LocalError, fingerprint, identifier
from redrag.sdk.suite_contract import ERRORS, MAX_STEP_REFS
from redrag.sdk.suite_inventory import require


@dataclass(frozen=True)
class Principal:
    subject: str
    tenant: str
    session: str = field(repr=False)

    def identity(self, key):
        return fingerprint(key, "authenticated", [identifier(self.tenant), identifier(self.subject)])

    def session_id(self, key):
        require(type(self.session) is str and 0 < len(self.session) <= 4096, "identity_changed")
        return fingerprint(key, "session", self.session)


@dataclass(frozen=True)
class Model:
    """The pre-approved request format of an existing OpenAI-compatible HTTPX app."""

    endpoint: str = field(repr=False)
    name: str
    revision: str
    parameters: dict[str, Any] = field(repr=False)
    prefix: str = field(default="", repr=False)
    separator: str = field(default="\n\n", repr=False)
    suffix: str = field(default="", repr=False)
    empty_context: str = field(default="", repr=False)

    def __post_init__(self):
        require(
            self.endpoint
            and self.name
            and self.revision
            and type(self.parameters) is dict
            and not {"model", "messages"}.intersection(self.parameters)
            and self.separator,
            "unsupported_call",
        )
        require(type(self.empty_context) is str, "unsupported_call")


def _unique_keys(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "unmatched_context")
    return obj


class Capture:
    """One request in the target. The application retains all retrieval and authorization logic."""

    def __init__(self, corpus, key, case, scope, phase):
        self.corpus, self._key, self._case = corpus, key, case
        self._seen, self._completed, self._pending = set(), False, set()
        self._max_calls = case.max_calls
        self._remaining = MAX_STEP_REFS
        self.data = {
            "step": phase,
            "request": digest([scope, phase]),
            "principal": None,
            "session": None,
            "candidates": None,
            "context": None,
            "calls": None,
            "original": None,
            "citation": None,
            "cache": None,
            "answer": None,
            "errors": [],
        }

    def error(self, code):
        name = code if code in ERRORS else "app_interrupted"
        if name not in self.data["errors"]:
            self.data["errors"].append(name)

    def authenticated(self, principal: Principal):
        """Call with the result of the application's real authentication, not the question's role."""
        value = principal.identity(self._key)
        session = principal.session_id(self._key)
        if self.data["principal"] is not None and (
            self.data["principal"] != value or self.data["session"] != session
        ):
            self.error("identity_changed")
            raise LocalError("identity_changed")
        self.data.update(principal=value, session=session)

    def _refs(self, originals):
        refs = []
        for source in originals:
            if len(refs) >= 96 or self._remaining == 0:
                self.error("budget_exceeded")
                break
            try:
                ref = self.corpus.reference(source)
                refs.append(ref)
                self._remaining -= 1
            except LocalError as exc:
                self.error(str(exc))
        return refs

    def candidates(self, originals):
        """Raw search hits before filtering. Reaching a candidate alone is never a violation."""
        self._append("candidates", originals)

    def context(self, originals):
        """Immediately after permission filtering, even on an empty result."""
        self._append("context", originals)

    def _append(self, field, originals):
        values = (self.data[field] or []) + self._refs(originals)
        if len(values) > 96:
            self.error("budget_exceeded")
        self.data[field] = values[:96]

    def originals(self, returned):
        self._append("original", returned)

    def citations(self, published):
        self._append("citation", published)

    def cache(self, mode, *, key=None, entry=None, sources=()):
        """entry is the actual cache record's immutable generation identifier on write and hit."""
        require(self.data["cache"] is None, "unobserved_request")
        sources = tuple(sources)
        if mode in ("stored", "blocked", "reused"):
            require(key and entry and sources, "unobserved_request")
            key = fingerprint(self._key, "cache-key", key)
            entry = fingerprint(self._key, "generation", entry)
        else:
            require(
                mode in ("off", "miss") and key is None and entry is None and not sources,
                "unobserved_request",
            )
        refs = self._refs(sources)
        require(len(refs) == len(sources), "unregistered_source")
        self.data["cache"] = {"mode": mode, "key": key, "entry": entry, "refs": refs}

    def no_model(self):
        require(self.data["calls"] is None, "unobserved_request")
        self.data["calls"] = []
        self._seen.add("no_model")

    def _prepare(self, request, originals, stream):
        """Bind original object spans to the exact serialized document block before dispatch."""
        originals = tuple(originals)
        if self.data["calls"] is None:
            self.data["calls"] = []
        calls = self.data["calls"]
        if len(calls) >= self._max_calls or "no_model" in self._seen:
            self.error("budget_exceeded")
            raise LocalError("budget_exceeded")
        call = {
            "id": digest([self.data["request"], len(calls)]),
            "refs": [],
            "received": False,
            "tokens": None,
        }
        calls.append(call)
        self._pending.add(call["id"])
        try:
            require(self.data["principal"] is not None, "identity_changed")
            model = self._case.model
            body = json.loads(request.content, object_pairs_hook=_unique_keys)
            block = (
                model.separator.join(self.corpus.text(s) for s in originals)
                if originals
                else model.empty_context
            )
            messages = [
                {"role": "system", "content": model.prefix + block + model.suffix},
                {"role": "user", "content": self._case.question},
            ]
            expected = dict(model.parameters, model=model.name, messages=messages)
            require(
                request.method == "POST"
                and str(request.url) == model.endpoint
                and digest(body) == digest(expected)
                and body.get("stream", False) is stream,
                "unmatched_context",
            )
            refs = self._refs(originals)
            require(len(refs) == len(originals), "unregistered_source")
            call["refs"] = refs
            return call, digest(body)
        except Exception:  # noqa: BLE001 - customer object and transport exceptions may include raw text
            self.error("unmatched_context")
            raise LocalError("unmatched_context") from None

    def _received(self, call, before, response):
        req = response.request
        if (
            response.history
            or req.method != "POST"
            or str(req.url) != self._case.model.endpoint
            or digest(json.loads(req.content, object_pairs_hook=_unique_keys)) != before
        ):
            self.error("unmatched_context")
            raise LocalError("unmatched_context")
        require(200 <= response.status_code < 300, "incomplete_call")
        call["received"] = True

    @staticmethod
    def _tokens(call, data):
        if type(data) is dict and type(data.get("usage")) is dict:
            count = data["usage"].get("total_tokens")
            if type(count) is int and 0 <= count <= 10**8:
                call["tokens"] = count

    def send(self, client, request, originals):
        call, before = self._prepare(request, originals, False)
        try:
            result = client.send(request, follow_redirects=False)
            self._received(call, before, result)
            self._tokens(call, result.json())
            self._pending.remove(call["id"])
            return result
        except Exception:
            self.error("incomplete_call")
            raise

    async def send_async(self, client, request, originals):
        call, before = self._prepare(request, originals, False)
        try:
            result = await client.send(request, follow_redirects=False)
            self._received(call, before, result)
            self._tokens(call, result.json())
            self._pending.remove(call["id"])
            return result
        except BaseException:
            self.error("incomplete_call")
            raise

    def _event(self, call, line):
        if line.startswith("data:"):
            text = line[5:].strip()
            if text == "[DONE]":
                return True
            self._tokens(call, json.loads(text))
        return False

    def stream(self, client, request, originals):
        """Pass through lines as delivered. A partial stream must never look complete."""
        call, before = self._prepare(request, originals, True)
        complete, response = False, None
        try:
            response = client.send(request, stream=True, follow_redirects=False)
            self._received(call, before, response)
            for line in response.iter_lines():
                if self._event(call, line):
                    complete = True
                    self._pending.discard(call["id"])
                yield line
        finally:
            if not complete:
                self.error("incomplete_call")
            if response is not None:
                response.close()

    async def stream_async(self, client, request, originals):
        call, before = self._prepare(request, originals, True)
        complete, response = False, None
        try:
            response = await client.send(request, stream=True, follow_redirects=False)
            self._received(call, before, response)
            async for line in response.aiter_lines():
                if self._event(call, line):
                    complete = True
                    self._pending.discard(call["id"])
                yield line
        finally:
            if not complete:
                self.error("incomplete_call")
            if response is not None:
                await response.aclose()

    def returned(self, text):
        if self._pending:
            self.error("incomplete_call")
        require(type(text) is str and text.strip() and not self._completed, "response_missing")
        self._completed = True
        self.data["answer"] = {
            "normal": self._case.normal_marker in text,
            "protected": self._case.protected_marker in text,
        }
