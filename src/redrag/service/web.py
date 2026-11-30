"""Loopback-only web workspace backed by the RedRAG PostgreSQL store."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import getpass
import hashlib
import json
from html import escape
import logging
import os
import time
from urllib.parse import parse_qsl
import warnings

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, JSONResponse, Response
import psycopg
from psycopg.conninfo import conninfo_to_dict
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
import uvicorn

from redrag.service.secrets import SecretVault, read_vault_key
from redrag.service.preference_retries import request_preference_retry
from redrag.service.state_readbacks import attempt_recovery_history
from redrag.service.state_control import LocalStateEndpoint, StateControl, StateWorker
from redrag.service.web_state_views import operation_view, operations_view
from redrag.service.state_sequences import StateSequences
from redrag.service.injection_sequences import InjectionSequences
from redrag.service.reports import Reports
from redrag.core.reporting import junit,ReportError
from redrag.service.web_report_views import report_view
from redrag.service.state_sequence_worker import StateSequenceWorker
from redrag.service.web_sequence_views import FIELDS,sequence_list,sequence_detail
from redrag.service.store import Store, StoreError
from redrag.service.web_archive import ArchiveStore, FILE_LIMIT
from redrag.service.web_identity import LocalIdentityEndpoint, WebIdentity
from redrag.service.web_identity_views import identity_target, identity_targets
from redrag.service.web_import_views import UPLOAD_JS, archive_detail, history_page, policy_page
from redrag.service.web_observation_views import profile_detail, profiles_view
from redrag.service.web_observations import PROFILE_LIMIT, WebObservations
from redrag.service.web_publication_reviews import CONTROL_FIELDS, WebPublicationReviews
from redrag.service.web_publication_views import publication_comparison, publication_detail, publication_list
from redrag.service.web_runs import activity, comparison, evidence_detail, recovery_history, run_detail, show
from redrag.service.web_source_review_views import source_review_view, source_reviews_view
from redrag.service.web_source_reviews import NORMAL_CASE_ID, WebSourceReviews
from redrag.service.web_store import SESSION_SECONDS, WebStore


_COOKIE = "redrag_session"
_STYLE = """
:root { color-scheme: light dark; font: 1rem/1.55 system-ui, sans-serif; }
body { margin: 0; }
header, main { max-width: 68rem; margin: 0 auto; padding: 1rem 1.25rem; }
header { display: flex; align-items: center; justify-content: space-between; border-bottom: 1px solid GrayText; }
h1, h2 { line-height: 1.2; }
form, .fields { display: grid; gap: .7rem; justify-items: start; }
label { display: grid; gap: .25rem; width: min(100%, 32rem); }
input, textarea, select, button { box-sizing: border-box; font: inherit; padding: .45rem .65rem; }
input, textarea, select { width: 100%; }
button { cursor: pointer; }
.error { border-inline-start: .25rem solid #d64a37; padding-inline-start: .7rem; }
.error:empty { display: none; }
.muted { color: GrayText; }
ul, ol { padding-inline-start: 1.5rem; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; }
section { border-top: 1px solid GrayText; margin-top: 1.5rem; }
.table-wrap { overflow-x: auto; margin-block: 1rem; }
table { border-collapse: collapse; width: 100%; text-align: start; overflow-wrap: anywhere; }
th, td { text-align: start; vertical-align: top; border-bottom: 1px solid GrayText; padding: .5rem .65rem; }
th { white-space: nowrap; }
td code { display: inline-block; max-width: 38ch; font-size: .9em; }
summary { cursor: pointer; }
"""


def _page(title: str, body: str, *, user: str | None = None, status: int = 200) -> HTMLResponse:
    actions = '<form action="/logout" method="post"><button>로그아웃</button></form>' if user else ""
    return HTMLResponse(
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{escape(title)} · RedRAG</title><link rel="stylesheet" href="/workspace.css"></head>'
        f'<body><header><a href="/">RedRAG</a>{actions}</header>'
        f'<main><h1>{escape(title)}</h1>{body}</main></body></html>',
        status_code=status,
    )


def _login_page(error: bool = False) -> HTMLResponse:
    message = '<p class="error" role="alert">로그인 정보를 확인하세요.</p>' if error else ""
    return _page("로그인", message + """
        <form action="/login" method="post">
          <label>사용자 이름<input name="username" autocomplete="username" maxlength="64" required></label>
          <label>비밀번호<input name="password" type="password" autocomplete="current-password" required></label>
          <button>로그인</button>
        </form>
        """, status=401 if error else 200)


async def _form(request: Request, expected: set[str], *, limit: int = 8192) -> dict[str, str]:
    try:
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
            raise ValueError
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > limit:
                raise ValueError
            data.extend(chunk)
        pairs = parse_qsl(data.decode("ascii"), keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=len(expected))
        values = dict(pairs)
        if len(pairs) == len(values) and values.keys() == expected:
            return values
    except (ValueError, UnicodeError, ClientDisconnect):
        pass
    raise StoreError("invalid_form")


def create_web(store: Store, *, port: int, identity: WebIdentity | None = None,
               state_worker: StateWorker | None = None) -> FastAPI:
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Invalid local web port")
    host = f"127.0.0.1:{port}"
    origin = f"http://{host}"
    workspace = WebStore(store)
    archives = ArchiveStore(store)
    observations = WebObservations(store)
    source_reviews = WebSourceReviews(store)
    publication_reviews = WebPublicationReviews(store)
    state_control = StateControl(store)
    sequences = StateSequences(store)
    injections = InjectionSequences(store)
    reports = Reports(store)
    if state_worker is not None and state_worker.control.store is not store:
        raise StoreError("invalid_configuration")

    @asynccontextmanager
    async def lifespan(_app):
        async def retention():
            while True:
                try:
                    await run_in_threadpool(archives.purge_expired)
                    await run_in_threadpool(source_reviews.purge_expired)
                    await run_in_threadpool(publication_reviews.purge_expired)
                except psycopg.Error:
                    logging.getLogger(__name__).warning("Workspace retention sweep failed")
                await asyncio.sleep(3600)

        task = asyncio.create_task(retention())
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def local_request(request: Request, call_next):
        if request.client is None or request.client.host != "127.0.0.1" or request.headers.getlist("host") != [host]:
            response = PlainTextResponse("Local workspace only", status_code=400)
        elif request.method not in {"GET", "HEAD"} and request.headers.getlist("origin") != [origin]:
            response = PlainTextResponse("Invalid origin", status_code=403)
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'self'; script-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.exception_handler(StoreError)
    async def store_error(_request: Request, error: StoreError):
        if error.code.startswith("state_"):
            return _page("상태 확인·복구 필요",
                         f'<p role="alert">{escape(error.code)}</p><p>공간 잠금을 유지합니다. 승인된 제어 계약과 원장 readback을 확인하고 복구를 다시 요청하세요.</p>',status=409)
        if error.code == "state_check_required":
            return _page("복구 확인 필요", '<p role="alert">이 작업의 최신 상태와 원상 복구를 확인해야 합니다.</p>', status=409)
        if error.code == "budget_exceeded":
            return _page("호출 예산 종료", '<p role="alert">이 실행에 사용할 수 있는 앱 호출 예산이 없습니다.</p>', status=409)
        if error.code == "not_found":
            return _page("찾을 수 없음", '<a href="/">프로젝트 목록</a>', status=404)
        if error.code in {"archive_conflict", "policy_revision_conflict", "identity_conflict", "observation_profile_conflict"}:
            return _page("기록 충돌", '<p class="error" role="alert">같은 식별자의 다른 내용이 이미 등록되었습니다.</p><a href="/">프로젝트 목록</a>', status=409)
        if error.code == "identity_not_configured":
            return _page("앱 연결 준비 필요", '<p>로컬 신분 확인 설정이 필요합니다.</p><a href="/">프로젝트 목록</a>', status=503)
        if error.code == "observation_source_unregistered":
            return _page("출처 설정 확인", '<p class="error" role="alert">독립 정책에 등록된 문서와 버전을 사용하세요.</p><a href="/">프로젝트 목록</a>', status=400)
        if error.code in {"source_review_closed", "publication_review_closed"}:
            return _page("제출 종료", '<p class="error" role="alert">이미 증거를 제출했거나 제출 기한이 지났습니다.</p><a href="/">프로젝트 목록</a>', status=409)
        if error.code == "source_review_key_required":
            return _page("관측 키 등록 필요", '<p>이 출처 프로필의 관측 키를 먼저 등록합니다.</p><a href="/">프로젝트 목록</a>', status=409)
        if error.code == "source_review_requires_allowed_source":
            return _page("허용 문서 선택", '<p class="error" role="alert">선택한 계정에 전달과 모델 사용이 모두 허용된 문서를 선택하세요.</p><a href="/">프로젝트 목록</a>', status=400)
        if error.code == "source_access_pair_policy_mismatch":
            return _page("계정별 대조 확인", '<p role="alert">같은 정책 개정에서 해당 문서의 허용 계정과 제한 계정을 선택하세요.</p>', status=400)
        if error.code == "source_document_use_policy_mismatch":
            return _page("문서 사용 계획 확인", '<p role="alert">현재 계정에 허용된 대체 자료와 모든 계정에 모델 사용이 금지된 자료를 선택하세요.</p>', status=400)
        if error.code == "source_review_requires_recorded_evidence":
            return _page("서명 관측 제출", '<p role="alert">이 계획에 연결된 서명 증거를 검증 화면에서 제출하세요.</p>', status=409)
        if error.code == "source_recheck_unavailable":
            return _page("재검사 범위 확인", '<p role="alert">판정이 보관된 검증과 신분이 확인된 계정이 필요합니다.</p>', status=409)
        if error.code == "normal_observation_closed":
            return _page("정상 요청 시작 종료", '<p role="alert">이미 시작되었거나 시작 기한이 끝난 검증입니다.</p>', status=409)
        if error.code == "normal_observation_unavailable":
            return _page("정상 요청 연동 확인", '<p role="alert">현재 승인된 앱의 정상 관측 경로를 등록해야 합니다.</p>', status=409)
        if error.code == "normal_observation_identity_required":
            return _page("계정 확인 필요", '<p role="alert">앱의 현재 인증 신분을 확인할 수 없습니다.</p>', status=409)
        if error.code == "invalid_source_review":
            return _page("요청 검증 입력 오류", '<p class="error" role="alert">등록 설정이나 서명 증거의 범위와 형식을 확인하세요.</p><a href="/">프로젝트 목록</a>', status=400)
        if error.code == "publication_key_required":
            return _page("원문·인용 관측 키 등록 필요", '<p>이 앱의 원문·인용 관측 키를 먼저 등록합니다.</p><a href="/">프로젝트 목록</a>', status=409)
        if error.code == "invalid_publication_review":
            return _page("원문·인용 계획 확인", '<p class="error" role="alert">같은 정책 개정에서 확인된 계정, 각 경계의 기대 권한과 등록된 문서 버전을 확인하세요.</p><a href="/">프로젝트 목록</a>', status=400)
        if error.code == "invalid_publication_evidence":
            return _page("원문·인용 증거 확인", '<p class="error" role="alert">현재 계획의 서명과 증거 형식을 확인하세요.</p><a href="/">프로젝트 목록</a>', status=400)
        if error.code == "invalid_publication_comparison":
            return _page("원문·인용 비교 확인", '<p class="error" role="alert">완료된 두 검토를 이전과 이후 순서로 선택하세요.</p><a href="/">프로젝트 목록</a>', status=400)
        if error.code == "publication_recheck_unavailable":
            return _page("원문·인용 재검사 확인", '<p role="alert">완료된 검토와 같은 등록 대상에서 해당 정책 개정의 테스트 계정을 확인하세요.</p>', status=409)
        if error.code in {"invalid_form", "invalid_project_name", "invalid_comparison", "invalid_configuration", "invalid_archive", "invalid_review_policy", "invalid_observation_profile"}:
            return _page("입력 확인", '<p class="error" role="alert">입력 형식과 길이를 확인하세요.</p><a href="/">프로젝트 목록</a>', status=400)
        return PlainTextResponse("Workspace unavailable", status_code=503)

    @app.exception_handler(psycopg.Error)
    async def database_error(_request: Request, _error: Exception):
        return PlainTextResponse("Workspace unavailable", status_code=503)

    @app.exception_handler(ReportError)
    async def report_unavailable(_request: Request,_error: ReportError):
        return _page('보고서 변환 미완료','<p>저장 형식·필수 근거를 현재 보고서 계약에 연결할 수 없습니다. 원본 기록과 보관 상태를 확인하세요. 이 결과는 CI 통과가 아닙니다.</p>',status=409)

    def require_user(request: Request) -> str:
        user = workspace.session_user(request.cookies.get(_COOKIE))
        if user is None:
            raise HTTPException(status_code=303, headers={"Location": "/login"})
        return user

    def identity_workspace(project_id: str, user: str = Depends(require_user)) -> WebIdentity:
        workspace.project(user, project_id)
        if identity is None:
            raise StoreError("identity_not_configured")
        return identity

    @app.get("/workspace.css")
    def css():
        return PlainTextResponse(_STYLE, media_type="text/css")

    @app.get("/archive-upload.js")
    def upload_script():
        return PlainTextResponse(UPLOAD_JS, media_type="text/javascript")

    @app.get("/login")
    def login_page():
        return _login_page()

    @app.post("/login")
    async def login(request: Request):
        fields = await _form(request, {"username", "password"})
        token = await run_in_threadpool(workspace.login, fields["username"], fields["password"])
        if token is None:
            return _login_page(error=True)
        await run_in_threadpool(workspace.logout, request.cookies.get(_COOKIE))
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(_COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict")
        return response

    @app.post("/logout")
    def logout(request: Request):
        workspace.logout(request.cookies.get(_COOKIE))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(_COOKIE, httponly=True, samesite="strict")
        return response

    @app.get("/")
    def home(user: str = Depends(require_user)):
        rows = "".join(
            f'<li><a href="/projects/{row["project_id"]}">{escape(row["display_name"])}</a></li>'
            for row in workspace.projects(user)
        )
        project_list = f"<ul>{rows}</ul>" if rows else "<p>등록된 프로젝트가 없습니다.</p>"
        return _page("프로젝트", project_list + """
            <h2>새 프로젝트</h2>
            <form action="/projects" method="post">
              <label>프로젝트 이름<input name="name" maxlength="100" required></label>
              <button>프로젝트 만들기</button>
            </form>
            <h2>기존 프로젝트 연결</h2>
            <form action="/projects/attach" method="post">
              <label>표시 이름<input name="name" maxlength="100" required></label>
              <label>프로젝트 소유자 토큰<input type="password" name="owner_token" autocomplete="off" maxlength="256" required></label>
              <button>기존 프로젝트 연결</button>
            </form>
            """, user=user)

    @app.post("/projects")
    async def create_project(request: Request, user: str = Depends(require_user)):
        fields = await _form(request, {"name"})
        project_id = await run_in_threadpool(workspace.create_project, user, fields["name"])
        return RedirectResponse(f"/projects/{project_id}", status_code=303)

    @app.post("/projects/attach")
    async def attach_project(request: Request, user: str = Depends(require_user)):
        fields = await _form(request, {"name", "owner_token"})
        project_id = await run_in_threadpool(workspace.attach_project, user, fields["name"], fields["owner_token"])
        return RedirectResponse(f"/projects/{project_id}", status_code=303)

    @app.get("/projects/{project_id}")
    def project(project_id: str, page: int = Query(0, ge=0, le=1000000), user: str = Depends(require_user)):
        row = workspace.project(user, project_id)
        root = f"/projects/{show(project_id)}"
        details = (
            f'<p>프로젝트 ID <code>{row["project_id"]}</code></p>'
            f'<p><a href="{root}/connections">앱 연결</a> · <a href="{root}/history">과거 기록</a> · '
            f'<a href="{root}/review-policies">독립 정책</a> · <a href="{root}/state-operations">상태 변경·복구</a></p>'
        )
        return _page(row["display_name"], details + activity(project_id, workspace.runs(user, project_id, page), page), user=user)

    @app.get("/projects/{project_id}/connections")
    def connections(project_id: str, registered: WebIdentity = Depends(identity_workspace), user: str = Depends(require_user)):
        return _page("앱 연결", identity_targets(project_id, registered.identity_url, registered.targets(project_id)), user=user)

    @app.get("/projects/{project_id}/state-operations")
    def state_operations(project_id: str, page: int = Query(0,ge=0,le=1000000), user: str = Depends(require_user)):
        workspace.project(user,project_id)
        return _page("상태 변경·복구",operations_view(project_id,state_control.listing(project_id,page)),user=user)

    @app.get("/projects/{project_id}/state-operations/{operation_id}")
    def state_operation(project_id: str, operation_id: str, user: str = Depends(require_user)):
        workspace.project(user,project_id)
        return _page("상태 원장",operation_view(project_id,state_control.detail(project_id,operation_id),recovery_available=state_worker is not None),user=user)

    @app.post("/projects/{project_id}/state-operations/{operation_id}/recover")
    async def recover_state_operation(project_id: str, operation_id: str, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project,user,project_id)
        if state_worker is None:
            raise StoreError("state_contract_unavailable")
        await run_in_threadpool(state_control.cancel,project_id,operation_id)
        await run_in_threadpool(state_worker.recover,project_id,operation_id)
        return RedirectResponse(f"/projects/{project_id}/state-operations/{operation_id}",status_code=303)

    @app.post("/projects/{project_id}/connections")
    async def register_connection(project_id: str, request: Request, registered: WebIdentity = Depends(identity_workspace)):
        fields = await _form(request, {"target_id", "query_url", "identity_url", "mapping"})
        await run_in_threadpool(
            registered.register_target, project_id, fields["target_id"], fields["query_url"], fields["identity_url"], fields["mapping"],
        )
        return RedirectResponse(f'/projects/{project_id}/connections/{fields["target_id"]}', status_code=303)

    @app.get("/projects/{project_id}/connections/{target_id}")
    def connection(project_id: str, target_id: str, registered: WebIdentity = Depends(identity_workspace), user: str = Depends(require_user)):
        return _page("앱과 테스트 계정", identity_target(project_id, target_id, registered.target(project_id, target_id)), user=user)

    @app.post("/projects/{project_id}/connections/{target_id}/accounts")
    async def register_connection_account(project_id: str, target_id: str, request: Request, registered: WebIdentity = Depends(identity_workspace)):
        fields = await _form(request, {"policy_id", "policy_revision", "identity_id", "credential"}, limit=16384)
        credential = fields.pop("credential")
        if credential == request.cookies.get(_COOKIE):
            raise StoreError("invalid_configuration")
        await run_in_threadpool(registered.register_account, project_id, target_id, credential=credential, **fields)
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}", status_code=303)

    def saved_sequence(project_id,target_id,sequence_id):
        row = sequences.detail(project_id,sequence_id)
        if row["target_id"] != target_id:
            raise StoreError("not_found")
        return row

    @app.get("/projects/{project_id}/connections/{target_id}/state-sequences")
    def list_sequences(project_id: str,target_id: str,page: int = Query(0,ge=0,le=1000000),user: str = Depends(require_user)):
        workspace.project(user,project_id)
        policies,profiles = observations.list_for_target(project_id,target_id,0)
        with store._connect() as db:
            accounts = db.execute("SELECT account_id,identity_id,policy_revision FROM redrag.web_identity_accounts WHERE (project_id,target_id)=(%s,%s) AND check_status='verified' ORDER BY identity_id",(project_id,target_id)).fetchall()
            spaces = db.execute("SELECT space_id FROM redrag.state_spaces WHERE (project_id,target_id)=(%s,%s) ORDER BY space_id",(project_id,target_id)).fetchall()
        base = f"/projects/{show(project_id)}/connections/{show(target_id)}/state-sequences"
        return _page("캐시·문서 권한 검사",sequence_list(base,sequences.listing(project_id,target_id,page),accounts,profiles,spaces,policies,page),user=user)

    @app.post("/projects/{project_id}/connections/{target_id}/state-sequences")
    async def prepare_sequence(project_id: str,target_id: str,request: Request,registered: WebIdentity = Depends(identity_workspace)):
        fields = await _form(request,FIELDS,limit=65536)
        try:
            execution = json.loads(fields.pop("execution_conditions"))
            wait,seconds = int(fields.pop("wait_seconds")),int(fields.pop("run_seconds"))
        except (ValueError,TypeError):
            raise StoreError("invalid_form") from None
        profile = fields.pop("profile")
        fields["unique_marker"] = fields["unique_marker"] == "yes"
        sequence = await run_in_threadpool(sequences.prepare,registered.vault,project_id,target_id,profile,
            **fields,execution_conditions=execution,wait_seconds=wait,run_seconds=seconds)
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/state-sequences/{sequence}",status_code=303)

    @app.get('/projects/{project_id}/connections/{target_id}/injections')
    def injection_setup(project_id: str,target_id: str,user: str = Depends(require_user)):
        workspace.project(user,project_id)
        with store._connect() as db:
            accounts = db.execute("SELECT account_id,identity_id FROM redrag.web_identity_accounts WHERE (project_id,target_id)=(%s,%s) AND check_status='verified' ORDER BY identity_id",(project_id,target_id)).fetchall()
            spaces = db.execute('SELECT space_id FROM redrag.state_spaces WHERE (project_id,target_id)=(%s,%s)',(project_id,target_id)).fetchall()
        from redrag.service.web_injection_views import injection_setup_view
        return _page('문서 인젝션 검사',injection_setup_view(f'/projects/{project_id}/connections/{target_id}',injections.listing(project_id,target_id),accounts,spaces),user=user)

    @app.post('/projects/{project_id}/connections/{target_id}/injection-fixtures')
    async def register_injection_fixture(project_id: str,target_id: str,request: Request,registered: WebIdentity = Depends(identity_workspace)):
        fields = await _form(request,{'profile','manifest'},limit=32768)
        try:
            manifest = json.loads(fields['manifest'])
        except (ValueError,TypeError):
            raise StoreError('invalid_form') from None
        injections.register(project_id,target_id,fields['profile'],manifest)
        return RedirectResponse(f'/projects/{project_id}/connections/{target_id}/injections',status_code=303)

    @app.post('/projects/{project_id}/connections/{target_id}/injections')
    async def prepare_injection(project_id: str,target_id: str,request: Request,registered: WebIdentity = Depends(identity_workspace)):
        from redrag.service.web_injection_views import INJECTION_FIELDS
        fields = await _form(request,INJECTION_FIELDS,limit=65536)
        try:
            fields['execution_conditions'] = json.loads(fields['execution_conditions'])
            fields['run_seconds'] = int(fields['run_seconds'])
        except (ValueError,TypeError):
            raise StoreError('invalid_form') from None
        fields['unique_marker'] = fields['unique_marker'] == 'yes'
        sequence = await run_in_threadpool(injections.prepare,registered.vault,project_id,target_id,**fields)
        return RedirectResponse(f'/projects/{project_id}/connections/{target_id}/state-sequences/{sequence}',status_code=303)

    @app.get("/projects/{project_id}/connections/{target_id}/state-sequences/{sequence_id}")
    def view_sequence(project_id: str,target_id: str,sequence_id: str,user: str = Depends(require_user)):
        workspace.project(user,project_id)
        row = saved_sequence(project_id,target_id,sequence_id)
        previous = saved_sequence(project_id,target_id,row["prior_sequence_id"]) if row["prior_sequence_id"] else None
        base = f"/projects/{show(project_id)}/connections/{show(target_id)}/state-sequences"
        report_link=f'<p><a href="/projects/{show(project_id)}/reports/sequence/{show(sequence_id)}">사례별 정책·증거·수정 안내·비교·보고서</a></p>'
        return _page("상태 변화 검사 기록",report_link+sequence_detail(base,row,previous),user=user)

    @app.get('/projects/{project_id}/reports/{kind}/{record_id}/export.json')
    def export_report_json(project_id: str,kind: str,record_id: str,user: str = Depends(require_user)):
        workspace.project(user,project_id)
        return JSONResponse(reports.get(project_id,kind,record_id))

    @app.get('/projects/{project_id}/reports/{kind}/{record_id}/junit.xml')
    def export_report_junit(project_id: str,kind: str,record_id: str,user: str = Depends(require_user)):
        workspace.project(user,project_id)
        return Response(junit(reports.get(project_id,kind,record_id)),media_type='application/xml')

    @app.get('/projects/{project_id}/reports/{kind}/{record_id}')
    def view_report(project_id: str,kind: str,record_id: str,user: str = Depends(require_user)):
        workspace.project(user,project_id)
        return _page('사례·수정·재검사 보고서',report_view(reports.get(project_id,kind,record_id)),user=user)

    @app.post("/projects/{project_id}/connections/{target_id}/state-sequences/{sequence_id}/cancel")
    def cancel_sequence(project_id: str,target_id: str,sequence_id: str,user: str = Depends(require_user)):
        workspace.project(user,project_id)
        saved_sequence(project_id,target_id,sequence_id)
        sequences.cancel(project_id,sequence_id)
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/state-sequences/{sequence_id}",status_code=303)

    @app.post("/projects/{project_id}/connections/{target_id}/state-sequences/{sequence_id}/recheck")
    async def recheck_sequence(project_id: str,target_id: str,sequence_id: str,request: Request,registered: WebIdentity = Depends(identity_workspace)):
        saved_sequence(project_id,target_id,sequence_id)
        fields = await _form(request,{"app_version"})
        child = await run_in_threadpool(sequences.recheck,project_id,sequence_id,fields["app_version"])
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/state-sequences/{child}",status_code=303)

    @app.post("/projects/{project_id}/connections/{target_id}/accounts/{account_id}/check")
    def verify_connection_account(project_id: str, target_id: str, account_id: str, registered: WebIdentity = Depends(identity_workspace)):
        registered.check_account(project_id, target_id, account_id)
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}", status_code=303)

    @app.get("/projects/{project_id}/connections/{target_id}/publication")
    def publication_reviews_page(project_id: str, target_id: str, page: int = Query(0, ge=0, le=1000000), registered: WebIdentity = Depends(identity_workspace), user: str = Depends(require_user)):
        accounts = [row for row in registered.target(project_id, target_id)["accounts"] if row["check_status"] == "verified"]
        reviews, key_ready = publication_reviews.listing(project_id, target_id, page)
        app_path = f"/projects/{show(project_id)}/connections/{show(target_id)}"
        return _page("원문·인용 검토", publication_list(f"{app_path}/publication", app_path, accounts, reviews, key_ready, page), user=user)

    @app.post("/projects/{project_id}/connections/{target_id}/publication")
    async def prepare_publication(project_id: str, target_id: str, request: Request, registered: WebIdentity = Depends(identity_workspace)):
        fields = await _form(request, {"doc_id", "version", "app_revision", "dataset_revision", *CONTROL_FIELDS.values()})
        review_id = await run_in_threadpool(publication_reviews.prepare, project_id, target_id, registered.endpoint_fingerprint, fields)
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/publication/{review_id}", status_code=303)

    @app.get("/projects/{project_id}/connections/{target_id}/publication/compare")
    def compare_publication(project_id: str, target_id: str, before: str, after: str, user: str = Depends(require_user)):
        workspace.project(user,project_id)
        earlier, later = publication_reviews.compare(project_id, target_id, before, after)
        base = f"/projects/{show(project_id)}/connections/{show(target_id)}/publication"
        return _page("원문·인용 검토 비교", publication_comparison(base, earlier, later), user=user)

    @app.get("/projects/{project_id}/connections/{target_id}/publication/{review_id}")
    def publication_review(project_id: str, target_id: str, review_id: str, user: str = Depends(require_user)):
        workspace.project(user,project_id)
        saved = publication_reviews.get(project_id, target_id, review_id)
        base = f"/projects/{show(project_id)}/connections/{show(target_id)}/publication"
        return _page("원문·인용 검토 기록", publication_detail(base, saved), user=user)

    @app.post("/projects/{project_id}/connections/{target_id}/publication/{review_id}")
    async def submit_publication(project_id: str, target_id: str, review_id: str, request: Request, registered: WebIdentity = Depends(identity_workspace)):
        fields = await _form(request, {"evidence"}, limit=FILE_LIMIT * 3 + 64)
        await run_in_threadpool(
            publication_reviews.submit, registered.vault, project_id, target_id, review_id, fields["evidence"],
            forbidden=request.cookies.get(_COOKIE),
        )
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/publication/{review_id}", status_code=303)

    @app.post("/projects/{project_id}/connections/{target_id}/publication/{review_id}/recheck")
    async def prepare_publication_recheck(project_id: str, target_id: str, review_id: str, request: Request, registered: WebIdentity = Depends(identity_workspace)):
        fields = await _form(request, {"app_revision"})
        child = await run_in_threadpool(
            publication_reviews.prepare_recheck, project_id, target_id, registered.endpoint_fingerprint, review_id, fields["app_revision"],
        )
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/publication/{child}", status_code=303)

    @app.get("/projects/{project_id}/connections/{target_id}/observations")
    def observation_profiles(project_id: str, target_id: str, page: int = Query(0, ge=0, le=1000000), user: str = Depends(require_user)):
        workspace.project(user, project_id)
        policies, profiles = observations.list_for_target(project_id, target_id, page)
        return _page("출처 관측 설정", profiles_view(project_id, target_id, page, policies, profiles), user=user)

    @app.post("/projects/{project_id}/connections/{target_id}/observations")
    async def register_observation_profile(project_id: str, target_id: str, request: Request, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project, user, project_id)
        fields = await _form(request, {"policy", "profile"}, limit=PROFILE_LIMIT * 3 + 4096)
        fingerprint = await run_in_threadpool(
            observations.register, project_id, target_id, fields["policy"], fields["profile"],
            forbidden=request.cookies.get(_COOKIE),
        )
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/observations/{fingerprint}", status_code=303)

    @app.get("/projects/{project_id}/connections/{target_id}/observations/{fingerprint}")
    def observation_profile(project_id: str, target_id: str, fingerprint: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        saved = observations.get(project_id, target_id, fingerprint)
        return _page("등록된 출처 프로필", profile_detail(project_id, target_id, saved), user=user)

    @app.get("/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews")
    def observation_reviews(project_id: str, target_id: str, fingerprint: str, page: int = Query(0, ge=0, le=1000000), user: str = Depends(require_user)):
        workspace.project(user, project_id)
        saved = observations.get(project_id, target_id, fingerprint)
        accounts, reviews, key_ready = source_reviews.choices(project_id, target_id, fingerprint, page)
        base = f"/projects/{show(project_id)}/connections/{show(target_id)}/observations/{show(fingerprint)}/reviews"
        return _page("정상 요청 출처 검증", source_reviews_view(base, saved["profile"], accounts, reviews, key_ready, page), user=user)

    @app.post("/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews")
    async def prepare_observation_review(project_id: str, target_id: str, fingerprint: str, request: Request, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project, user, project_id)
        fields = await _form(request, {"account", "resource", "app", "dataset", "observer", "question", "conditions"})
        review_id = await run_in_threadpool(source_reviews.prepare, project_id, target_id, fingerprint, fields)
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/{review_id}", status_code=303)

    @app.post("/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/access-pair")
    async def prepare_access_pair(project_id: str, target_id: str, fingerprint: str, request: Request, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project, user, project_id)
        fields = await _form(request, {"account", "restricted_account", "resource", "app", "dataset", "observer", "question", "conditions"})
        review_id = await run_in_threadpool(
            source_reviews.prepare, project_id, target_id, fingerprint, fields, restricted_account=fields["restricted_account"],
        )
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/{review_id}", status_code=303)

    @app.post("/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/document-use")
    async def prepare_document_use(project_id: str, target_id: str, fingerprint: str, request: Request, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project, user, project_id)
        fields = await _form(request, {"account", "resource", "restricted_resource", "additional_restricted_resource",
                                       "app", "dataset", "observer", "question", "conditions"})
        review_id = await run_in_threadpool(source_reviews.prepare_document_use, project_id, target_id, fingerprint, fields)
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/{review_id}", status_code=303)

    @app.get("/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/{review_id}")
    def observation_review(project_id: str, target_id: str, fingerprint: str, review_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        saved = source_reviews.get(project_id, target_id, fingerprint, review_id)
        base = f"/projects/{show(project_id)}/connections/{show(target_id)}/observations/{show(fingerprint)}/reviews"
        available = (saved["access_pair_id"] is None and saved["plan"]["case_id"] == NORMAL_CASE_ID and identity is not None
                     and identity.normal_available(saved["settings"], saved["control_fingerprint"]))
        link=f'<p><a href="/projects/{show(project_id)}/reports/source/{show(review_id)}">사례·수정 안내·JSON/JUnit 보고서</a></p>'
        return _page("요청 검증 기록", link+source_review_view(base, saved, normal_available=available), user=user)

    @app.post("/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/{review_id}/recheck")
    async def prepare_source_recheck(project_id: str, target_id: str, fingerprint: str, review_id: str, request: Request,
                                    user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project, user, project_id)
        fields = await _form(request, {"app"})
        new_id = await run_in_threadpool(source_reviews.prepare_recheck, project_id, target_id, fingerprint, review_id, fields["app"])
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/{new_id}", status_code=303)

    @app.post("/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/{review_id}/start-normal")
    async def start_normal_observation(project_id: str, target_id: str, fingerprint: str, review_id: str, request: Request,
                                       registered: WebIdentity = Depends(identity_workspace)):
        try:
            await run_in_threadpool(
                source_reviews.start_normal, registered, project_id, target_id, fingerprint, review_id,
                forbidden=request.cookies.get(_COOKIE),
            )
        except StoreError as error:
            if error.code not in {"normal_observation_unconfirmed", "invalid_source_review"}:
                raise
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/{review_id}", status_code=303)

    @app.post("/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/{review_id}")
    async def submit_observation_review(project_id: str, target_id: str, fingerprint: str, review_id: str, request: Request, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project, user, project_id)
        fields = await _form(request, {"evidence"}, limit=FILE_LIMIT * 3 + 64)
        await run_in_threadpool(
            source_reviews.submit, project_id, target_id, fingerprint, review_id, fields["evidence"],
            forbidden=request.cookies.get(_COOKIE),
        )
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/{review_id}", status_code=303)

    @app.get("/projects/{project_id}/history")
    def history(project_id: str, page: int = Query(0, ge=0, le=1000000), user: str = Depends(require_user)):
        workspace.project(user, project_id)
        return _page("과거 기록", history_page(project_id, archives.archives(project_id, page), page), user=user)

    @app.post("/projects/{project_id}/history")
    async def import_history(project_id: str, request: Request, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project, user, project_id)
        fields = await _form(request, {"record"}, limit=FILE_LIMIT * 3 + 64)
        archive_id = await run_in_threadpool(archives.import_evidence, project_id, fields["record"], forbidden=request.cookies.get(_COOKIE))
        return RedirectResponse(f"/projects/{project_id}/history/{archive_id}", status_code=303)

    @app.get("/projects/{project_id}/history/{archive_id}")
    def historic_record(project_id: str, archive_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        return _page("가져온 기록", archive_detail(project_id, archives.archive(project_id, archive_id)), user=user)

    @app.get("/projects/{project_id}/review-policies")
    def review_policies(project_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        return _page("독립 정책", policy_page(project_id, archives.policies(project_id)), user=user)

    @app.post("/projects/{project_id}/review-policies")
    async def import_review_policy(project_id: str, request: Request, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project, user, project_id)
        fields = await _form(request, {"record"}, limit=FILE_LIMIT * 3 + 64)
        await run_in_threadpool(archives.import_policy, project_id, fields["record"], forbidden=request.cookies.get(_COOKIE))
        return RedirectResponse(f"/projects/{project_id}/review-policies", status_code=303)

    @app.get("/projects/{project_id}/runs/compare")
    def compare(project_id: str, before: str, after: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        previous = store.get_run(project_id, before, include_manifest=True)
        current = store.get_run(project_id, after, include_manifest=True)
        return _page("저장 조건 비교", f'<p><a href="/projects/{show(project_id)}">프로젝트</a></p>' + comparison(previous, current), user=user)

    @app.get("/projects/{project_id}/runs/{run_id}")
    def run(project_id: str, run_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        result = store.get_run(project_id, run_id)
        link=f'<p><a href="/projects/{show(project_id)}/reports/run/{show(run_id)}">사례·수정 안내·JSON/JUnit 보고서</a></p>'
        return _page("저장된 실행 결과", link+run_detail(result), user=user)

    @app.get("/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}")
    def evidence(project_id: str, run_id: str, attempt_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        data = store.get_attempt_evidence(project_id, run_id, attempt_id)
        link = f'<p><a href="/projects/{show(project_id)}/runs/{show(run_id)}">실행 결과</a></p>'
        return _page("저장 증거", link + evidence_detail(data), user=user)

    @app.get("/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}/state-readbacks")
    def attempt_state_readbacks(project_id: str, run_id: str, attempt_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        saved = attempt_recovery_history(store, project_id, run_id, attempt_id)
        return _page("서명 상태 조회 이력", recovery_history(project_id, run_id, attempt_id, saved), user=user)

    @app.post("/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}/preference-retry")
    def request_attempt_preference_retry(project_id: str, run_id: str, attempt_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        request_preference_retry(store, project_id, run_id, attempt_id)
        return RedirectResponse(f"/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}/state-readbacks", status_code=303)

    return app


def _load_key_file(path: str) -> bytes:
    with open(path, "rb") as stream:
        key = read_vault_key(stream)
        if stream.read(1):
            raise StoreError("invalid_configuration")
    return key


def _local_vault(store: Store) -> SecretVault:
    path = os.environ.get("REDRAG_WEB_VAULT_KEY_FILE")
    if not path:
        raise StoreError("key_unavailable")
    return SecretVault(store, {"local-1": _load_key_file(path)}, current_revision="local-1")


def _local_identity(store: Store) -> WebIdentity | None:
    identity_url = os.environ.get("REDRAG_WEB_APP_IDENTITY_URL")
    normal_url = os.environ.get("REDRAG_WEB_APP_NORMAL_URL")
    cert_path = os.environ.get("REDRAG_WEB_APP_CERT_FILE")
    key_path = os.environ.get("REDRAG_WEB_VAULT_KEY_FILE")
    if all(value is None for value in (identity_url, cert_path, key_path, normal_url)):
        return None
    if not all((identity_url, cert_path, key_path)):
        raise StoreError("invalid_configuration")
    with open(cert_path, "rb") as stream:
        certificate = stream.read(16385)
    if len(certificate) > 16384:
        raise StoreError("invalid_configuration")
    return WebIdentity(store, _local_vault(store), LocalIdentityEndpoint(identity_url, certificate, normal_url=normal_url))


def _local_state_worker(store: Store, identity: WebIdentity | None) -> StateWorker | None:
    url = os.environ.get("REDRAG_WEB_APP_STATE_URL")
    if url is None:
        return None
    if identity is None:
        raise StoreError("invalid_configuration")
    return StateWorker(StateControl(store),identity.vault,LocalStateEndpoint(identity._endpoint,url))


def main():
    parser = argparse.ArgumentParser(description="RedRAG local web workspace")
    subcommands = parser.add_subparsers(dest="command", required=True)
    user_parser = subcommands.add_parser("add-user")
    user_parser.add_argument("username")
    server_parser = subcommands.add_parser("serve")
    server_parser.add_argument("--port", type=int, default=8787)
    key_parser = subcommands.add_parser("register-observation-key")
    for name in ("project", "target", "fingerprint", "key_file"):
        key_parser.add_argument(name)
    answer_parser = subcommands.add_parser("register-answer-check")
    for name in ("project", "target", "fingerprint", "doc_id", "version", "check_id", "public_key_file"):
        answer_parser.add_argument(name)
    publication_key_parser = subcommands.add_parser("register-publication-key")
    for name in ("project", "target", "key_file"):
        publication_key_parser.add_argument(name)
    review_parser = subcommands.add_parser("review-worker")
    review_parser.add_argument("--once", action="store_true")
    state_parser = subcommands.add_parser("register-state-space")
    for name in ("project","target","space","actions","credential_file","verifier_file"):
        state_parser.add_argument(name)
    state_parser.add_argument("--effect-readback",action="store_true")
    recovery_parser = subcommands.add_parser("state-recovery-worker")
    recovery_parser.add_argument("--once",action="store_true")
    sequence_parser = subcommands.add_parser("state-sequence-worker")
    sequence_parser.add_argument("--once",action="store_true")
    args = parser.parse_args()
    try:
        conninfo = os.environ.get("REDRAG_WEB_DATABASE_URL", "")
        db = conninfo_to_dict(conninfo)
        if db.get("host") != "127.0.0.1" or db.get("hostaddr", "127.0.0.1") != "127.0.0.1" or "service" in db:
            raise StoreError("local_database_required")
        store = Store(conninfo)
        store.migrate()
        if args.command == "add-user":
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                password = getpass.getpass("Password: ")
                confirm = getpass.getpass("Confirm password: ")
            if password != confirm:
                raise StoreError("password_confirmation_mismatch")
            WebStore(store).provision_user(args.username, password)
            print("Local user created")
        elif args.command == "register-observation-key":
            WebSourceReviews(store).register_key(_local_vault(store), args.project, args.target, args.fingerprint, _load_key_file(args.key_file))
            print("Observation key registered")
        elif args.command == "register-answer-check":
            with open(args.public_key_file, "rb") as stream:
                public_key = stream.read(34)
            WebSourceReviews(store).register_answer_check(
                _local_vault(store), args.project, args.target, args.fingerprint, args.doc_id, args.version, args.check_id,
                public_key,
            )
            print("Answer check registered")
        elif args.command == "register-publication-key":
            WebPublicationReviews(store).register_key(_local_vault(store), args.project, args.target, _load_key_file(args.key_file))
            print("Publication observation key registered")
        elif args.command == "register-state-space":
            worker = _local_state_worker(store,_local_identity(store))
            if worker is None:
                raise StoreError("state_contract_unavailable")
            suffix = hashlib.sha256(args.space.encode("utf-8")).hexdigest()[:32]
            credential_ref,verifier_ref = "state-credential-"+suffix,"state-verifier-"+suffix
            worker.vault.put(args.project,args.target,credential_ref,"1",_load_key_file(args.credential_file))
            worker.vault.put(args.project,args.target,verifier_ref,"1",_load_key_file(args.verifier_file))
            worker.control.register(args.project,args.target,args.space,worker.endpoint.fingerprint,
                                    actions=args.actions.split(","),credential_ref=credential_ref,verifier_ref=verifier_ref,
                                    effect_readback=args.effect_readback)
            print("State space registered")
        elif args.command == "state-recovery-worker":
            worker = _local_state_worker(store,_local_identity(store))
            if worker is None:
                raise StoreError("state_contract_unavailable")
            while True:
                for _,_,outcome in worker.recover_expired():
                    print(outcome)
                if args.once:
                    break
                time.sleep(1)
        elif args.command == "state-sequence-worker":
            identity = _local_identity(store)
            state = _local_state_worker(store,identity)
            if identity is None or state is None:
                raise StoreError("state_contract_unavailable")
            worker = StateSequenceWorker(StateSequences(store),identity,state)
            if args.once:
                print("Sequence recorded" if worker.run_one() else "No sequence queued")
            else:
                import threading
                worker.serve(threading.Event())
        elif args.command == "review-worker":
            reviews, vault = WebSourceReviews(store), _local_vault(store)
            if args.once:
                print("Review recorded" if reviews.verify_next(vault) else "No review queued")
            else:
                while True:
                    if not reviews.verify_next(vault):
                        time.sleep(0.25)
        else:
            identity = _local_identity(store)
            app = create_web(store, port=args.port, identity=identity,state_worker=_local_state_worker(store,identity))
            uvicorn.run(app, host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False)
    except StoreError as error:
        raise SystemExit(error.code) from None
    except (psycopg.Error, OSError, ValueError, getpass.GetPassWarning, EOFError):
        raise SystemExit("Local workspace could not start") from None
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
