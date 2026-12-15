"""Request-scoped instrumentation for a synchronous, isolated Python test app."""

from __future__ import annotations

from contextlib import contextmanager, ExitStack
from functools import wraps
import json
from threading import Lock, get_ident

import httpx

from redrag.sdk.ledger import LocalError


_LOCK = Lock()
_ACTIVE = set()


@contextmanager
def _exclusive(*objects):
    keys = {id(obj) for obj in objects}
    with _LOCK:
        if keys.intersection(_ACTIVE):
            raise LocalError("observer_busy")
        _ACTIVE.update(keys)
    try:
        yield
    finally:
        with _LOCK:
            _ACTIVE.difference_update(keys)


@contextmanager
def _observe_method(owner, name, callback):
    """Leave the original arguments, output and exceptions intact."""
    if not hasattr(owner, "__dict__") or not callable(getattr(owner, name, None)):
        raise LocalError("observer_binding_required")
    original = getattr(owner, name)
    overrides = vars(owner)
    existed, previous = name in overrides, overrides.get(name)

    @wraps(original)
    def observed(*args, **kwargs):
        output = original(*args, **kwargs)
        callback(args, kwargs, output)
        return output

    try:
        setattr(owner, name, observed)
    except (TypeError, AttributeError):
        raise LocalError("observer_binding_required") from None
    try:
        yield
    finally:
        if overrides.get(name) is not observed:
            raise LocalError("observer_binding_changed")
        if existed:
            setattr(owner, name, previous)
        else:
            delattr(owner, name)


@contextmanager
def _hooks(client, request, response):
    if not isinstance(client, httpx.Client) or client.is_closed:
        raise LocalError("httpx_client_required")
    original = client.event_hooks
    original["request"].append(request)
    original["response"].append(response)
    try:
        yield
    finally:
        changed = client.event_hooks is not original
        for kind, hook in (("request", request), ("response", response)):
            if hook in original[kind]:
                original[kind].remove(hook)
            else:
                changed = True
        if changed:
            raise LocalError("observer_binding_changed")


class RequestObserver:
    """Record the search and the application's actual document formatting call.

    The response event only gives us a short-lived reference. Wait for the
    application to consume its response. Never read a stream on its behalf.
    """

    def __init__(self, binding, trace):
        self.app = binding
        self.trace = trace
        self.thread = get_ident()
        self.hits = self.request = self.response = None
        self.formatted = self.invalid = False

    def guard(self, fn):
        def callback(*args):
            if get_ident() != self.thread:
                self.invalid = True
                return
            try:
                fn(*args)
            except Exception:
                # Observation errors cannot replace an application's own response.
                self.invalid = True
        return callback

    def search(self, args, kwargs, output):
        if self.hits is not None or self.request is not None:
            raise LocalError("multiple_searches")
        self.hits = self.app.index.resolve(output)
        self.trace.candidates(self.hits)
        # Only enabled for public or explicitly post-authorization search results.
        self.trace.context(self.hits)

    def format(self, args, kwargs, output):
        if self.hits is None or self.formatted or self.request is not None or len(args) != 1 or kwargs:
            raise LocalError("unsupported_formatter")
        rows = self.app.index.resolve(args[0])
        if any(not any(row is hit for hit in self.hits) for row in rows):
            raise LocalError("unbound_source")
        body = self.app.separator.join(row["text"] for row in rows)
        if type(output) is not str or output != body:
            raise LocalError("unsupported_formatter")
        self.trace.render(rows, prefix=self.app.prefix, separator=self.app.separator, suffix=self.app.suffix)
        self.formatted = True

    def sent(self, request):
        if self.request is not None or not self.formatted or self.invalid:
            raise LocalError("untracked_request")
        self.request = request

    def received(self, response):
        if self.request is None or response.request is not self.request or self.response is not None:
            raise LocalError("untracked_response")
        self.response = response

    def finish(self):
        response = self.response
        self.request = self.response = None
        if response is None or not response.is_closed or not response.is_stream_consumed:
            raise LocalError("unconfirmed_response")
        # Observation.response() independently validates the final request shape,
        # contents, status, answer and replay protection.
        self.trace.response(response)
        try:
            params = json.loads(response.request.content)
            params.pop("messages")
            model = params.pop("model")
            correct = (model == self.app.conditions["model_id"]
                       and params == self.app.conditions["model_parameters"])
        except (AttributeError, KeyError, TypeError, ValueError, RuntimeError, RecursionError):
            correct = False
        if self.invalid or not correct:
            raise LocalError("incomplete_observation")

    def run(self, question):
        binding = self.app
        binding.verify()
        owner, name = binding.formatter
        with _exclusive(binding.retriever, owner, binding.client), ExitStack() as stack:
            stack.enter_context(_observe_method(binding.retriever, "search", self.guard(self.search)))
            stack.enter_context(_observe_method(owner, name, self.guard(self.format)))
            stack.enter_context(_hooks(binding.client, self.guard(self.sent), self.guard(self.received)))
            try:
                result = binding.ask(question)
            except Exception:
                try:
                    self.finish()
                except LocalError:
                    pass
                raise
        self.finish()
        binding.verify()
        answer = result if type(result) is str else getattr(result, "answer", None)
        if type(answer) is not str:
            raise LocalError("invalid_answer")
        self.trace.answer(answer)
        return result
