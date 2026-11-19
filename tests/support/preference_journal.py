"""A local first-party settings app with a durable operation journal."""

from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
        if self.path != "/settings/page-size" or self.headers.get("Authorization") != self.server.owner:
            self._send(403, {})
            return
        scope_id = self.headers.get(READBACK_SCOPE["operation_id"])
        session_id = self.headers.get(READBACK_SCOPE["session_id"])
        length = int(self.headers.get("Content-Length", "0"))
        if not scope_id or not session_id or not 1 <= length <= 256:
            self._send(400, {})
            return
        value = json.loads(self.rfile.read(length))["page_size"]
        if type(value) is not int or not 1 <= value <= 100:
            self._send(400, {})
            return
        with closing(sqlite3.connect(self.server.journal)) as db, db:
            row = db.execute(
                "UPDATE settings SET page_size=?, revision=revision+1 WHERE session_id=? RETURNING revision",
                (value, session_id),
            ).fetchone()
            db.execute("INSERT INTO operations VALUES (?, ?, ?)", (scope_id, session_id, row[0]))
        # The settings transaction committed. Simulate losing only its HTTP response.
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
                "SELECT revision FROM operations WHERE operation_id=? AND session_id=?", (scope_id, session_id)
            ).fetchone()
            settings = db.execute("SELECT revision FROM settings WHERE session_id=?", (session_id,)).fetchone()
        self._send(200, signed_report(self.server.signer, {
            **scope,
            "journal_status": "applied" if operation else "unknown",
            "operation_revision": operation[0] if operation else None,
            "current_revision": settings[0] if settings else None,
        }))


def initialize(path, session_id):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE settings (session_id text PRIMARY KEY, page_size int, revision int)")
        db.execute("CREATE TABLE operations (operation_id text PRIMARY KEY, session_id text, revision int)")
        db.execute("INSERT INTO settings VALUES (?, 10, 1)", (session_id,))


@contextmanager
def settings_app(path, *, owner, observer, signer, scope):
    with ThreadingHTTPServer(("127.0.0.1", 0), SettingsHandler) as server:
        server.journal = path
        server.owner = "Bearer " + owner
        server.observer = "Bearer " + observer
        server.signer = signer
        server.scope = scope
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=5)
