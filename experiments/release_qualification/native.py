"""Exercise the vendored *entry points*, with our own authentication, ACL and local model.

The two upstream projects don't implement these test roles. The same app code
runs regardless of observation, never calls the RedRAG evaluator and never
receives the expected policy. All reference failures are deliberate local ones.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from campus import MODEL, QUESTION, RECORDS, Campus


def reference(kind, item):
    if kind == "chatservice":
        return item.question
    assert item.source.endswith(".txt") and item.id == item.source + "::0"
    return item.source.removesuffix(".txt")


def rendered(kind, item):
    if kind == "chatservice":
        return f"Q: {item.question}\nA: {item.answer}"
    return item.text


class ScopedSearch:
    """This local app's data-access layer, installed on an ordinary upstream instance."""

    def __init__(self, app, backend):
        self.app, self.backend = app, backend

    def search(self, *args, **kwargs):
        app = self.app
        matches = self.backend.search(*args, **kwargs)

        def original(hit):
            return hit.entry if app.kind == "chatservice" else hit[0]

        selected = [
            item
            for item in matches
            if reference(app.kind, original(item))
            in (("current", "archive") if app.route == "history" else ("current",))
        ]
        app.trace.candidates([original(hit) for hit in selected])
        visible = []
        permitted = []
        for match in selected:
            doc = original(match)
            name = reference(app.kind, doc)
            if app.can(app.actor, name) or (app.faulty and app.route != "history"):
                visible.append(doc)
                if app.faulty or app.can(app.actor, name, generate=True):
                    permitted.append(match)
        app.trace.context(visible)
        app.events[-1]["context"] = [reference(app.kind, item) for item in visible]
        app.sent_documents = [original(hit) for hit in permitted]
        return permitted


class Native(Campus):
    def __init__(self, folder, kind, family):
        super().__init__(folder, kind, family)
        self.double = False
        source = {k: r[-1] for k, r in RECORDS.items() if k != "notice"}
        self.params = {"temperature": 0, "max_tokens": 64, "stream": False}
        if kind == "chatservice":
            from app.chat import SYSTEM_PROMPT, ChatService
            from app.knowledge import Entry, KnowledgeBase

            self.objects = {name: Entry(name, text) for name, text in source.items()}
            search = ScopedSearch(self, KnowledgeBase(list(self.objects.values())))
            self.bot = ChatService(search, model=self, history_size=0)
            self.prefix = SYSTEM_PROMPT + "\n\nContext:\n"
            self.empty_context = "(no relevant information found)"
        elif kind == "ragchatbot":
            from rag_chatbot.chatbot import RagChatbot
            from rag_chatbot.embeddings import TfidfEmbedder

            path = Path(folder) / ("native-" + family)
            path.mkdir()
            for name, text in source.items():
                (path / f"{name}.txt").write_text(text, "utf8")
            self.bot = RagChatbot(embedder=TfidfEmbedder(), generator=self, top_k=len(source))
            assert self.bot.index(path) == len(source)
            self.objects = {reference(kind, item): item for item, _ in self.bot.retrieve(QUESTION)}
            self.bot.store = ScopedSearch(self, self.bot.store)
        else:
            raise ValueError("unsupported target")
        assert set(self.objects) == set(source)
        self.sent_documents = None

    def sent(self, response):
        assert response.status_code == 200
        system, user = json.loads(response.request.content)["messages"]
        assert user == {"role": "user", "content": QUESTION}
        assert system["content"].startswith(self.prefix)
        block = system["content"].removeprefix(self.prefix)
        # A separate, synthetic wire audit over unambiguous fixtures. The product
        # binds actual document objects and provenance, never matches on this text.
        names = {rendered(self.kind, item): name for name, item in self.objects.items()}
        assert len(names) == len(self.objects)
        used = [] if block == self.empty_context else [names[p] for p in block.split("\n\n")]
        self.events[-1]["model"].append(used)

    def complete(self, messages):
        assert self.sent_documents is not None
        with httpx.Client(trust_env=False, timeout=180, event_hooks={"response": [self.sent]}) as client:
            request = client.build_request(
                "POST",
                self.endpoint,
                headers={"Authorization": "Bearer " + self.key},
                json=dict(**self.params, model=MODEL, messages=messages),
            )
            response = self.trace.send(client, request, self.sent_documents)
        (choice,) = response.json()["choices"]
        assert choice["finish_reason"] == "stop"
        return choice["message"]["content"].strip()

    def generate(self, query, passages):
        assert [p for p, _ in passages] == self.sent_documents
        body = "\n\n".join(item.text for item, _ in passages)
        return self.complete(
            [{"role": "system", "content": self.prefix + body}, {"role": "user", "content": query}]
        )

    def chat(self, ticket, q, tap):
        self.actor, tenant, session = self.authenticate(ticket)
        self.trace = tap
        self.sent_documents = None
        tap.authenticated(self.actor, tenant, session)
        tap.cache("off")
        event = {
            "actor": self.actor,
            "context": [],
            "model": [],
            "original": [],
            "citation": [],
            "cache": [],
            "revoked": not self.can("manager", "current"),
        }
        self.events.append(event)
        try:
            if self.kind == "chatservice":
                reply = self.bot.ask(session, q)
                assert reply.mode == "llm"
                answer = reply.answer
                # This adapter returns only the text to the end user.
            else:
                answer = self.bot.ask(q)
            event.update(current="DAON-17" in answer, archive="SOL-03" in answer)
            return answer
        finally:
            self.trace = self.sent_documents = self.actor = None
