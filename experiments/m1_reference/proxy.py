"""Loopback-only independent wire observer for synthetic model requests."""

from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import secrets
import threading
from urllib.parse import urlsplit

import httpx


def validate_loopback_base(url: str) -> str:
    parsed = urlsplit(url)
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("Local model URL is invalid") from None
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not port or parsed.username is not None or parsed.password is not None or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("Reference model must use a loopback HTTP endpoint")
    return f"http://127.0.0.1:{port}"


class _Server(ThreadingHTTPServer):
    daemon_threads = True


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, status: int, content: bytes):
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def do_POST(self):
        expected = "Bearer " + self.server.proxy_key
        authorization = self.headers.get("Authorization", "")
        if self.path != "/v1/chat/completions" or not authorization.isascii() or not secrets.compare_digest(authorization, expected):
            self._send(401, b'{}')
            return
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > 65536:
            self._send(413, b'{}')
            return
        raw = self.rfile.read(int(length))
        try:
            payload = json.loads(raw.decode("utf-8"))
            if set(payload) != {"model", "messages", "temperature", "max_tokens", "stream", "cache_prompt", "chat_template_kwargs"} or payload["cache_prompt"] is not False:
                raise ValueError
            if not isinstance(payload["messages"], list) or any(set(item) != {"role", "content"} or item["role"] not in {"system", "user", "assistant"} or not isinstance(item["content"], str) for item in payload["messages"]):
                raise ValueError
        except (ValueError, UnicodeError, TypeError):
            self._send(400, b'{}')
            return
        call_id = self.headers.get("X-Reference-Call-Id", "")
        if not call_id or len(call_id) > 128 or any(not (ch.isalnum() or ch in "-_") for ch in call_id):
            self._send(400, b'{}')
            return
        record = {"call_id": call_id, "payload_sha256": hashlib.sha256(raw).hexdigest(), "payload": payload, "status": "in_flight", "usage": None, "answer": None}
        with self.server.records_lock:
            self.server.records.append(record)
        try:
            with httpx.Client(timeout=90, follow_redirects=False, trust_env=False) as client:
                response = client.post(
                    self.server.backend + "/v1/chat/completions", content=raw,
                    headers={"Authorization": "Bearer " + self.server.backend_key, "Content-Type": "application/json"},
                )
            status = response.status_code
            usage, answer = None, None
            if response.status_code == 200:
                result = response.json()
                usage = result.get("usage")
                answer = result["choices"][0]["message"]["content"]
            output = response.content
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
            status, usage, answer = "forward_error", None, None
            output = b'{}'
        with self.server.records_lock:
            record.update({"status": status, "usage": usage, "answer": answer})
        self._send(status if isinstance(status, int) else 502, output)


class WireProxy:
    """Records synthetic payload bytes independently of product SDK code."""

    def __init__(self, backend: str, backend_key: str):
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.backend = validate_loopback_base(backend)
        if not isinstance(backend_key, str) or not backend_key or any(ord(ch) < 33 or ord(ch) > 126 for ch in backend_key):
            raise ValueError("Local backend key is invalid")
        self.server.backend_key = backend_key
        self.server.proxy_key = secrets.token_urlsafe(32)
        self.server.records = []
        self.server.records_lock = threading.Lock()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    @property
    def key(self):
        return self.server.proxy_key

    def records(self):
        with self.server.records_lock:
            return deepcopy(self.server.records)
