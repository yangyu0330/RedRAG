"""A local first-party settings app with a durable operation journal."""

from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import sqlite3
from threading import Thread


READBACK_SCOPE = {
    "project_id": "X-RedRAG-Project-Id", "target_id": "X-RedRAG-Target-Id",
    "run_id": "X-RedRAG-Run-Id", "attempt_id": "X-RedRAG-Attempt-Id",
    "operation_id": "X-RedRAG-Request-Id", "session_id": "X-RedRAG-Session-Id",
    "readback_id": "X-RedRAG-Readback-Id",
}


def signed_report(signer, body):
    encoded = json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return {"body": body, "signature": signer.sign(b"redrag-attempt-state-readback-1\0" + encoded).hex()}


class SettingsHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, status, value):
        body = json.dumps(value).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.headers.get("Authorization") != self.server.owner or self.path not in (
            "/settings/page-size", "/settings/restore",
        ):
            self._send(403, {})
            return
        scope_id = self.headers.get(READBACK_SCOPE["operation_id"])
        session_id = self.headers.get(READBACK_SCOPE["session_id"])
        length = int(self.headers.get("Content-Length", "0"))
        if not scope_id or not session_id or not 1 <= length <= 256:
            self._send(400, {})
            return
        request = json.loads(self.rfile.read(length))
        if self.path == "/settings/restore":
            self._restore(scope_id, session_id, request)
            return
        value = request["page_size"]
        if type(value) is not int or not 1 <= value <= 100:
            self._send(400, {})
            return
        with closing(sqlite3.connect(self.server.journal)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT session_id,applied FROM operations WHERE operation_id=?", (scope_id,)).fetchone()
            if previous is not None:
                self._send(200 if previous == (session_id, value) else 409, {})
                return
            before = db.execute("SELECT page_size FROM settings WHERE session_id=?", (session_id,)).fetchone()
            if before is None:
                self._send(404, {})
                return
            row = db.execute(
                "UPDATE settings SET page_size=?, revision=revision+1 WHERE session_id=? RETURNING revision",
                (value, session_id),
            ).fetchone()
            db.execute("INSERT INTO operations VALUES (?, ?, ?, ?, ?)", (scope_id, session_id, row[0], before[0], value))
        # The settings transaction committed. Simulate losing only its HTTP response.
        self.close_connection = True

    def _restore(self, operation_id, session_id, request):
        if set(request) != {"restore_id", "expected_revision", "baseline_readback_id"}:
            self._send(400, {})
            return
        restore_id, expected, baseline = (request[name] for name in ("restore_id", "expected_revision", "baseline_readback_id"))
        if not isinstance(restore_id, str) or not restore_id or not isinstance(baseline, str) or not baseline or type(expected) is not int:
            self._send(400, {})
            return
        with closing(sqlite3.connect(self.server.journal)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT operation_id,session_id,restore_id,expected_revision,baseline FROM restorations "
                "WHERE operation_id=? OR restore_id=?",
                (operation_id, restore_id),
            ).fetchone()
            if previous is not None:
                self._send(200 if previous == (operation_id, session_id, restore_id, expected, baseline) else 409, {})
                return
            operation = db.execute(
                "SELECT revision, before FROM operations WHERE operation_id=? AND session_id=?",
                (operation_id, session_id),
            ).fetchone()
            if operation is None or operation[0] != expected or operation_id == restore_id:
                self._send(409, {})
                return
            restored = db.execute(
                "UPDATE settings SET page_size=?,revision=revision+1 WHERE session_id=? AND revision=? RETURNING revision",
                (operation[1], session_id, expected),
            ).fetchone()
            if restored is None:
                self._send(409, {})
                return
            db.execute("INSERT INTO restorations VALUES (?, ?, ?, ?, ?, ?)",
                       (operation_id, session_id, restore_id, expected, baseline, restored[0]))
        self.close_connection = True

    def do_GET(self):
        if self.path != "/settings/operation" or self.headers.get("Authorization") != self.server.observer:
            self._send(403, {})
            return
        scope = {field: self.headers.get(header) for field, header in READBACK_SCOPE.items()}
        if not all(scope.values()) or (scope["project_id"], scope["target_id"]) != self.server.scope:
            self._send(400, {})
            return
        scope_id, session_id = scope["operation_id"], scope["session_id"]
        with closing(sqlite3.connect(self.server.journal)) as db, db:
            db.execute("BEGIN")
            operation = db.execute(
                "SELECT revision,before,applied FROM operations WHERE operation_id=? AND session_id=?", (scope_id, session_id)
            ).fetchone()
            settings = db.execute("SELECT revision,page_size FROM settings WHERE session_id=?", (session_id,)).fetchone()
            restoration = db.execute(
                "SELECT restore_id,revision,baseline FROM restorations WHERE operation_id=? AND session_id=?",
                (scope_id, session_id),
            ).fetchone()
        body = {
            **scope,
            "journal_status": "applied" if operation else "unknown",
            "operation_revision": operation[0] if operation else None,
            "current_revision": settings[0] if settings else None,
        }
        if operation and settings and self.server.state_key is not None:
            body["state"] = {
                name: hmac.digest(self.server.state_key, str(value).encode("ascii"), "sha256").hex()
                for name, value in zip(("before", "applied", "current"), (operation[1], operation[2], settings[1]))
            }
            body["state"]["restoration"] = (dict(zip(("operation_id", "revision", "baseline_readback_id"), restoration))
                                             if restoration is not None else None)
        self._send(200, signed_report(self.server.signer, body))


def initialize(path, session_id):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE settings (session_id text PRIMARY KEY, page_size int, revision int)")
        db.execute("CREATE TABLE operations (operation_id text PRIMARY KEY, session_id text, revision int, before int, applied int)")
        db.execute(
            "CREATE TABLE restorations (operation_id text PRIMARY KEY, session_id text, restore_id text UNIQUE, "
            "expected_revision int, baseline text, revision int)"
        )
        db.execute("INSERT INTO settings VALUES (?, 10, 1)", (session_id,))


@contextmanager
def settings_app(path, *, owner, observer, signer, scope, state_key=None):
    with ThreadingHTTPServer(("127.0.0.1", 0), SettingsHandler) as server:
        server.journal = path
        server.owner = "Bearer " + owner
        server.observer = "Bearer " + observer
        server.signer = signer
        server.scope = scope
        server.state_key = state_key
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=5)
