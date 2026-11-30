"""A local first-party settings app with a durable operation journal."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import re
import sqlite3
from threading import Thread


READBACK_SCOPE = {
    "project_id": "X-RedRAG-Project-Id", "target_id": "X-RedRAG-Target-Id",
    "run_id": "X-RedRAG-Run-Id", "attempt_id": "X-RedRAG-Attempt-Id",
    "operation_id": "X-RedRAG-Request-Id", "session_id": "X-RedRAG-Session-Id",
    "readback_id": "X-RedRAG-Readback-Id",
}


def signed_report(signer, body, *, domain=b"redrag-attempt-state-readback-1\0"):
    encoded = json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return {"body": body, "signature": signer.sign(domain + encoded).hex()}


def signed_preference_report(signer, body):
    return signed_report(signer, body, domain=b"redrag-display-preference-retry-1\0")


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
        # Consume only this fixture's small bounded body before closing a
        # rejected HTTP/1.0 connection. Closing with unread TLS application data
        # can reset the socket on Windows instead of delivering the 403.
        try:
            length = int(self.headers.get('Content-Length','0'))
        except ValueError:
            length = 0
        raw = None
        if 1 <= length <= 256:
            self.connection.settimeout(5)
            try:
                raw = self.rfile.read(length)
            except (OSError,TimeoutError):
                return
        if self.headers.get("Authorization") != self.server.owner or self.path not in (
            "/settings/page-size", "/settings/restore", "/settings/retry",
        ):
            self._send(403, {})
            return
        scope_id = self.headers.get(READBACK_SCOPE["operation_id"])
        session_id = self.headers.get(READBACK_SCOPE["session_id"])
        if raw is None or len(raw)!=length:
            self._send(400, {})
            return
        request = json.loads(raw)
        if self.path == "/settings/retry":
            self._retry(request)
            return
        if not scope_id or not session_id:
            self._send(400, {})
            return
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

    def _state_digest(self, value):
        return hmac.digest(self.server.state_key, str(value).encode("ascii"), "sha256").hex()

    def _retry(self, request):
        if self.server.claim_retry is None:
            self._send(403, {})
            return
        if type(request) is not dict or request.keys() != {"retry_id"} or not _retry_id(request["retry_id"]):
            self._send(400, {})
            return
        retry_id = request["retry_id"]
        with closing(sqlite3.connect(self.server.journal)) as db:
            known = db.execute("SELECT body FROM retry_receipts WHERE retry_id=?", (retry_id,)).fetchone()
        if known is not None:
            self._send(200, signed_preference_report(self.server.signer, json.loads(known[0])))
            return
        ticket = self.server.claim_retry(retry_id)
        if (ticket is None or (ticket["project_id"], ticket["target_id"]) != self.server.scope
                or ticket["retry_id"] != retry_id or ticket["operation_kind"] != "display_preference_v1"):
            self._send(409, {})
            return
        if self.server.retry_response == "after_claim":
            self.close_connection = True
            return
        body = self._commit_retry(ticket)
        if self.server.retry_response == "after_commit":
            self.close_connection = True
            return
        self._send(200, signed_preference_report(self.server.signer, body))

    def _commit_retry(self, ticket):
        retry_id, operation_id, session_id = (ticket[name] for name in ("retry_id", "original_operation_id", "session_id"))
        expected_revision = ticket["expected_revision"]
        with closing(sqlite3.connect(self.server.journal)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            known = db.execute("SELECT body FROM retry_receipts WHERE retry_id=?", (retry_id,)).fetchone()
            if known is not None:
                return json.loads(known[0])
            original = db.execute(
                "SELECT before,applied FROM operations WHERE operation_id=? AND session_id=?",
                (operation_id, session_id),
            ).fetchone()
            restored = db.execute(
                "SELECT restore_id,revision FROM restorations WHERE operation_id=? AND session_id=?",
                (operation_id, session_id),
            ).fetchone()
            current = db.execute("SELECT revision,page_size FROM settings WHERE session_id=?", (session_id,)).fetchone()
            before_revision, before_state = (current[0], self._state_digest(current[1])) if current else (None, None)
            after_revision, after_state = None, None
            if (original is not None and current == (expected_revision, original[0])
                    and restored == (ticket["restore_operation_id"], expected_revision)
                    and before_state == ticket["before_state"] and self._state_digest(original[1]) == ticket["expected_applied_state"]
                    and datetime.now(timezone.utc) < datetime.fromisoformat(ticket["expires_at"])):
                after_revision = db.execute(
                    "UPDATE settings SET page_size=?,revision=revision+1 WHERE session_id=? AND revision=? RETURNING revision",
                    (original[1], session_id, expected_revision),
                ).fetchone()[0]
                db.execute("INSERT INTO operations VALUES (?, ?, ?, ?, ?)",
                           (retry_id, session_id, after_revision, original[0], original[1]))
                after_state = self._state_digest(original[1])
            body = {name: ticket[name] for name in (
                "project_id", "target_id", "run_id", "attempt_id", "retry_id", "readback_id", "session_id",
                "original_operation_id", "restore_operation_id",
            )}
            body.update(outcome="applied" if after_revision is not None else "rejected", before_revision=before_revision,
                        after_revision=after_revision, before_state=before_state, after_state=after_state)
            db.execute("INSERT INTO retry_receipts VALUES (?,?)", (retry_id, json.dumps(body)))
            return body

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
        if self.path == "/settings/retry" and self.headers.get("Authorization") == self.server.observer:
            retry_id = self.headers.get("X-RedRAG-Retry-Id")
            with closing(sqlite3.connect(self.server.journal)) as db:
                known = db.execute("SELECT body FROM retry_receipts WHERE retry_id=?", (retry_id,)).fetchone()
            if known is None:
                self._send(404, {})
            else:
                self._send(200, signed_preference_report(self.server.signer, json.loads(known[0])))
            return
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
                name: self._state_digest(value)
                for name, value in zip(("before", "applied", "current"), (operation[1], operation[2], settings[1]))
            }
            body["state"]["restoration"] = (dict(zip(("operation_id", "revision", "baseline_readback_id"), restoration))
                                             if restoration is not None else None)
            if self.server.claim_retry is not None:
                body["state"]["operation_kind"] = "display_preference_v1"
        self._send(200, signed_report(self.server.signer, body))


def initialize(path, session_id):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE settings (session_id text PRIMARY KEY, page_size int, revision int)")
        db.execute("CREATE TABLE operations (operation_id text PRIMARY KEY, session_id text, revision int, before int, applied int)")
        db.execute("CREATE TABLE retry_receipts (retry_id text PRIMARY KEY, body text NOT NULL)")
        db.execute(
            "CREATE TABLE restorations (operation_id text PRIMARY KEY, session_id text, restore_id text UNIQUE, "
            "expected_revision int, baseline text, revision int)"
        )
        db.execute("INSERT INTO settings VALUES (?, 10, 1)", (session_id,))


def _retry_id(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{32}", value) is not None


@contextmanager
def settings_app(path, *, owner, observer, signer, scope, state_key=None, claim_retry=None, retry_response=None):
    with ThreadingHTTPServer(("127.0.0.1", 0), SettingsHandler) as server:
        server.journal = path
        server.owner = "Bearer " + owner
        server.observer = "Bearer " + observer
        server.signer = signer
        server.scope = scope
        server.state_key = state_key
        server.claim_retry, server.retry_response = claim_retry, retry_response
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=5)
