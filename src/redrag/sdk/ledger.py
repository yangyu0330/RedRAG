"""Same-user, same-machine handoff between a test process and the local web UI.

One private ledger per project. Neither side needs an HTTP ingestion endpoint,
a chatbot address, or a database password. This is not a cross-user trust boundary.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from redrag.core.provenance import canonical

_ALIAS = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,63}")


class LocalError(ValueError):
    """Fixed error codes only. No source data or exception strings in the UI."""


def identifier(value: str) -> str:
    # Local aliases, not email addresses, URLs, arbitrary metadata or secrets.
    if type(value) is not str or not _ALIAS.fullmatch(value):
        raise LocalError("invalid_alias")
    return value


def fingerprint(key: bytes, purpose: str, value) -> str:
    return hmac.digest(key, purpose.encode("ascii") + b"\0" + canonical(value), "sha256").hex()


def _home() -> Path:
    directory = os.environ.get("REDRAG_SDK_HOME")
    if directory:
        if not Path(directory).is_absolute():
            raise LocalError("absolute_home_required")
        return Path(directory)
    return Path.home() / ".redrag" / "local-v1"


def _location(project_id: str | None) -> tuple[str, str]:
    if project_id is None:
        path = os.path.normcase(str(Path.cwd().resolve()))
        # Keep paths out of records, and local-only projects out of the web namespace.
        name = hashlib.sha256(path.encode()).hexdigest()[:32]
        return name, "personal-" + name
    if type(project_id) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", project_id):
        raise LocalError("invalid_project")
    return project_id, "web-" + hashlib.sha256(project_id.encode()).hexdigest()


class Ledger:
    @staticmethod
    def exists(project_id: str | None = None) -> bool:
        return (_home() / _location(project_id)[1] / "metadata.sqlite3").is_file()

    def __init__(self, project_id: str | None = None):
        self.project_id, folder = _location(project_id)
        self.directory = _home() / folder
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.directory / "metadata.sqlite3"
        key_file = self.directory / "local.key"
        with self.connection(write=True) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
                raise LocalError("unsupported_ledger")
            if not key_file.exists():
                if db.execute("PRAGMA user_version").fetchone()[0]:
                    raise LocalError("local_key_missing")
                with os.fdopen(os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                    stream.write(secrets.token_bytes(32))
            self._key = key_file.read_bytes()
            if len(self._key) != 32:
                raise LocalError("local_key_missing")
            db.execute("""CREATE TABLE IF NOT EXISTS records(
                number INTEGER PRIMARY KEY, run TEXT NOT NULL UNIQUE, group_id TEXT NOT NULL,
                created INTEGER NOT NULL, approval TEXT, payload BLOB NOT NULL, seal TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS by_approval ON records(approval, number DESC)")
            db.execute("CREATE INDEX IF NOT EXISTS by_case ON records(group_id, number DESC)")
            db.execute("""CREATE TABLE IF NOT EXISTS approvals(
                group_id TEXT PRIMARY KEY, payload BLOB NOT NULL, seal TEXT NOT NULL)""")
            db.execute("PRAGMA user_version = 1")

    @contextmanager
    def connection(self, *, write=False):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()

    def key(self, purpose: str) -> bytes:
        return hmac.digest(self._key, ("redrag-sdk-v1:" + self.project_id + ":" + purpose).encode(), "sha256")

    def _seal(self, purpose: str, record: dict) -> tuple[bytes, str]:
        payload = canonical(record)
        if len(payload) > 512 * 1024:
            raise LocalError("record_too_large")
        return payload, hmac.digest(self.key(purpose), payload, "sha256").hex()

    def _read(self, purpose: str, row) -> dict:
        if row is None:
            raise LocalError("not_found")
        raw = row["payload"]
        if not hmac.compare_digest(row["seal"], hmac.digest(self.key(purpose), raw, "sha256").hex()):
            raise LocalError("invalid_ledger")
        item = json.loads(raw)
        if item["group_id"] != row["group_id"]:
            raise LocalError("invalid_ledger")
        if purpose == "record" and (item["id"] != row["run"] or item["approval"] != row["approval"]
                                    or item["created"] != row["created"]):
            raise LocalError("invalid_ledger")
        return item

    def get(self, run: str) -> dict:
        with self.connection() as db:
            return self._read("record", db.execute("SELECT * FROM records WHERE run=?", (run,)).fetchone())

    def recent(self, *, group_id: str | None = None, limit=30) -> list[dict]:
        with self.connection() as db:
            query = "SELECT * FROM records"
            values = ()
            if group_id is not None:
                query += " WHERE group_id=?"
                values = (group_id,)
            rows = db.execute(query + " ORDER BY number DESC LIMIT ?", (*values, limit))
            return [self._read("record", row) for row in rows]

    def latest(self, approval: str | None = None) -> str | None:
        with self.connection() as db:
            if approval is None:
                row = db.execute("SELECT * FROM records ORDER BY number DESC LIMIT 1").fetchone()
            else:
                row = db.execute("SELECT * FROM records WHERE approval=? ORDER BY number DESC LIMIT 1",
                                 (approval,)).fetchone()
            return self._read("record", row)["id"] if row is not None else None

    def _approval(self, db, group_id):
        row = db.execute("SELECT * FROM approvals WHERE group_id=?", (group_id,)).fetchone()
        return self._read("approval", row) if row else None

    def approval(self, group_id: str) -> dict | None:
        with self.connection() as db:
            return self._approval(db, group_id)

    def suggestion(self, record: dict) -> list[str] | None:
        """Reuse only unanimous, independently approved choices. No execution is evaluated here."""
        if not record["profile"]:
            return None
        choices = None
        with self.connection() as db:
            for row in db.execute("SELECT * FROM approvals WHERE group_id<>?", (record["group_id"],)):
                approval = self._read("approval", row)
                if any(approval["binding"][key] != record[key]
                       for key in ("identity", "profile", "dataset", "resources")):
                    continue
                if choices is not None and choices != approval["permissions"]:
                    return None
                choices = approval["permissions"]
        return choices

    def set_approval(self, group_id: str, item: dict | None, expected: str) -> None:
        """A stale browser tab cannot silently overwrite a newer decision."""
        with self.connection(write=True) as db:
            prior = self._approval(db, group_id)
            if (prior["id"] if prior else "") != expected:
                raise LocalError("approval_changed")
            if item is None:
                db.execute("DELETE FROM approvals WHERE group_id=?", (group_id,))
                return
            if item["group_id"] != group_id:
                raise LocalError("wrong_case")
            db.execute("INSERT OR REPLACE INTO approvals VALUES(?,?,?)",
                       (group_id, *self._seal("approval", item)))

    def append(self, item: dict, *, reference: str | None, compare: Callable[[dict, dict | None], dict]) -> None:
        with self.connection(write=True) as db:
            # Expire records, resolve the baseline and insert the new run as
            # one transaction. This save itself may retire the selected run.
            db.execute("DELETE FROM records WHERE created < ?", (int(time.time()) - 30 * 86400,))
            db.execute("DELETE FROM records WHERE number NOT IN (SELECT number FROM records ORDER BY number DESC LIMIT 499)")
            if reference is not None:
                row = db.execute("SELECT * FROM records WHERE run=?", (reference,)).fetchone()
                item["comparison"] = compare(item, self._read("record", row) if row else None)
            db.execute("INSERT INTO records(run,group_id,created,approval,payload,seal) VALUES(?,?,?,?,?,?)",
                       (item["id"], item["group_id"], item["created"], item["approval"], *self._seal("record", item)))
