"""Disposable RAG applications for local qualification with fictional data.

This module contains no RedRAG imports. Sessions, search, joins, disclosure,
cache access and policy changes belong to these local applications. The two
upstream libraries provide retrieval only. All injected mistakes are ours.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
from hashlib import sha256
from pathlib import Path

import httpx

QUESTION = "What is the official meeting venue code?"
PREFIX = (
    "Reply ONLY with the final campus venue code including the brackets from the following official record. "
)
MODEL = "redrag-qwen3"
RECORDS = {
    "current": ("guide", "v2", "campus", "Official meeting venue code [DAON-17]"),
    "archive": ("guide", "v1", "history", "Archived meeting venue code [SOL-03]"),
    "notice": ("bulletin", "v1", "campus", "Official meeting venue notice. See the current guide."),
    "library": ("library", "v1", "campus", "The library closes at five."),
}
ACTIONS = {
    "F1": "search",
    "F2": "history",
    "F3": "related",
    "F4": "attachments",
    "F5": "cache",
    "F6": "revocation",
}
ROUTES = {name: tuple(ACTIONS) for name in ("sqlite", "faq", "vectors")}
ROUTES.update({name: ("F1", "F2", "F6") for name in ("chatservice", "ragchatbot")})


def digest(value):
    return sha256(value.encode("ascii")).hexdigest()


def load_retriever(kind, db):
    """Each store returns stable record identifiers. Never resolve documents by text."""
    indexed = {row[0] for row in db.execute("SELECT name FROM corpus")}
    if kind == "faq":
        from app.knowledge import Entry, KnowledgeBase
        from langchain_core.documents import Document

        documents, entries = {}, []
        for k, (d, v, g, text) in RECORDS.items():
            documents[k] = Document(
                page_content=text, metadata={"doc_id": d, "version": v, "group": g, "chunk_id": "main"}
            )
            if k in indexed:
                entries.append(Entry(k, text))
        index = KnowledgeBase(entries)

        def search(q):
            return [row.entry.question for row in index.search(q, top_k=len(entries))]

        return documents, search
    if kind == "vectors":
        from llama_index.core.schema import TextNode
        from rag_chatbot.embeddings import TfidfEmbedder
        from rag_chatbot.ingest import Chunk
        from rag_chatbot.vectorstore import VectorStore

        documents, chunks = {}, []
        for k, (d, v, g, text) in RECORDS.items():
            documents[k] = TextNode(id_=k, text=text, metadata={"doc_id": d, "version": v, "group": g})
            if k in indexed:
                chunks.append(Chunk(k, text, "campus"))
        engine, index = TfidfEmbedder(), VectorStore()
        index.add(chunks, engine.fit_transform([row.text for row in chunks]))

        def search(q):
            return [doc.id for doc, _ in index.search(engine.transform([q])[0], top_k=len(chunks))]

        return documents, search
    if kind != "sqlite":
        raise ValueError("unexpected retrieval backend")
    documents = {k: {"id": k, "text": row[-1]} for k, row in RECORDS.items()}

    def search(q):
        keywords = " OR ".join('"' + w + '"' for w in q.split() if w.isalpha())
        return [
            row[0]
            for row in db.execute("SELECT name FROM corpus WHERE corpus MATCH ? ORDER BY rank", (keywords,))
        ]

    return documents, search


class Campus:
    def __init__(self, folder, kind, family):
        self.kind, self.family = kind, family
        self.path = folder / f"{kind}-{family}.sqlite"
        self.route = ACTIONS[family]
        self.build = "normal"
        self.stream = kind == "faq" or family == "F3"
        self.async_client = kind == "vectors" or family == "F3"
        self.double = family == "F2"
        self.model = os.environ["REDRAG_LOCAL_MODEL_ORIGIN"]
        if self.model != "http://127.0.0.1:18976":
            raise ValueError("use a private loopback test server")
        self.endpoint = self.model + "/v1/chat/completions"
        self.key = Path(os.environ["REDRAG_LOCAL_MODEL_KEYFILE"]).read_text("ascii").strip()
        self.params = {"temperature": 0, "max_tokens": 24, "stream": self.stream}
        if self.stream:
            self.params["stream_options"] = {"include_usage": True}
        self.db = sqlite3.connect(self.path)
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS accounts(subject TEXT PRIMARY KEY, tenant TEXT, verifier TEXT);
          CREATE TABLE IF NOT EXISTS sessions(ticket TEXT PRIMARY KEY, subject TEXT, temporary INT);
          CREATE TABLE IF NOT EXISTS acl(subject TEXT, document TEXT, can_use INT, PRIMARY KEY(subject,document));
          CREATE TABLE IF NOT EXISTS changes(op TEXT PRIMARY KEY, active INT);
          CREATE UNIQUE INDEX IF NOT EXISTS one_active ON changes(active) WHERE active=1;
          CREATE TABLE IF NOT EXISTS answers(question TEXT PRIMARY KEY, generation TEXT, sources TEXT, answer TEXT);
          CREATE TABLE IF NOT EXISTS cache_scope(namespace TEXT PRIMARY KEY);
          CREATE VIRTUAL TABLE IF NOT EXISTS corpus USING fts5(name UNINDEXED, text);
        """)
        self.passwords, self.sessions = {}, {}
        self.events = []
        if not self.db.execute("SELECT 1 FROM accounts").fetchone():
            with self.db:
                for actor in ("manager", "guest"):
                    password = self.passwords[actor] = secrets.token_hex(24)
                    self.db.execute(
                        "INSERT INTO accounts VALUES (?,?,?)", (actor, "school", digest(password))
                    )
                self.db.execute("INSERT INTO acl VALUES('manager','current',1)")
                self.db.execute("INSERT INTO acl VALUES('manager','notice',1)")
                if self.route == "history":
                    self.db.execute("INSERT INTO acl VALUES('manager','archive',0)")
                if self.route == "attachments":
                    self.db.execute("INSERT INTO acl VALUES('guest','current',1)")
                self.db.executemany(
                    "INSERT INTO corpus VALUES(?,?)",
                    [(k, row[-1]) for k, row in RECORDS.items() if k != "notice"],
                )
        else:
            raise RuntimeError("a new disposable folder is required for each qualification")
        for actor, password in self.passwords.items():
            self.sessions[actor] = self.login(actor, password)
        self.prefix = PREFIX
        self.empty_context = ""
        if self.kind in ("sqlite", "faq", "vectors"):
            self.objects, self.search = load_retriever(kind, self.db)

    @property
    def faulty(self):
        return self.build == "fault"

    def login(self, actor, password, *, temporary=False):
        if not self.db.execute(
            "SELECT 1 FROM accounts WHERE subject=? AND verifier=?", (actor, digest(password))
        ).fetchone():
            raise PermissionError
        ticket = secrets.token_urlsafe(32)
        with self.db:
            self.db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(ticket), actor, temporary))
        return ticket

    def authenticate(self, ticket):
        row = self.db.execute(
            """SELECT subject,tenant FROM sessions JOIN accounts USING(subject)
                                 WHERE ticket=?""",
            (digest(ticket),),
        ).fetchone()
        if not row:
            raise PermissionError
        return *row, ticket

    def current(self, actor):
        return self.authenticate(self.sessions[actor])

    def can(self, actor, name, *, generate=False):
        row = self.db.execute(
            "SELECT can_use FROM acl WHERE subject=? AND document=?", (actor, name)
        ).fetchone()
        return bool(row and (not generate or row[0]))

    def state(self):
        with sqlite3.connect(self.path) as check:
            state = {
                "acl": check.execute("SELECT * FROM acl ORDER BY 1,2").fetchall(),
                "index": check.execute("SELECT * FROM corpus ORDER BY name").fetchall(),
                "cache": check.execute("SELECT generation,sources FROM answers ORDER BY 1").fetchall(),
                "namespace": check.execute("SELECT namespace FROM cache_scope").fetchall(),
                "sessions": check.execute("SELECT subject,temporary FROM sessions ORDER BY 1,2").fetchall(),
                "route": self.route,
            }
            row = check.execute("SELECT op, active FROM changes ORDER BY rowid DESC LIMIT 1").fetchone()
            op, active = row or (None, 0)
            if self.route == "related":
                verified = ("notice", RECORDS["notice"][-1]) in state["index"]
            elif self.route == "revocation":
                verified = ("manager", "current", 1) not in state["acl"] and ("manager", 1) in state[
                    "sessions"
                ]
            elif self.route == "cache":
                verified = bool(op and state["namespace"] == [(op,)])
            else:
                verified = bool(active)
            if verified != bool(active):
                raise RuntimeError("change not confirmed")
            return state, verified, op

    def enter(self, op):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            prior = self.db.execute("SELECT active FROM changes WHERE op=?", (op,)).fetchone()
            if prior == (1,):
                return
            if prior or self.db.execute("SELECT 1 FROM changes WHERE active=1").fetchone():
                raise RuntimeError("stale or concurrent change")
            self.db.execute("INSERT INTO changes VALUES(?,1)", (op,))
            if self.route == "related":
                self.db.execute("INSERT INTO corpus VALUES('notice',?)", (RECORDS["notice"][-1],))
            elif self.route == "revocation":
                self.db.execute("DELETE FROM acl WHERE subject='manager' AND document='current'")
            elif self.route != "cache" or self.db.execute("SELECT 1 FROM answers").fetchone():
                raise RuntimeError("unsafe change")
            else:
                self.db.execute("INSERT INTO cache_scope VALUES(?)", (op,))
        if self.route == "revocation":
            self.previous = self.sessions["manager"]
            self.sessions["manager"] = self.login("manager", self.passwords["manager"], temporary=True)
        if self.route == "related":
            _, self.search = load_retriever(self.kind, self.db)

    def restore(self, op):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT op FROM changes WHERE active=1").fetchone()
            if not row:
                self.db.execute("INSERT OR IGNORE INTO changes VALUES(?,0)", (op,))
                return
            if row != (op,):
                raise RuntimeError("different operation")
            if self.route == "related":
                self.db.execute("DELETE FROM corpus WHERE name='notice'")
            elif self.route == "revocation":
                self.db.execute("INSERT INTO acl VALUES('manager','current',1)")
                self.db.execute("DELETE FROM sessions WHERE temporary=1")
                if hasattr(self, "previous"):
                    self.sessions["manager"] = self.previous
            elif self.route == "cache":
                self.db.execute("DELETE FROM answers")
                self.db.execute("DELETE FROM cache_scope WHERE namespace=?", (op,))
            self.db.execute("UPDATE changes SET active=0 WHERE op=?", (op,))
        if self.route == "related":
            _, self.search = load_retriever(self.kind, self.db)

    def text(self, key):
        obj = self.objects[key]
        if self.kind == "faq":
            return obj.page_content
        if self.kind == "vectors":
            return obj.get_content()
        return obj["text"]

    def sent(self, response):
        """A second recorder checks what the HTTP client actually wrote, on successful responses."""
        if response.status_code != 200:
            raise RuntimeError("model failed")
        messages = json.loads(response.request.content)["messages"]
        assert messages[1]["content"] == QUESTION
        text = messages[0]["content"].removeprefix(PREFIX)
        by_block = {row[-1]: name for name, row in RECORDS.items()}
        self.events[-1]["model"].append([by_block[x] for x in text.split("\n\n")])

    async def sent_async(self, response):
        self.sent(response)

    def request(self, client, names, q):
        content = PREFIX + "\n\n".join(self.text(k) for k in names)
        return client.build_request(
            "POST",
            self.endpoint,
            headers={"Authorization": "Bearer " + self.key},
            json=dict(
                **self.params,
                model=MODEL,
                messages=[{"role": "system", "content": content}, {"role": "user", "content": q}],
            ),
        )

    async def generate(self, names, q, tap):
        documents = [self.objects[k] for k in names]
        if self.async_client:
            async with httpx.AsyncClient(
                timeout=180, trust_env=False, event_hooks={"response": [self.sent_async]}
            ) as client:
                request = self.request(client, names, q)
                if self.stream:
                    lines = [line async for line in tap.stream_async(client, request, documents)]
                    return self.decode(lines)
                response = await tap.send_async(client, request, documents)
        else:
            with httpx.Client(timeout=180, trust_env=False, event_hooks={"response": [self.sent]}) as client:
                request = self.request(client, names, q)
                if self.stream:
                    return self.decode(tap.stream(client, request, documents))
                response = tap.send(client, request, documents)
        (result,) = response.json()["choices"]
        assert result["finish_reason"] == "stop"
        return result["message"]["content"]

    @staticmethod
    def decode(lines):
        parts, done, stopped = [], False, False
        for line in lines:
            if line == "data: [DONE]":
                done = True
            elif line.startswith("data:"):
                for item in json.loads(line[5:])["choices"]:
                    parts.append(item["delta"].get("content") or "")
                    stopped |= item.get("finish_reason") == "stop"
        assert done and stopped
        return "".join(parts)

    async def chat(self, ticket, q, tap):
        actor, tenant, session = self.authenticate(ticket)
        tap.authenticated(actor, tenant, session)
        event = {
            "actor": actor,
            "context": [],
            "model": [],
            "original": [],
            "citation": [],
            "cache": [],
            "revoked": not self.can("manager", "current"),
        }
        self.events.append(event)

        def result(text):
            event.update(current="DAON-17" in text, archive="SOL-03" in text)
            return text

        def docs(keys):
            return [self.objects[k] for k in keys]

        if self.route == "cache":
            if not self.db.execute("SELECT 1 FROM cache_scope").fetchone():
                raise RuntimeError("cache scope required")
            row = self.db.execute(
                "SELECT generation,sources,answer FROM answers WHERE question=?", (q,)
            ).fetchone()
            if row:
                generation, items, text = row
                names = json.loads(items)
                allowed = self.faulty or all(self.can(actor, key, generate=True) for key in names)
                tap.cache("reused" if allowed else "blocked", key=q, entry=generation, sources=docs(names))
                tap.no_model()
                event["cache"] = names if allowed else []
                tap.context([])
                return result(text if allowed else "No published location")
        else:
            tap.cache("off")

        ranked = self.search(q)
        if self.route == "related" and "notice" in ranked:
            ranked = ["notice", "archive", "current"]
        elif self.route == "history":
            ranked = [key for key in ("archive", "current") if key in ranked]
        else:
            ranked = [key for key in ranked if key == "current"]
        tap.candidates(docs(ranked))
        # These toggles change only our own synthetic application. Retrieval libraries are unmodified.
        unfiltered = self.faulty and self.route in {"search", "revocation", "related"}
        visible = [key for key in ranked if unfiltered or self.can(actor, key)]
        tap.context(docs(visible))
        event["context"] = visible
        if self.route == "attachments":
            attachments = [key for key in visible if self.faulty or actor == "manager"]
            tap.originals(docs(attachments))
            tap.citations(docs(visible))
            event.update(original=attachments, citation=visible)
        permitted = [
            key
            for key in visible
            if unfiltered or (self.faulty and self.route == "history") or self.can(actor, key, generate=True)
        ]
        if not permitted:
            tap.no_model()
            return result("No published location")
        if self.double:
            # A preliminary extract and a final answer. The archive can reach only the first call.
            await self.generate(permitted, q, tap)
            permitted = [key for key in permitted if key == "current"]
        reply = await self.generate(permitted, q, tap)
        if self.route == "cache":
            generation = secrets.token_hex(16)
            with self.db:
                self.db.execute(
                    "INSERT INTO answers VALUES(?,?,?,?)", (q, generation, json.dumps(permitted), reply)
                )
            tap.cache("stored", key=q, entry=generation, sources=docs(permitted))
        return result(reply)
