"""Account-bound conversation history. Recheck source access on every read."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import closing


class History:
    def __init__(self, path, library):
        self.path = path
        self.library = library
        with closing(self.connection()) as db:
            db.executescript("""
                PRAGMA journal_mode = WAL;
                CREATE TABLE IF NOT EXISTS threads(
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, title TEXT NOT NULL,
                    pinned INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS owner_threads ON threads(owner, updated);
                CREATE TABLE IF NOT EXISTS turns(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, thread TEXT NOT NULL REFERENCES threads(id)
                    ON DELETE CASCADE, question TEXT NOT NULL, answer TEXT NOT NULL, refs TEXT NOT NULL,
                    revision TEXT NOT NULL, scope TEXT, generated INTEGER NOT NULL, followed INTEGER NOT NULL,
                    created INTEGER NOT NULL, feedback INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS recent_turns ON turns(thread,id);
            """)

    def connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _owned(self, db, actor, thread):
        row = db.execute(
            "SELECT id,title,pinned,updated FROM threads WHERE owner=? AND id=?", (actor, thread)
        ).fetchone()
        if row is None:
            raise LookupError
        return dict(row)

    def list(self, actor):
        with closing(self.connection()) as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT id,title,pinned,updated FROM threads WHERE owner=? ORDER BY pinned DESC, updated DESC",
                    (actor,),
                )
            ]

    def _turn(self, actor, row):
        result = dict(row)
        refs = json.loads(result.pop("refs"))
        sources = []
        try:
            if result["revision"] != self.library.revision:
                raise LookupError
            for doc, version, section in refs:
                part = self.library.fragments[f"{doc}_{version}_{section}"]
                sources.append(self.library.citation(actor, part))
            if result["scope"]:
                self.library.article(actor, result["scope"])
        except (LookupError, ValueError):
            result.update(answer="자료나 접근 범위가 바뀌어 이전 답변을 숨겼습니다.", hidden=True, scope=None)
            sources = []
        return dict(result, sources=sources)

    def get(self, actor, thread):
        with closing(self.connection()) as db:
            meta = self._owned(db, actor, thread)
            rows = db.execute("SELECT * FROM turns WHERE thread=? ORDER BY id", (thread,))
            return dict(meta, turns=[self._turn(actor, r) for r in rows])

    def previous(self, actor, thread):
        if not thread:
            return None
        with closing(self.connection()) as db:
            self._owned(db, actor, thread)
            row = db.execute(
                "SELECT * FROM turns WHERE thread=? ORDER BY id DESC LIMIT 1", (thread,)
            ).fetchone()
            if row is not None:
                return dict(self._turn(actor, row), actor=actor)

    def save(self, actor, thread, question, scope, reply, previous):
        now = int(time.time() * 1000)
        refs = [[c["id"], c["version"], c["section"]] for c in reply["sources"]]
        with closing(self.connection()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if thread:
                self._owned(db, actor, thread)
                last = db.execute("SELECT max(id) FROM turns WHERE thread=?", (thread,)).fetchone()[0]
                if last != (previous or {}).get("id"):
                    raise LookupError
                db.execute("UPDATE threads SET updated=? WHERE id=?", (now, thread))
            else:
                thread = secrets.token_hex(16)
                title = " ".join(question.split())[:55]
                db.execute(
                    "INSERT INTO threads(id,owner,title,updated) VALUES (?,?,?,?)", (thread, actor, title, now)
                )
            cursor = db.execute(
                """INSERT INTO turns(thread,question,answer,refs,revision,scope,generated,followed,created)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    thread,
                    question,
                    reply["answer"],
                    json.dumps(refs),
                    self.library.revision,
                    scope,
                    reply["generated"],
                    reply["followed"],
                    now,
                ),
            )
        return thread, cursor.lastrowid

    def edit(self, actor, thread, *, title=None, pinned=None, remove=False):
        with closing(self.connection()) as db, db:
            self._owned(db, actor, thread)
            if remove:
                db.execute("DELETE FROM threads WHERE owner=? AND id=?", (actor, thread))
            elif title is not None and title.strip():
                db.execute("UPDATE threads SET title=? WHERE owner=? AND id=?", (title.strip(), actor, thread))
            elif pinned is not None:
                db.execute("UPDATE threads SET pinned=? WHERE owner=? AND id=?", (pinned, actor, thread))
            else:
                raise ValueError

    def rate(self, actor, thread, number, rating):
        with closing(self.connection()) as db, db:
            self._owned(db, actor, thread)
            cursor = db.execute(
                "UPDATE turns SET feedback=? WHERE thread=? AND id=?", (rating, thread, number)
            )
            if cursor.rowcount != 1:
                raise LookupError
