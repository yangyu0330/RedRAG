"""Loopback-only browser transport. A model run always happens on the normal application path."""

from __future__ import annotations

import asyncio
import hmac
import json
import threading
import time
from collections import deque

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from accounts import Unauthorized
from chat import question_text
from history import History
from library import PEOPLE
from runtime import HERE, HOST, Unavailable

SESSION, DEVICE = "moa_session", "moa_device"
PROFILES = [{"id": who, **profile} for who, profile in PEOPLE.items()]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Login(Body):
    actor: str = Field(max_length=20)
    password: str | None = Field(None, max_length=150)
    grant: str | None = Field(None, max_length=80)


class Query(Body):
    question: str = Field(min_length=1, max_length=400)
    thread: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")
    scope: str | None = Field(None, max_length=64)


class Edit(Body):
    title: str | None = Field(None, min_length=1, max_length=80)
    pinned: bool | None = None


class Rating(Body):
    value: int = Field(ge=-1, le=1)


class Cancelled(Exception):
    pass


def error(text, status):
    return JSONResponse({"error": text}, status_code=status)


def create_app(assistant, base, port, local_key, shutdown):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    history = History(base / "history.sqlite", assistant.library)
    accounts = assistant.accounts
    site = f"{HOST}:{port}"
    failures = deque()
    active = threading.Lock()

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        headers = request.headers
        if headers.get("host") != site:
            return error("허용되지 않은 주소입니다.", 403)
        if request.method not in ("GET", "HEAD"):
            if request.url.path == "/desktop":
                if not hmac.compare_digest(headers.get("x-desktop", ""), local_key):
                    return error("실행기를 확인하세요.", 403)
            elif (
                headers.get("origin") != "http://" + site
                or headers.get("x-moa") != "browser"
                or headers.get("content-type", "").split(";")[0] != "application/json"
            ):
                return error("모아 창에서 다시 시도해 주세요.", 403)
            size = headers.get("content-length", "")
            if not size.isdigit() or int(size) > 8192:
                return error("입력 길이를 줄여 주세요.", 413)
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": (
                    "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                    "form-action 'self'; connect-src 'self'; img-src 'self' data:"
                ),
            }
        )
        return response

    @app.exception_handler(Unauthorized)
    async def unauthorized(request, exc):
        return error("로그인을 확인해 주세요.", 401)

    @app.exception_handler(LookupError)
    async def missing(request, exc):
        return error("열 수 없는 항목입니다.", 404)

    @app.exception_handler(ValueError)
    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return error("입력 내용을 확인해 주세요.", 422)

    @app.get("/")
    def index():
        return FileResponse(HERE / "static/index.html")

    @app.get("/static/{asset}")
    def static(asset: str):
        if asset not in {"app.js", "icons.js", "style.css", "moa.svg"}:
            raise LookupError
        return FileResponse(HERE / "static" / asset)

    def session(request):
        value = accounts.current(request.cookies.get(SESSION))
        if request.method != "GET" and not hmac.compare_digest(request.headers.get("x-csrf", ""), value.csrf):
            raise Unauthorized
        return value

    @app.post("/desktop")
    def desktop(action: str = "open"):
        if action == "stop":
            shutdown()
            return {"stopping": True}
        if action == "open":
            return {"grant": accounts.grant()}
        raise ValueError

    @app.get("/health")
    def health():
        return {"app": "moa", "busy": active.locked()}

    @app.get("/api/me")
    def me(request: Request):
        device = accounts.trusted(request.cookies.get(DEVICE))
        try:
            item = session(request)
        except Unauthorized:
            return {"user": None, "demo": device, "profiles": PROFILES}
        docs = assistant.library.list(item.actor)
        return {
            "user": {"id": item.actor, **PEOPLE[item.actor]},
            "demo": device,
            "profiles": PROFILES,
            "csrf": item.csrf,
            "docs": docs,
            "history": history.list(item.actor),
        }

    @app.post("/api/login")
    def login(request: Request, body: Login):
        now = time.monotonic()
        while failures and failures[0] < now - 60:
            failures.popleft()
        if len(failures) >= 10:
            return error("잠시 후 다시 시도해 주세요.", 429)
        device = request.cookies.get(DEVICE)
        try:
            if body.grant:
                device = accounts.claim(body.grant)
            if accounts.trusted(device) and body.password is None:
                ticket = accounts.local_login(body.actor)
            else:
                ticket = accounts.sign_in(body.actor, body.password or "")
        except Unauthorized:
            failures.append(now)
            raise
        accounts.sign_out(request.cookies.get(SESSION))
        response = JSONResponse({"ok": True})
        response.set_cookie(SESSION, ticket, httponly=True, samesite="strict")
        if body.grant:
            response.set_cookie(DEVICE, device, httponly=True, samesite="strict")
        return response

    @app.post("/api/logout")
    def logout(request: Request):
        session(request)
        accounts.sign_out(request.cookies.get(SESSION), request.cookies.get(DEVICE))
        response = JSONResponse({"ok": True})
        response.delete_cookie(SESSION)
        response.delete_cookie(DEVICE)
        return response

    @app.get("/api/documents/{name}/{version}")
    def document(name: str, version: str, request: Request):
        return assistant.library.article(session(request).actor, name, version)

    @app.get("/api/history")
    def threads(request: Request):
        return history.list(session(request).actor)

    @app.get("/api/history/{thread}")
    def detail(thread: str, request: Request):
        return history.get(session(request).actor, thread)

    @app.patch("/api/history/{thread}")
    def edit(thread: str, body: Edit, request: Request):
        history.edit(session(request).actor, thread, title=body.title, pinned=body.pinned)
        return {"ok": True}

    @app.delete("/api/history/{thread}")
    def remove(thread: str, request: Request):
        history.edit(session(request).actor, thread, remove=True)
        return {"ok": True}

    @app.post("/api/history/{thread}/{number}/feedback")
    def rate(thread: str, number: int, body: Rating, request: Request):
        history.rate(session(request).actor, thread, number, body.value)
        return {"ok": True}

    @app.post("/api/ask")
    async def ask(body: Query, request: Request):
        user = session(request)
        ticket = request.cookies[SESSION]
        question = question_text(body.question)
        previous = history.previous(user.actor, body.thread)
        if body.scope is not None:
            assistant.library.article(user.actor, body.scope)
        if not active.acquire(blocking=False):
            return error("이 PC에서 다른 답변을 작성 중입니다. 잠시 후 다시 시도해 주세요.", 409)
        queue = asyncio.Queue()
        loop = asyncio.get_running_loop()
        abort = threading.Event()

        def send(event, data):
            if abort.is_set():
                raise Cancelled
            if event == "token":
                accounts.current(ticket)
            loop.call_soon_threadsafe(queue.put_nowait, (event, data))

        def produce():
            try:
                reply = assistant.ask(ticket, question, scope=body.scope, previous=previous, emit=send)
                if abort.is_set():
                    return
                accounts.current(ticket)
                thread, number = history.save(user.actor, body.thread, question, body.scope, reply, previous)
                send("done", dict(reply, thread=thread, id=number))
            except Cancelled:
                pass
            except Unavailable as exc:
                if not abort.is_set():
                    send("error", str(exc))
            except Exception:  # noqa: BLE001 - never send raw application or document details to a client.
                if not abort.is_set():
                    send("error", "답변을 저장하지 못했어요. 대화와 로그인 상태를 확인해 주세요.")
            finally:
                active.release()
                loop.call_soon_threadsafe(queue.put_nowait, None)

        async def receive():
            try:
                while True:
                    event = await queue.get()
                    if event is None:
                        break
                    kind, data = event
                    yield json.dumps({"event": kind, "data": data}, ensure_ascii=False) + "\n"
            finally:
                abort.set()

        loop.run_in_executor(None, produce)
        return StreamingResponse(receive(), media_type="application/x-ndjson")

    return app
