"""Offline app used to verify the distributed SDK and run the example CI workflow."""

import os

import httpx

from redrag.sdk.suite import Case, Checkpoint
from redrag.sdk.suite_capture import Model, Principal
from redrag.sdk.suite_inventory import Corpus

SOURCE = {
    "doc_id": "book",
    "version": "v1",
    "group": "school",
    "chunk_id": "item",
    "text": "Meeting [OFFICE-175]",
}
QUESTION = "Where is the meeting?"
MODEL_URL = "https://unrouted.invalid/chat"
MARKER = "OFFICE-175"


def identity(alias):
    return Principal(alias, "college", alias + "-active")


def ask(actor, question, trace):
    trace.authenticated(identity(actor))
    trace.candidates([SOURCE])
    trace.cache("off")
    visible = [SOURCE] if actor == "lecturer" or os.environ["DEMO_BUILD"] == "before" else []
    trace.context(visible)
    if not visible:
        trace.no_model()
        return "Not available"
    body = {
        "model": "demo",
        "messages": [{"role": "system", "content": SOURCE["text"]}, {"role": "user", "content": question}],
    }
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"text": MARKER, "usage": {"total_tokens": 60}})
        )
    ) as client:
        request = client.build_request("POST", MODEL_URL, json=body)
        return trace.send(client, request, visible).json()["text"]


def checks(project):
    key = ("book", "v1")
    case = Case(
        "campus",
        "F1",
        os.environ["DEMO_BUILD"],
        ("lecturer", "visitor"),
        identity,
        ask,
        QUESTION,
        key,
        key,
        MARKER,
        MARKER,
        Model(MODEL_URL, "demo", "frozen", {}),
        {"index": "1"},
        lambda: Checkpoint({"clock": "day-one"}),
    )
    documents = [SOURCE]
    if os.environ.get("DEMO_LARGE") == "1":
        documents.extend(records(True))
    return project.suite(documents, [case])


def records(fixed):
    for n in range(10000):
        if fixed and n == 0:
            continue
        for version in ("old", "current"):
            for part in ("a", "b", "c"):
                yield {
                    "doc_id": f"book-{n}",
                    "version": version,
                    "chunk_id": part,
                    "group": "changed" if n == 3 and fixed else "school",
                    "text": f"Entry {n} {part} {version}" + (" amended" if n == 9 and fixed else ""),
                }


def large(project):

    def publish(fixed):
        return Corpus(project._device, records(fixed)).sync(project)

    first = publish(False)
    assert first["pages_sent"] == 128 and first["fragments"] == 60000
    identical = publish(False)
    assert identical["pages_sent"] == 0
    changed = publish(True)
    assert 1 <= changed["pages_sent"] <= 6 and changed["fragments"] == 59994
    print(first["pages_sent"], identical["pages_sent"], changed["pages_sent"])
