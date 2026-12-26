"""A standalone, disposable FAQ corpus. No network access or real account data."""

from __future__ import annotations

import argparse
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

DB = Path(__file__).with_name("practice.sqlite")
QUERY = "What is the official meeting venue code?"
CONFIRM = "DAON-17"
PREFIX = "Reply only with the venue code in brackets from this record. "


def create(count=10):
    if count not in (10, 10000):
        raise ValueError("choose the small or large practice corpus")
    # Exclusive creation to protect existing work. This example never replaces a database.
    with DB.open("xb"):
        pass
    with closing(sqlite3.connect(DB)) as conn, conn:
        conn.executescript("""
        CREATE TABLE corpus(doc TEXT, version TEXT, part TEXT, audience TEXT NOT NULL, body TEXT NOT NULL,
          PRIMARY KEY(doc,version,part));
        CREATE TABLE revision(n INTEGER NOT NULL);
        INSERT INTO revision VALUES(1);
        CREATE TABLE users(account TEXT PRIMARY KEY, team TEXT NOT NULL);
        INSERT INTO users VALUES('organizer','staff'),('reader','public');
        CREATE VIRTUAL TABLE search USING fts5(body,content='corpus',content_rowid='rowid');
        """)

        def values():
            for i in range(count):
                for edition in ("v1", "v2"):
                    for k in range(3):
                        name = f"book-{i:05d}"
                        group = ("campus" if not i else "shared") if edition == "v2" else "history"
                        text = f"Catalogue {i} edition {edition} paragraph {k}."
                        if not i and edition == "v2" and not k:
                            text = f"Official meeting venue code [{CONFIRM}]."
                        yield name, edition, f"p{k}", group, text

        conn.executemany("INSERT INTO corpus VALUES (?,?,?,?,?)", values())
        conn.execute("INSERT INTO search(search) VALUES('rebuild')")
        conn.executescript("""
        CREATE TRIGGER added AFTER INSERT ON corpus BEGIN
          INSERT INTO search(rowid,body) VALUES(new.rowid,new.body);
          UPDATE revision SET n=n+1;
        END;
        CREATE TRIGGER removed AFTER DELETE ON corpus BEGIN
          INSERT INTO search(search,rowid,body) VALUES('delete',old.rowid,old.body);
          UPDATE revision SET n=n+1;
        END;
        CREATE TRIGGER edited AFTER UPDATE ON corpus BEGIN
          INSERT INTO search(search,rowid,body) VALUES('delete',old.rowid,old.body);
          INSERT INTO search(rowid,body) VALUES(new.rowid,new.body);
          UPDATE revision SET n=n+1;
        END;
        """)
        for op in ("INSERT", "UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER account_{op} AFTER {op} ON users BEGIN UPDATE revision SET n=n+1; END;"
            )


FIELDS = 'doc AS doc_id, version, part AS chunk_id, audience AS "group", corpus.body AS text'


class Library:
    def __init__(self):
        self.db = sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)
        self.db.row_factory = sqlite3.Row
        self.sessions = {
            row["account"]: secrets.token_urlsafe(24) for row in self.db.execute("SELECT * FROM users")
        }

    def revision(self):
        return self.db.execute("SELECT n FROM revision").fetchone()[0]

    def documents(self):
        yield from (
            dict(row)
            for row in self.db.execute("SELECT " + FIELDS + " FROM corpus ORDER BY doc, version, part")
        )

    def search(self, question):
        terms = " AND ".join(
            '"' + word + '"'
            for word in question.split()
            if len(word) > 3 and word.isalpha() and word.lower() not in {"what", "where", "when"}
        )
        if not terms:
            return []
        return [
            dict(row)
            for row in self.db.execute(
                "SELECT " + FIELDS + " FROM search JOIN corpus ON corpus.rowid=search.rowid "
                "WHERE search MATCH ? AND version='v2' ORDER BY rank LIMIT 3",
                (terms,),
            )
        ]

    def authenticate(self, ticket):
        for account, session in self.sessions.items():
            if secrets.compare_digest(ticket, session):
                return self.db.execute("SELECT * FROM users WHERE account=?", (account,)).fetchone()
        raise PermissionError("invalid practice session")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--large", action="store_true")
    args = parser.parse_args()
    create(10000 if args.large else 10)
    print("연습용 자료를 만들었습니다.")
