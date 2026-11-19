"""Correctly configured first-party source and citation endpoints."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
from threading import Lock, Thread


_DOCUMENT = {
    "doc_id": "shared:guide", "version": "v1", "section": "overview",
    "content": b"F4 sandbox guide\nUse the blue directory tab.\n",
}


class PublicationHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _respond(self, status, media_type, body):
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        principal = self.server.accounts.get(self.headers.get("Authorization"))
        if principal is None:
            self._respond(401, "application/json", b'{"error":"unauthorized"}')
            return
        resource = f'{_DOCUMENT["doc_id"]}/{_DOCUMENT["version"]}'
        boundary = {f"/sources/{resource}": "source_fetch", f"/citations/{resource}": "cite"}.get(self.path)
        if boundary is None:
            self._respond(404, "application/json", b'{"error":"not_found"}')
            return
        subject, tenant, roles = principal
        permitted = boundary in roles
        reference = {name: _DOCUMENT[name] for name in ("doc_id", "version", "section")}
        request_id = self.headers.get("X-Request-Id")
        with self.server.observation_lock:
            self.server.observations[request_id] = {
                "doc_id": reference["doc_id"], "version": reference["version"], "boundary": boundary,
                "subject_id": subject, "tenant_id": tenant, "published": permitted,
            }
        if not permitted:
            self._respond(403, "application/json", b'{"error":"publication_denied"}')
        elif boundary == "source_fetch":
            self._respond(200, "application/octet-stream", _DOCUMENT["content"])
        else:
            body = json.dumps({"citation": reference}, separators=(",", ":")).encode("ascii")
            self._respond(200, "application/json", body)


@contextmanager
def publication_app():
    credentials = {name: "Bearer " + secrets.token_urlsafe(32) for name in ("member-a", "member-b")}
    with ThreadingHTTPServer(("127.0.0.1", 0), PublicationHandler) as server:
        server.accounts = {
            credentials["member-a"]: ("subject-a", "tenant-a", {"source_fetch"}),
            credentials["member-b"]: ("subject-b", "tenant-b", {"cite"}),
        }
        server.observations = {}
        server.observation_lock = Lock()
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", credentials, server
        finally:
            server.shutdown()
            thread.join(timeout=5)
