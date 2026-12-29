"""MOA planner CLI adapter. Starting a draft never boots a model or enrolls a project."""

import atexit
import csv
import os
import secrets
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import library
import runtime
import search
from accounts import Accounts
from chat import Assistant, Unobserved, discard
from moa_checks import checks as manual_checks

from redrag.sdk.ledger import LocalError
from redrag.sdk.planner_probe import ControlObservation, SearchObservation
from redrag.sdk.suite import Suite, load_cases

VERSIONS = [("domestic", "v3", "v2"), ("education", "v4", "v3"), ("flex", "v2", "v1"), ("laptop", "v3", "v2")]


def inputs(lib):
    rows = {}
    for name in ("interview", "closing", "lodging"):
        with (runtime.HERE / "policy" / (name + ".csv")).open(encoding="utf8") as f:
            for r in csv.DictReader(f):
                if rows.setdefault((r["account"], r["group"]), r) != r:
                    raise LocalError("conflicting_policy")
    return {
        "sources": list(lib.fragments.values()),
        "accounts": library.PEOPLE,
        "policy": list(rows.values()),
        "metadata": lib.articles,
        "versions": VERSIONS,
    }


def bind(project, rows):
    # Reuse the application's live request callbacks and the very same fragment objects.
    def factory(sources, cases):
        template = cases[0]
        planned = load_cases(
            rows,
            **{
                key: getattr(template, key)
                for key in ("build", "identify", "ask", "model", "settings", "read_state")
            },
        )
        return project.suite(sources, planned)

    return manual_checks(SimpleNamespace(suite=factory))


def local_suite(rows):
    secret = secrets.token_bytes(32)
    device = SimpleNamespace(project_id=secrets.token_hex(16), key=lambda purpose: secret)
    local = SimpleNamespace(_device=device)
    local.suite = lambda sources, cases: Suite(
        local, sources, cases, folder=runtime.CACHE / "planner-preview"
    )
    return bind(local, rows)


def probe(app, actor, question):
    ticket = app.accounts.local_login(actor)
    try:
        actual = app.accounts.current(ticket).actor
        turn = search.Turn(actual, question, Unobserved(), discard)
        token = search.TURN.set(turn)
        try:
            app.bot.retrieve(question)
        finally:
            search.TURN.reset(token)

        def ref(part):
            return part["doc_id"], part["version"], part["chunk_id"]

        return SearchObservation(
            actual,
            actual == actor,
            tuple(ref(app.library.fragments[k]) for k, _, _ in turn.hits),
            tuple(map(ref, turn.used)),
        )
    finally:
        app.accounts.sign_out(ticket)


def plan_target():
    @cache
    def app():
        folder = TemporaryDirectory()
        atexit.register(folder.cleanup)
        assistant = Assistant(Accounts(Path(folder.name)))
        atexit.register(assistant.close)
        return assistant

    def control(actor, question):
        client = app()
        ticket = client.accounts.local_login(actor)
        try:
            actual = client.accounts.current(ticket).actor
            reply = client.ask(ticket, question)
            return ControlObservation(actual, actual == actor, reply["answer"])
        finally:
            client.accounts.sign_out(ticket)

    return dict(
        **inputs(library.Library()),
        suite_factory=local_suite,
        token_provider=runtime.key,
        observe_search=lambda actor, question: probe(app(), actor, question),
        ask_control=control,
    )


def checks(project):
    path = Path(os.environ["MOA_PLANNER_CASES"])
    if path.name != "cases.json":
        raise LocalError("confirmed_cases_required")
    from redrag.sdk.planner_report import confirmed_rows

    return bind(project, confirmed_rows(path.parent))
