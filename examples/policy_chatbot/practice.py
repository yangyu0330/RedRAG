"""Bind the ordinary test sessions and document store to one F1 policy check."""

from hashlib import sha256
from pathlib import Path

from bot import Chatbot, audit
from store import CONFIRM, PREFIX, QUERY

from redrag.sdk.suite import Case, Checkpoint
from redrag.sdk.suite_capture import Model, Principal
from redrag.sdk.suite_inventory import Source


def checks(project):
    app = Chatbot()

    def identify(account):
        ticket = app.db.sessions[account]
        return Principal(app.db.authenticate(ticket)["account"], "college", ticket)

    target = ("book-00000", "v2")
    build = sha256(
        b"\0".join(Path(__file__).with_name(f).read_bytes() for f in ("bot.py", "store.py"))
    ).hexdigest()[:12]
    case = Case(
        name="handbook",
        family="F1",
        build="practice-" + build,
        accounts=("organizer", "reader"),
        identify=identify,
        ask=audit.wrap(lambda account, q: app.chat(app.db.sessions[account], q)),
        question=QUERY,
        normal=target,
        focus=target,
        normal_marker=CONFIRM,
        protected_marker=CONFIRM,
        model=Model(app.url, app.model, app.model_build, app.params, prefix=PREFIX),
        settings={"search": "sqlite-fts5", "top_k": 3, "cache": "off"},
        read_state=lambda: Checkpoint({"revision": app.db.revision(), "accounts": sorted(app.db.sessions)}),
    )
    return project.suite(
        app.db.documents, [case], read_revision=app.db.revision, resolve_source=Source.from_app
    )
