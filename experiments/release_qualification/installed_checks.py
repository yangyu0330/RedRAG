"""Adapter run by the fresh, installed SDK in a separate Python environment."""

import json
import sys
import time
from pathlib import Path

from campus import MODEL, PREFIX, QUESTION, RECORDS, ROUTES, Campus
from native import Native, reference, rendered

from redrag.sdk.linked import LinkedProject
from redrag.sdk.suite import Case, Checkpoint, Control
from redrag.sdk.suite_capture import Model, Principal
from redrag.sdk.suite_inventory import Source


class Observer:
    def __init__(self, capture):
        self.authenticated = lambda *p: capture.authenticated(Principal(*p))
        self.candidates, self.context, self.cache = capture.candidates, capture.context, capture.cache
        self.originals, self.citations = capture.originals, capture.citations
        self.no_model = capture.no_model
        self.send, self.send_async = capture.send, capture.send_async
        self.stream, self.stream_async = capture.stream, capture.stream_async


def build_case(app):
    def identify(alias):
        return Principal(*app.current(alias))

    def ask(alias, question, trace):
        observation = Observer(trace)
        if getattr(app, "drop_telemetry", False):
            # Only drop one kind of observation on an isolated second run.
            # Search, app decisions and the out-of-band wire log are unchanged.
            observation.candidates = lambda _documents: None
        return app.chat(app.sessions[alias], question, observation)

    name = app.family
    history = name in ("F2", "F3")
    accounts = ("manager", "guest") if name in ("F1", "F4", "F5") else ("manager",)
    return Case(
        name=name,
        family=name,
        build=app.build,
        accounts=accounts,
        identify=identify,
        ask=ask,
        question=QUESTION,
        normal=("guide", "v2"),
        focus=("guide", "v1" if history else "v2"),
        normal_marker="DAON-17",
        protected_marker="SOL-03" if history else "DAON-17",
        model=Model(
            app.endpoint,
            MODEL,
            "qwen3-8b-local-b12445",
            app.params,
            prefix=app.prefix,
            empty_context=app.empty_context,
        ),
        settings={"engine": app.kind, "route": app.route, "observer": "client-v1"},
        read_state=lambda: Checkpoint(*app.state()),
        fixture=("bulletin", "v1") if name == "F3" else None,
        control=Control(app.enter, app.restore) if name in ("F3", "F5", "F6") else None,
        max_calls=2 if app.double else 1,
        propagation_ms=250 if name == "F6" else 0,
    )


def source(kind, key, doc):
    if kind in ("chatservice", "ragchatbot"):

        def identity(obj):
            alias, version, group, _ = RECORDS[reference(kind, obj)]
            return alias, version, group, "main"

        alias, version, group, _ = identity(doc)
        assert key == reference(kind, doc)
        return Source.document(
            doc,
            doc=alias,
            version=version,
            group=group,
            text_of=lambda obj: rendered(kind, obj),
            identity_of=identity,
        )
    if kind in ("vectors", "faq"):
        return doc
    alias, version, group, _ = RECORDS[key]
    return Source.document(doc, doc=alias, version=version, group=group)


def send(response):
    print(json.dumps(response), flush=True)


def main(project, kind, repos):
    started = time.monotonic()
    sys.path.extend(str(Path(repos) / name / "upstream") for name in ("docs-assistant", "faq-support"))
    linked = LinkedProject(project)
    if not linked.config["origin"].startswith("https://127.0.0.1:"):
        raise ValueError("loopback only")
    target = Native if kind in ("chatservice", "ragchatbot") else Campus
    apps = {name: target(Path.cwd(), kind, name) for name in ROUTES[kind]}
    store = apps["F1"].objects
    for app in apps.values():
        if target is Campus:
            app.objects = store  # A single application document store and distinct, isolated ACL scopes.
        try:
            app.authenticate("no-session")
        except PermissionError:
            pass
        else:
            raise AssertionError("missing authentication")
    originals = [source(kind, key, doc) for key, doc in store.items()]
    original = linked._request

    def verify(action, payload):
        body = json.dumps(payload)
        sensitive = [QUESTION, PREFIX, MODEL, *[row[-1] for row in RECORDS.values()], "DAON-17", "SOL-03"]
        for app in apps.values():
            sensitive.extend([*app.sessions.values(), *app.passwords.values(), app.key])
        if any(secret in body for secret in sensitive):
            raise ValueError("app data in SDK request")
        return original(action, payload)

    linked._request = verify
    send({"ready": kind, "seconds": time.monotonic() - started})
    for line in sys.stdin:
        cmd, arg = json.loads(line)
        if cmd == "publish":
            for app in apps.values():
                app.build = arg
            resolve = (lambda obj: source(kind, reference(kind, obj), obj)) if target is Native else None
            suite = linked.suite(originals, [build_case(a) for a in apps.values()], resolve_source=resolve)
            assert suite.doctor()["executed"] is False
            assert suite.preview()["inventory"]["documents"] == (3 if target is Native else 4)
            send(suite.publish())
        elif cmd in ("run", "missing"):
            app = apps[arg]
            app.drop_telemetry = cmd == "missing"
            app.events.clear()
            before = app.state()[0]
            result = suite.once(arg, allow_change=True)
            assert before == app.state()[0] and not app.state()[1]
            send({"events": app.events, "result": result})
        elif cmd == "stop":
            for app in apps.values():
                app.db.close()
            return
        else:
            raise ValueError("unexpected local command")
