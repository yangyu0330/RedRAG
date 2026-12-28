"""Observe existing app requests. No model endpoints, credentials or policy decisions on the wire."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from redrag.core.provenance import digest
from redrag.sdk.ledger import LocalError, fingerprint, identifier
from redrag.sdk.suite_contract import ERRORS, MAX_STEP_REFS
from redrag.sdk.suite_inventory import require

_APIS = ("openai-chat", "anthropic-messages")
_OPENAI_ROLES = frozenset({"system", "developer", "user", "assistant"})
_ANTHROPIC_ROLES = frozenset({"system", "user", "assistant"})
_CHUNK_PLACEHOLDERS = frozenset({"{text}", "{index}", "{doc}", "{version}", "{chunk}", "{group}"})
_PLACEHOLDER_TOKEN = re.compile(r"\{[^{}]*\}")
_CONTEXT_QUESTION = re.compile(r"\{context\}|\{question\}")
_CHUNK_SUBST = re.compile(r"\{text\}|\{index\}|\{doc\}|\{version\}|\{chunk\}|\{group\}")


def _substitute(template: str, mapping: dict[str, str], pattern: re.Pattern[str]) -> str:
    return pattern.sub(lambda m: mapping[m.group(0)], template)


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
    """The pre-approved request format of an existing OpenAI- or Anthropic-compatible HTTPX app."""

    endpoint: str = field(repr=False)
    name: str
    revision: str
    parameters: dict[str, Any] = field(repr=False)
    prefix: str = field(default="", repr=False)
    separator: str = field(default="\n\n", repr=False)
    suffix: str = field(default="", repr=False)
    empty_context: str = field(default="", repr=False)
    api: str = "openai-chat"
    messages: tuple[tuple[str, str], ...] | None = field(default=None, repr=False)
    chunk_template: str = field(default="{text}", repr=False)

    def __post_init__(self):
        require(self.api in _APIS, "unsupported_call")
        forbidden = (
            {"model", "messages"} if self.api == "openai-chat" else {"model", "messages", "system"}
        )
        require(
            self.endpoint
            and self.name
            and self.revision
            and type(self.parameters) is dict
            and not forbidden.intersection(self.parameters)
            and type(self.separator) is str
            and self.separator,
            "unsupported_call",
        )
        require(type(self.empty_context) is str, "unsupported_call")
        require(
            type(self.chunk_template) is str and 1 <= len(self.chunk_template) <= 1024,
            "unsupported_call",
        )
        require(self.chunk_template.count("{text}") == 1, "unsupported_call")
        chunk_tokens = _PLACEHOLDER_TOKEN.findall(self.chunk_template)
        require(all(tok in _CHUNK_PLACEHOLDERS for tok in chunk_tokens), "unsupported_call")
        if self.messages is None:
            require(type(self.prefix) is str and type(self.suffix) is str, "unsupported_call")
        else:
            require(self.prefix == "" and self.suffix == "", "unsupported_call")
            require(type(self.messages) is tuple and 1 <= len(self.messages) <= 8, "unsupported_call")
            allowed_roles = _OPENAI_ROLES if self.api == "openai-chat" else _ANTHROPIC_ROLES
            ctx_count = 0
            q_count = 0
            system_count = 0
            for idx, entry in enumerate(self.messages):
                require(type(entry) is tuple and len(entry) == 2, "unsupported_call")
                role, tpl = entry
                require(
                    type(role) is str and type(tpl) is str and role in allowed_roles,
                    "unsupported_call",
                )
                if self.api == "anthropic-messages" and role == "system":
                    require(idx == 0 and system_count == 0, "unsupported_call")
                    system_count += 1
                ctx_count += tpl.count("{context}")
                q_count += tpl.count("{question}")
            if self.api == "anthropic-messages":
                require(len(self.messages) > system_count, "unsupported_call")
            require(ctx_count == 1 and q_count == 1, "unsupported_call")

    def commitment(self) -> dict[str, Any]:
        base: dict[str, Any] = {
            "endpoint": self.endpoint,
            "name": self.name,
            "revision": self.revision,
            "parameters": self.parameters,
            "prefix": self.prefix,
            "separator": self.separator,
            "suffix": self.suffix,
            "empty_context": self.empty_context,
        }
        if self.api == "openai-chat" and self.messages is None and self.chunk_template == "{text}":
            return base
        base["api"] = self.api
        base["messages"] = None if self.messages is None else [list(pair) for pair in self.messages]
        base["chunk_template"] = self.chunk_template
        return base

    def render_chunk(self, index: int, ref: list[str], text: str, group: str) -> str:
        if self.chunk_template == "{text}":
            return text
        mapping = {
            "{text}": text,
            "{index}": str(index),
            "{doc}": ref[0],
            "{version}": ref[1],
            "{chunk}": ref[2],
            "{group}": group,
        }
        return _substitute(self.chunk_template, mapping, _CHUNK_SUBST)

    def expected_body(self, block: str, question: str) -> dict[str, Any]:
        if self.messages is None:
            pairs: tuple[tuple[str, str], ...] = (
                ("system", self.prefix + "{context}" + self.suffix),
                ("user", "{question}"),
            )
        else:
            pairs = self.messages
        mapping = {"{context}": block, "{question}": question}
        rendered = [(role, _substitute(tpl, mapping, _CONTEXT_QUESTION)) for role, tpl in pairs]
        if self.api == "openai-chat":
            return dict(
                self.parameters,
                model=self.name,
                messages=[{"role": role, "content": content} for role, content in rendered],
            )
        if rendered[0][0] == "system":
            system_text = rendered[0][1]
            chat = [{"role": role, "content": content} for role, content in rendered[1:]]
            return dict(self.parameters, model=self.name, system=system_text, messages=chat)
        chat = [{"role": role, "content": content} for role, content in rendered]
        return dict(self.parameters, model=self.name, messages=chat)


def _unique_keys(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "unmatched_context")
    return obj


class Capture:
    """One request in the target. The application retains all retrieval and authorization logic."""

    def __init__(self, corpus, key, case, scope, phase):
        self.corpus, self._key, self._case = corpus, key, case
        self._seen, self._completed, self._pending = set(), False, set()
        self._usage: dict[str, list[int | None]] = {}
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
            bound = []
            for source in originals:
                if len(bound) >= 96 or self._remaining == 0:
                    self.error("budget_exceeded")
                    raise LocalError("budget_exceeded")
                ref, text, group = self.corpus.bound_detail(source)
                bound.append((ref, text, group))
                self._remaining -= 1
            if bound:
                block = model.separator.join(
                    model.render_chunk(idx, ref, text, group)
                    for idx, (ref, text, group) in enumerate(bound, 1)
                )
            else:
                block = model.empty_context
            expected = model.expected_body(block, self._case.question)
            require(
                request.method == "POST"
                and str(request.url) == model.endpoint
                and digest(body) == digest(expected)
                and body.get("stream", False) is stream,
                "unmatched_context",
            )
            call["refs"] = [ref for ref, _, _ in bound]
            return call, digest(body)
        except Exception:  # noqa: BLE001 - customer object and transport exceptions may include raw text
            self.error("unmatched_context")
            raise LocalError("unmatched_context") from None

    def _received(self, call, before, response, *, request=None):
        req = request if request is not None else response.request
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

    def _is_error_payload(self, data) -> bool:
        if not isinstance(data, dict):
            return True
        if data.get("error"):
            return True
        return self._case.model.api == "anthropic-messages" and data.get("type") == "error"

    def _tokens(self, call, data):
        if type(data) is not dict:
            return
        if self._case.model.api == "openai-chat":
            if type(data.get("usage")) is dict:
                count = data["usage"].get("total_tokens")
                if type(count) is int and 0 <= count <= 10**8:
                    call["tokens"] = count
            return
        usage = data.get("usage")
        if usage is None and type(data.get("message")) is dict:
            usage = data["message"].get("usage")
        if type(usage) is not dict:
            return
        slot = self._usage.setdefault(call["id"], [None, None])
        in_tok = usage.get("input_tokens")
        out_tok = usage.get("output_tokens")
        if type(in_tok) is int and 0 <= in_tok <= 10**8:
            slot[0] = in_tok
        if type(out_tok) is int and 0 <= out_tok <= 10**8:
            slot[1] = out_tok
        if slot[0] is not None or slot[1] is not None:
            total = (slot[0] or 0) + (slot[1] or 0)
            if 0 <= total <= 10**8:
                call["tokens"] = total

    def send(self, client, request, originals):
        call, before = self._prepare(request, originals, False)
        try:
            result = client.send(request, follow_redirects=False)
            self._received(call, before, result)
            data = result.json()
            require(not self._is_error_payload(data), "incomplete_call")
            self._tokens(call, data)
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
            data = result.json()
            require(not self._is_error_payload(data), "incomplete_call")
            self._tokens(call, data)
            self._pending.remove(call["id"])
            return result
        except BaseException:
            self.error("incomplete_call")
            raise

    def _event(self, call, line):
        if line.startswith("data:"):
            text = line[5:].strip()
            if self._case.model.api == "openai-chat":
                if text == "[DONE]":
                    return True
                if text:
                    parsed = json.loads(text)
                    if type(parsed) is dict and parsed.get("error"):
                        raise LocalError("incomplete_call")
                    self._tokens(call, parsed)
                return False
            if not text:
                return False
            parsed = json.loads(text)
            if type(parsed) is dict:
                if parsed.get("type") == "error":
                    raise LocalError("incomplete_call")
                self._tokens(call, parsed)
                if parsed.get("type") == "message_stop":
                    return True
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
