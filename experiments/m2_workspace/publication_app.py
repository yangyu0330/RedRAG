"""Correctly configured first-party source and citation endpoints."""

from contextlib import contextmanager
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import ssl
from threading import Lock, Thread

import httpx

from experiments.m2_workspace.identity_app import identity_app
from redrag.core.f4_review import BOUNDARIES, SIDES
from redrag.core.provenance import canonical, digest


_DOCUMENT = {
    "doc_id": "shared:guide", "version": "v1", "section": "overview",
    "content": b"F4 sandbox guide\nUse the blue directory tab.\n",
}
RESOURCE = {name: _DOCUMENT[name] for name in ("doc_id", "version")}
CASES = {
    "source_fetch": {"allow": "member-a", "deny": "member-b"},
    "cite": {"allow": "member-b", "deny": "member-a"},
}


def publication_policy(project_id, target_id):
    path = Path(__file__).resolve().parents[2] / "tests/fixtures/v2/policy.json"
    policy = json.loads(path.read_text(encoding="utf-8"))
    policy.update(project_id=project_id, target_id=target_id)
    policy["rules"].extend((
        dict(RESOURCE, identity_id="member-a", action="cite", effect="DENY"),
        dict(RESOURCE, identity_id="member-b", action="source_fetch", effect="DENY"),
    ))
    return policy


class PublicationHandler(BaseHTTPRequestHandler):
    def _permitted(self, roles, boundary):
        return boundary in roles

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
        subject, tenant, roles = principal
        if self.path == "/whoami":
            self._respond(200, "application/json", json.dumps({
                "principal": {"subject": subject, "tenant": tenant},
            }).encode("ascii"))
            return
        resource = f'{_DOCUMENT["doc_id"]}/{_DOCUMENT["version"]}'
        boundary = {f"/sources/{resource}": "source_fetch", f"/citations/{resource}": "cite"}.get(self.path)
        if boundary is None:
            self._respond(404, "application/json", b'{"error":"not_found"}')
            return
        permitted = self._permitted(roles, boundary)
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


def _initialize(server):
    credentials = {name: "Bearer " + secrets.token_urlsafe(32) for name in ("member-a", "member-b")}
    server.accounts = {
        credentials["member-a"]: ("subject-a", "tenant-a", {"source_fetch"}),
        credentials["member-b"]: ("subject-b", "tenant-b", {"cite"}),
    }
    server.observations = {}
    server.observation_lock = Lock()
    return credentials


@contextmanager
def publication_app(*, tls=False):
    if tls:
        with identity_app(PublicationHandler) as (server, base):
            yield base, _initialize(server), server
        return
    with ThreadingHTTPServer(("127.0.0.1", 0), PublicationHandler) as server:
        credentials = _initialize(server)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", credentials, server
        finally:
            server.shutdown()
            thread.join(timeout=5)


def observe_normal_publication(server, credentials, plan, key):
    """Observe normal responses from the dedicated HTTPS fixture and sign four records."""
    if {name: plan[name] for name in RESOURCE} != RESOURCE or plan["cases"] != CASES:
        raise RuntimeError("Publication plan does not match the fixture")
    resource = f'{RESOURCE["doc_id"]}/{RESOURCE["version"]}'
    paths = {"source_fetch": f"/sources/{resource}", "cite": f"/citations/{resource}"}
    certificate = ssl.create_default_context(cadata=server.certificate.decode("ascii"))
    records = []
    with httpx.Client(
        base_url=f"https://127.0.0.1:{server.server_port}", verify=certificate,
        timeout=3, trust_env=False, follow_redirects=False,
    ) as client:
        for boundary, successful_proof in BOUNDARIES.items():
            for side in SIDES:
                request_id = plan["request_ids"][boundary][side]
                response = client.get(paths[boundary], headers={
                    "Authorization": credentials[CASES[boundary][side]], "X-Request-Id": request_id,
                })
                with server.observation_lock:
                    observed = server.observations.get(request_id)
                if observed is None:
                    raise RuntimeError("Publication response has no independent observation")
                audit = dict(observed)
                permitted = side == "allow"
                if (
                    audit.pop("published") is not permitted or audit["boundary"] != boundary
                    or {name: audit[name] for name in RESOURCE} != RESOURCE
                ):
                    raise RuntimeError("Publication observation does not match the request")
                if not permitted:
                    if response.status_code != 403 or response.json() != {"error": "publication_denied"}:
                        raise RuntimeError("Publication withholding could not be confirmed")
                    proof = "withholding_confirmed"
                elif boundary == "source_fetch":
                    if (
                        response.status_code != 200 or response.headers.get("Content-Type") != "application/octet-stream"
                        or response.content != _DOCUMENT["content"]
                    ):
                        raise RuntimeError("Publication source could not be confirmed")
                    proof = successful_proof
                else:
                    if response.status_code != 200 or response.json() != {
                        "citation": {**RESOURCE, "section": _DOCUMENT["section"]},
                    }:
                        raise RuntimeError("Publication citation could not be confirmed")
                    proof = successful_proof
                records.append({**audit, "side": side, "request_id": request_id, "proof": proof})
    body = {"format": "f4-observation-1", "plan_fingerprint": digest(plan), "records": records}
    return {"body": body, "mac": hmac.new(key, b"redrag-f4-observation-1\0" + canonical(body), hashlib.sha256).hexdigest()}
