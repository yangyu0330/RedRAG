"""Single-presenter loopback service. The browser never receives a provider key."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import sys
from tempfile import TemporaryDirectory
import threading

from engines import (EDITION, GUIDES, HERE, MODEL, PAST, RELEASES, LocalError, compare, complete,
                     load_upstream, standard_question, suggest)


MAX_CALLS = 24
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
         "/style.css": ("style.css", "text/css")}


class Desk:
    def __init__(self, bots, *, key=None):
        self.bots = bots
        self._key = None
        self._lock = threading.Lock()
        self.calls = 0
        self.pending = threading.Event()
        self.stop = threading.Event()
        self.busy = threading.Lock()
        self.nonce = secrets.token_urlsafe(24)
        self.message = ""
        if key:
            self.attach(key)
        # The first view is always a fresh, unbilled extraction, even when a key is configured.
        first = next(iter(GUIDES.values()))["question"]
        self.first = compare(bots, first, PAST)

    def state(self):
        with self._lock:
            return dict(app="redrag-campus-1", configured=bool(self._key), asking=self.pending.is_set(),
                        notice=self.message, calls=self.calls, limit=MAX_CALLS, model=MODEL)

    def init(self):
        topics = [{k: item[k] for k in ("key", "title", "short", "question")} for item in GUIDES.values()]
        refs = {k: dict(name=v["name"], revision=v["revision"]) for k, v in RELEASES.items()}
        return dict(state=self.state(), nonce=self.nonce, topics=topics, releases=refs, preview=self.first)

    def attach(self, value):
        with self._lock:
            if value and value.startswith("sk-") and value.isascii() and value.isprintable() and (
                    " " not in value and 24 <= len(value) <= 512):
                self._key = value
                self.message = ""
            else:
                self.message = "키 형식을 확인해 주세요." if value else "입력을 취소했습니다."
            self.pending.clear()

    def forget(self):
        with self._lock:
            self._key = None
            self.message = ""

    def _claim(self):
        with self._lock:
            if not self._key:
                raise LocalError("key_required")
            if self.calls >= MAX_CALLS:
                raise LocalError("call_limit")
            self.calls += 1
            return self._key

    def _answer(self, messages, trace):
        return complete(messages, self._claim(), trace)

    def act(self, path, data):
        if type(data) is not dict:
            raise LocalError("invalid_request")
        if not self.busy.acquire(blocking=False):
            raise LocalError("busy")
        try:
            if self.pending.is_set():
                raise LocalError("busy")
            if path == "/api/connect" and not data:
                self.message = ""
                self.pending.set()
                return {}
            if path == "/api/forget" and not data:
                self.forget()
                return {}
            if path == "/api/stop" and not data:
                self.forget()
                self.stop.set()
                return {}
            if path == "/api/compare" and set(data) == {"question", "year", "mode"}:
                question = standard_question(data["question"])
                if data["year"] not in (PAST, EDITION) or data["mode"] not in ("api", "extract"):
                    raise LocalError("invalid_request")
                api = data["mode"] == "api"
                if api:
                    with self._lock:
                        if not self._key:
                            raise LocalError("key_required")
                        if self.calls + 2 > MAX_CALLS:
                            raise LocalError("call_limit")
                result = compare(self.bots, question, data["year"], self._answer if api else None)
                return dict(pair=result)
            if path in ("/api/suggest", "/api/summary") and set(data) == {"topic", "year"}:
                if type(data["topic"]) is not str or data["topic"] not in GUIDES or data["year"] not in (EDITION, PAST):
                    raise LocalError("invalid_request")
                result = suggest(data["topic"], self._claim(), summary=path == "/api/summary", edition=data["year"])
                if not result:
                    raise LocalError("invalid_openai_response")
                return dict(suggestion=result)
            raise LocalError("invalid_request")
        finally:
            self.busy.release()


def enter_key(desk):
    """Run only on the presenter's desktop, on the main thread. Never send a key to the browser."""
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title("RedRAG  ·  OpenAI API")
    root.resizable(False, False)
    root.attributes("-topmost", True)
    root.configure(bg="white")
    frame = tk.Frame(root, bg="white", padx=26, pady=24)
    frame.pack()
    tk.Label(frame, bg="white", text="발표용 OpenAI API 연결", font=("Malgun Gothic", 15, "bold"),
             fg="#152d3b").pack(anchor="w")
    tk.Label(frame, bg="white", text="이 프로그램에서만 사용합니다. 연결을 끊거나 종료하면 키를 지웁니다.\n"
             "사용한 만큼 비용이 발생할 수 있습니다. 질문과 예시 자료만 전송하세요.",
             justify="left", fg="#425663", pady=12, font=("Malgun Gothic", 10)).pack(anchor="w")
    field = ttk.Entry(frame, show="●", width=50, font=("Consolas", 11), exportselection=False)
    field.pack(fill="x", ipady=5)
    actions = tk.Frame(frame, bg="white", pady=12)
    actions.pack(fill="x")

    def finish(accepted):
        desk.attach(field.get().strip() if accepted else None)
        field.delete(0, tk.END)
        root.destroy()

    ttk.Button(actions, text="이 세션에 연결", command=lambda: finish(True)).pack(side="right", padx=(8, 0))
    ttk.Button(actions, text="취소", command=lambda: finish(False)).pack(side="right")
    root.bind("<Return>", lambda _: finish(True))
    root.bind("<Escape>", lambda _: finish(False))
    root.protocol("WM_DELETE_WINDOW", lambda: finish(False))
    root.after(120_000, lambda: finish(False))
    root.update_idletasks()
    root.geometry(f"+{max(0,(root.winfo_screenwidth()-root.winfo_width())//2)}"
                  f"+{max(0,(root.winfo_screenheight()-root.winfo_height())//2)}")
    field.focus_force()
    root.mainloop()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(6)

    def send(self, value, status=200, kind="application/json"):
        body = value if type(value) is bytes else json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; "
                         "object-src 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != self.server.expected:
            return self.send({}, 403)
        if self.path in FILES:
            file, kind = FILES[self.path]
            return self.send((HERE / file).read_bytes(), kind=kind)
        if self.path == "/api/status":
            return self.send(self.server.desk.state())
        if self.path == "/api/start":
            return self.send(self.server.desk.init())
        self.send({}, 404)

    def do_POST(self):
        desk = self.server.desk
        if (self.headers.get("Host") != self.server.expected
                or self.headers.get("Origin") != "http://" + self.server.expected
                or self.headers.get("X-Campus-Session") != desk.nonce
                or self.headers.get_content_type() != "application/json"):
            return self.send(dict(error="refresh"), 403)
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or len(length) > 4 or not 1 <= int(length) <= 2048:
            return self.send(dict(error="invalid_request"), 400)
        try:
            result = desk.act(self.path, json.loads(self.rfile.read(int(length))))
            self.send(dict(**result, state=desk.state()))
        except LocalError as exc:
            self.send(dict(error=str(exc), state=desk.state()), 400)
        except (ValueError, KeyError, TypeError, RecursionError):
            self.send(dict(error="invalid_request"), 400)
        except Exception:
            self.send(dict(error="unavailable"), 500)


class DemoServer(ThreadingHTTPServer):
    def __init__(self, port, desk):
        super().__init__(("127.0.0.1", port), Handler)
        self.expected = "127.0.0.1:" + str(self.server_port)
        self.desk = desk

    def handle_error(self, request, client_address):
        pass


def run(port):
    if not 1024 <= port <= 65535:
        raise SystemExit("Choose an unprivileged loopback port.")
    key = os.environ.pop("OPENAI_API_KEY", None)
    with TemporaryDirectory(prefix="redrag-campus-") as home:
        os.environ["REDRAG_SDK_HOME"] = home
        desk = Desk(load_upstream(), key=key)
        del key
        with DemoServer(port, desk) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            if sys.stdout is not None:
                print("RedRAG campus  http://" + server.expected, flush=True)
            try:
                while not desk.stop.wait(.2):
                    if desk.pending.is_set():
                        try:
                            enter_key(desk)
                        except Exception:
                            desk.message = "키 입력 창을 열지 못했습니다. Python의 Tk 설치를 확인하세요."
                            desk.pending.clear()
            finally:
                desk.forget()
                server.shutdown()
                worker.join(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18762)
    run(parser.parse_args().port)
