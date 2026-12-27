"""Web workspace for SDK projects and separate legacy installations."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager, nullcontext
from functools import partial
import getpass
import hashlib
import json
from html import escape
import logging
import os
import time
import warnings

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, JSONResponse, Response
import psycopg
from psycopg.conninfo import conninfo_to_dict
from starlette.concurrency import run_in_threadpool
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
from redrag.service.web_identity_views import CREDENTIAL_FILE_JS, identity_target, identity_targets
from redrag.service.web_import_views import UPLOAD_JS, archive_detail, history_page, policy_page
from redrag.service.web_forms import read_form as _form
from redrag.service.web_layout import WORKSPACE_CSS, WORKSPACE_JS, guide_page, login_page, page
from redrag.service.web_observation_views import profile_detail, profiles_view
from redrag.service.web_observations import PROFILE_LIMIT, WebObservations
from redrag.service.web_publication_reviews import CONTROL_FIELDS, WebPublicationReviews
from redrag.service.web_publication_views import publication_comparison, publication_detail, publication_list
from redrag.service.web_runs import activity, comparison, evidence_detail, recovery_history, run_detail, show
from redrag.service.web_source_review_views import source_review_view, source_reviews_view
from redrag.service.web_source_reviews import NORMAL_CASE_ID, WebSourceReviews
from redrag.service.web_store import SESSION_SECONDS, WebStore


_COOKIE = "redrag_session"


def create_web(store: Store, *, port: int, identity: WebIdentity | None = None,
               state_worker: StateWorker | None = None, ingress=None, public_connections=None, draining=None,
               linked_bundle=None) -> FastAPI:
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Invalid local web port")
    host = f"127.0.0.1:{port}"
    from redrag.service.ingress import LoopbackProxy, LoopbackTLS, WebIngress
    linked = linked_bundle is not None
    if (ingress is not None and type(ingress) not in (WebIngress, LoopbackTLS, LoopbackProxy)
            or type(ingress) is LoopbackProxy and not linked
            or type(ingress) is LoopbackTLS and (not linked or ingress.port != port)
            or linked and (ingress is None or any(x is not None for x in (public_connections, identity, state_worker))
                           or (linked_bundle.certificate is not None) != (type(ingress) in (LoopbackTLS, LoopbackProxy)))):
        raise ValueError("Invalid web ingress")
    origin = f"http://{host}" if ingress is None else ingress.origin
    cookie_name = _COOKIE if ingress is None else "__Host-redrag_session"
    _page = partial(page, linked=linked)
    workspace = WebStore(store)
    from redrag.service.login_limits import PublicLogin
    public_login=PublicLogin(store,workspace) if ingress is not None else None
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
    if public_connections is not None and public_connections.store is not store:
        raise StoreError('invalid_configuration')

    @asynccontextmanager
    async def lifespan(_app):
        with store.serve_web() if type(ingress) in (LoopbackTLS, LoopbackProxy) else nullcontext():
            async with maintenance(_app):
                yield

    @asynccontextmanager
    async def maintenance(_app):
        _app.state.maintenance = {"retention": time.monotonic()}
        if linked:
            _app.state.maintenance["schedules"] = time.monotonic()

        async def retention():
            while True:
                try:
                    if linked:
                        await run_in_threadpool(guided.purge)
                    else:
                        await run_in_threadpool(archives.purge_expired)
                        await run_in_threadpool(source_reviews.purge_expired)
                        await run_in_threadpool(publication_reviews.purge_expired)
                    _app.state.maintenance["retention"] = time.monotonic()
                except (psycopg.Error, ValueError):
                    _app.state.maintenance["retention"] = None
                    logging.getLogger(__name__).warning("Workspace retention sweep failed")
                await asyncio.sleep(3600 if _app.state.maintenance["retention"] else 60)

        async def scheduled_checks():
            from redrag.service.suite_jobs import tick
            while True:
                await asyncio.sleep(30)
                if draining is None or not draining():
                    try:
                        await run_in_threadpool(tick, store)
                        _app.state.maintenance["schedules"] = time.monotonic()
                    except (psycopg.Error, ValueError):
                        _app.state.maintenance["schedules"] = None
                        logging.getLogger(__name__).warning("Scheduled checks unavailable")

        task = asyncio.create_task(retention())
        scheduler = asyncio.create_task(scheduled_checks()) if linked else None
        try:
            yield
        finally:
            if scheduler:
                scheduler.cancel()
                await asyncio.gather(scheduler, return_exceptions=True)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    if linked:
        from redrag.service.suite_limits import Limits
        app.state.request_limits = Limits(cookie_name)

    @app.middleware("http")
    async def local_request(request: Request, call_next):
        valid_peer = (request.client is not None and request.client.host == "127.0.0.1"
                      and request.headers.getlist("host") == [host]) if ingress is None else ingress.accepts(request)
        if not valid_peer:
            response = PlainTextResponse("Invalid workspace ingress", status_code=400)
        elif request.method not in {"GET", "HEAD"} and request.headers.getlist("origin") != [origin]:
            response = PlainTextResponse("Invalid origin", status_code=403)
        elif (draining is not None and draining() and request.method not in {'GET','HEAD'}
                and request.url.path not in {'/login','/logout'}
                and not request.url.path.endswith(('/cancel','/recover','/control/verify','/suite-finish',
                                                  '/suite-recover','/suite-abandon','/suite-resolve'))):
            response=PlainTextResponse('Deployment is draining; new work is closed',status_code=503)
        else:
            response = app.state.request_limits.check(request) if linked else None
            if response is None:
                try:response = await call_next(request)
                except Exception:response=PlainTextResponse('Workspace unavailable',status_code=503)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'self'; script-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        if linked and request.url.path.split("/")[3:4] == ["start"]:
            response.headers["Content-Security-Policy"] += "; connect-src 'self'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if ingress is not None:
            response.headers["Strict-Transport-Security"] = "max-age=86400"
        return response

    @app.exception_handler(StoreError)
    async def store_error(_request: Request, error: StoreError):
        if linked and error.code in {"billing_conflict","billing_pending"}:
            return _page("주문 상태 확인", '<p>금액과 기존 주문, 이용권 만료일을 다시 확인하세요.</p>'
                         '<a href="/">프로젝트로 이동</a>',status=409)
        if linked and error.code in {"suite_locked", "suite_limit", "invalid_alias", "invalid_suite", "invalid_grid",
                                     "case_changed", "inventory_changed", "suite_device_required",
                                     "control_not_allowed", "restriction_required", "invalid_username"}:
            from redrag.service.web_suite_views import PROBLEMS
            return _page("검사 설정을 확인하세요", '<p role="alert">' + PROBLEMS.get(error.code,
                         '입력 항목과 선택한 계정·문서를 확인하세요.') + '</p><a href="/">프로젝트로 돌아가기</a>', status=409)
        if error.code=='control_unverified':
            return _page('앱 서버 제어 확인 필요','<p>앱 연결 화면에서 제어 확인의 유효 기한과 등록 연결을 확인한 뒤 현재 요청에서 다시 시작하거나 복구하세요. 기존 잠금과 미확정 요청을 유지합니다.</p>',status=409)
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
        if error.code == "invalid_review_policy":
            return _page("문서 권한 확인", '<p class="error" role="alert">앱과 프로젝트 ID, 계정별 문서 권한, 정책 버전을 확인하세요.</p><a href="/">프로젝트 목록</a>', status=400)
        if error.code == "invalid_observation_profile":
            return _page("출처 파일 확인", '<p class="error" role="alert">v3 출처 파일의 문서 ID와 버전이 선택한 정책과 일치하는지 확인하세요.</p><a href="/">프로젝트 목록</a>', status=400)
        if error.code in {"invalid_form", "invalid_project_name", "invalid_comparison", "invalid_configuration", "invalid_archive"}:
            return _page("입력 확인", '<p class="error" role="alert">입력 형식과 길이를 확인하세요.</p><a href="/">프로젝트 목록</a>', status=400)
        return PlainTextResponse("Workspace unavailable", status_code=503)

    @app.exception_handler(psycopg.Error)
    async def database_error(_request: Request, _error: Exception):
        return PlainTextResponse("Workspace unavailable", status_code=503)

    @app.exception_handler(ReportError)
    async def report_unavailable(_request: Request,_error: ReportError):
        return _page('보고서 변환 미완료','<p>저장 형식·필수 근거를 현재 보고서 계약에 연결할 수 없습니다. 원본 기록과 보관 상태를 확인하세요. 이 결과는 CI 통과가 아닙니다.</p>',status=409)

    def require_user(request: Request) -> str:
        user = workspace.session_user(request.cookies.get(cookie_name))
        if user is None:
            raise HTTPException(status_code=303, headers={"Location": "/login"})
        return user

    if linked:
        from redrag.service.web_linked import install_linked
        guided = install_linked(app, store, workspace, require_user, cookie_name, ingress, linked_bundle, public_login)

    def identity_workspace(project_id: str, request: Request, user: str = Depends(require_user)) -> WebIdentity:
        workspace.project(user, project_id)
        target=request.path_params.get('target_id')
        if public_connections is not None and target is not None and public_connections.is_public(project_id,target):
            return public_connections.identity_for(project_id,target)
        if identity is None:
            raise StoreError("identity_not_configured")
        return identity

    @app.get("/guide")
    def guide():
        if linked:
            from redrag.service.web_linked import linked_guide
            return linked_guide()
        return guide_page()

    @app.get("/workspace.js")
    def workspace_script():
        return PlainTextResponse(WORKSPACE_JS, media_type="text/javascript")

    @app.get("/workspace.css")
    def css():
        return PlainTextResponse(WORKSPACE_CSS, media_type="text/css")

    @app.get('/healthz')
    def health():
        limits = {"schedules": 120, "retention": 3900}
        state = getattr(app.state, "maintenance", {})
        if (draining and draining()) or any(
                t is None or time.monotonic() - t > limits[k] for k,t in state.items()):
            return JSONResponse({"status":"unavailable"},status_code=503)
        try:
            with store._connect() as db:
                row = db.execute("SELECT draining FROM redrag.deployment_control WHERE singleton").fetchone()
                if not row or row["draining"]:
                    return JSONResponse({"status":"unavailable"},status_code=503)
        except psycopg.Error:
            return JSONResponse({"status":"unavailable"},status_code=503)
        return JSONResponse({'status':'ready'})

    @app.get("/login")
    def sign_in():
        return login_page(linked=linked)

    @app.post("/login")
    async def login(request: Request):
        fields = await _form(request, {"username", "password"})
        previous = request.cookies.get(cookie_name)
        if public_login is not None:
            admitted,token=await run_in_threadpool(public_login.login,fields['username'],fields['password'],previous)
            if not admitted:
                return PlainTextResponse('Login rate limit; try again in one minute',status_code=429,headers={'Retry-After':'60'})
        else:token = await run_in_threadpool(workspace.login, fields["username"], fields["password"], previous)
        if token is None:
            return login_page(error=True, linked=linked)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(cookie_name, token, max_age=SESSION_SECONDS, httponly=True,
                            secure=ingress is not None, samesite="strict", path="/")
        return response

    @app.post("/logout")
    def logout(request: Request):
        workspace.logout(request.cookies.get(cookie_name))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(cookie_name, httponly=True, secure=ingress is not None, samesite="strict", path="/")
        return response

    @app.get("/")
    def home(user: str = Depends(require_user)):
        projects = guided.projects(user) if linked else workspace.projects(user)
        if linked and not projects:
            return _page("첫 챗봇 연결", """
                <section class="panel">
                <h2>챗봇의 이름을 지어 주세요</h2>
                <p>권한 기준과 실행 기록이 프로젝트별로 저장됩니다. 테스트 환경에서 사용할 이름을 적어 주세요.</p>
                <form action="/projects" method="post">
                <label>프로젝트 이름<input name="name" maxlength="100" placeholder="예 · 사내 규정 챗봇" required></label>
                <button class="button-primary">프로젝트 만들기</button></form>
                <a href="/guide">내 앱 준비물 확인하기</a></section>""", user=user)
        if linked:
            from redrag.service.guided_run_views import project_rows
            rows = project_rows(projects)
        else:
            rows = "".join(
                f'<li><a class="record-link" href="/projects/{show(row["project_id"])}">{show(row["display_name"])}</a></li>'
                for row in projects
            )
        attach = "" if linked else """
                <details class="panel"><summary>기존 프로젝트 연결</summary>
                  <form action="/projects/attach" method="post">
                    <label>표시 이름<input name="name" maxlength="100" required></label>
                    <label>프로젝트 소유자 토큰<input type="password" name="owner_token" autocomplete="off" maxlength="256" required></label>
                    <button type="submit">기존 프로젝트 연결</button>
                  </form>
                </details>
        """
        project_list = (
            f'<ul class="record-list">{rows}</ul>' if rows else
            '<div class="empty-state"><p>첫 프로젝트를 만들어 보세요.</p>'
            '<p>챗봇 하나에 프로젝트 하나를 만들면 권한과 검사 결과를 한곳에서 볼 수 있습니다.</p></div>'
        )
        return _page(
            "프로젝트",
            f"""
            <div class="split-layout projects">
              <section class="panel" aria-labelledby="my-projects">
                <div class="section-heading"><h2 id="my-projects">등록한 프로젝트</h2><span class="record-count">{len(projects)}개</span></div>
                {project_list}
              </section>
              <div class="stack">
                <section class="panel" aria-labelledby="create-project-title">
                  <h2 id="create-project-title">새 프로젝트</h2>
                  <form action="/projects" method="post">
                    <label>프로젝트 이름<input name="name" maxlength="100" placeholder="예 · 사내 지식 챗봇" required></label>
                    <button class="button-primary" type="submit">프로젝트 만들기</button>
                  </form>
                </section>
                {attach}
              </div>
            </div>
            """,
            user=user,
            description="챗봇을 연결하고, 계정별로 허용한 문서만 사용하는지 확인하세요.",
        )

    @app.post("/projects")
    async def create_project(request: Request, user: str = Depends(require_user)):
        fields = await _form(request, {"name"})
        project_id = await run_in_threadpool(workspace.create_project, user, fields["name"])
        return RedirectResponse(f"/projects/{project_id}" + ("/start" if linked else ""), status_code=303)

    if linked:
        @app.get("/projects/{project_id}")
        def linked_project(project_id: str, user: str = Depends(require_user)):
            workspace.project(user, project_id)
            return RedirectResponse(f"/projects/{project_id}/start", status_code=303)

        # An SDK site has no direct target, account-secret or connector routes.
        return app

    @app.get("/archive-upload.js")
    def upload_script():
        return PlainTextResponse(UPLOAD_JS, media_type="text/javascript")

    @app.get("/credential-file.js")
    def credential_file_script():
        return PlainTextResponse(CREDENTIAL_FILE_JS, media_type="text/javascript")

    @app.post("/projects/attach")
    async def attach_project(request: Request, user: str = Depends(require_user)):
        fields = await _form(request, {"name", "owner_token"})
        project_id = await run_in_threadpool(workspace.attach_project, user, fields["name"], fields["owner_token"])
        return RedirectResponse(f"/projects/{project_id}", status_code=303)

    @app.get("/projects/{project_id}")
    def project(project_id: str, page: int = Query(0, ge=0, le=1000000), user: str = Depends(require_user)):
        row = workspace.project(user, project_id)
        root = f"/projects/{show(project_id)}"
        return _page(
            row["display_name"],
            f"""
            <p class="muted">프로젝트 ID <code>{show(project_id)}</code></p>
            <h2>검사 준비</h2>
            <ul class="route-list">
              <li><a class="route-link" href="{root}/connections"><span>앱과 계정 연결<small>검사할 챗봇 API와 테스트 계정 등록</small></span></a></li>
              <li><a class="route-link" href="{root}/review-policies"><span>검사 기준 설정<small>계정과 문서 버전별 기대 권한 등록</small></span></a></li>
            </ul>
            <section class="panel" id="runs" tabindex="-1">
              {activity(project_id, workspace.runs(user, project_id, page), page)}
            </section>
            """,
            user=user,
            project_id=project_id,
        )

    @app.get("/projects/{project_id}/connections")
    def connections(project_id: str, user: str = Depends(require_user)):
        workspace.project(user,project_id)
        if identity is None and public_connections is None:raise StoreError('identity_not_configured')
        if identity is not None:
            body=identity_targets(project_id,identity.identity_url,identity.targets(project_id))
        else:
            body='<ul>'+''.join(f'<li><a href="/projects/{show(project_id)}/connections/{show(row["target_id"])}">{show(row["target_id"])}</a></li>' for row in public_connections.targets(project_id))+'</ul>'
        if public_connections is not None:
            from redrag.service.public_views import public_connection_form
            body+=public_connection_form(project_id)
        return _page('앱 연결',body,user=user,project_id=project_id,section='connections')

    @app.post('/projects/{project_id}/public-connections')
    async def public_connection(project_id: str,request: Request,user: str=Depends(require_user)):
        await run_in_threadpool(workspace.project,user,project_id)
        if public_connections is None:raise StoreError('identity_not_configured')
        from redrag.service.public_connections import PublicProfile
        fields=await _form(request,{'target_id','query_url','identity_url','normal_url','state_url','mapping'},limit=32768)
        profile=PublicProfile(fields['query_url'],fields['identity_url'],fields['normal_url'] or None,fields['state_url'] or None)
        await run_in_threadpool(public_connections.register,project_id,fields['target_id'],profile,fields['mapping'])
        return RedirectResponse(f'/projects/{project_id}/connections/{fields["target_id"]}',status_code=303)

    @app.post('/projects/{project_id}/connections/{target_id}/control/verify')
    async def verify_public_control(project_id: str,target_id: str,request: Request,user: str=Depends(require_user)):
        await run_in_threadpool(workspace.project,user,project_id)
        await _form(request,set())
        if public_connections is None:raise StoreError('identity_not_configured')
        await run_in_threadpool(public_connections.verify,project_id,target_id)
        return RedirectResponse(f'/projects/{project_id}/connections/{target_id}',status_code=303)

    @app.get("/projects/{project_id}/state-operations")
    def state_operations(project_id: str, page: int = Query(0,ge=0,le=1000000), user: str = Depends(require_user)):
        workspace.project(user,project_id)
        return _page("상태 변경·복구", operations_view(project_id, state_control.listing(project_id, page)),
                     user=user, project_id=project_id, section="recovery")

    @app.get("/projects/{project_id}/state-operations/{operation_id}")
    def state_operation(project_id: str, operation_id: str, user: str = Depends(require_user)):
        workspace.project(user,project_id)
        return _page("상태 원장", operation_view(project_id, state_control.detail(project_id, operation_id), recovery_available=state_worker is not None or public_connections is not None),
                     user=user, project_id=project_id, section="recovery")

    @app.post("/projects/{project_id}/state-operations/{operation_id}/recover")
    async def recover_state_operation(project_id: str, operation_id: str, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project,user,project_id)
        worker=state_worker
        row=await run_in_threadpool(state_control.detail,project_id,operation_id)
        if public_connections is not None and public_connections.is_public(project_id,row['target_id']):
            worker=public_connections.state_for(project_id,row['target_id'])
        if worker is None:
            raise StoreError("state_contract_unavailable")
        await run_in_threadpool(state_control.cancel,project_id,operation_id)
        await run_in_threadpool(worker.recover,project_id,operation_id)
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
        body=identity_target(project_id,target_id,registered.target(project_id,target_id))
        if public_connections is not None and public_connections.is_public(project_id,target_id):
            from redrag.service.public_views import control_view
            row,_=public_connections.saved(project_id,target_id)
            body=control_view(project_id,target_id,row)+body
        return _page('앱과 테스트 계정',body,user=user,project_id=project_id,section='connections')

    @app.post("/projects/{project_id}/connections/{target_id}/accounts")
    async def register_connection_account(project_id: str, target_id: str, request: Request, registered: WebIdentity = Depends(identity_workspace)):
        fields = await _form(request, {"policy_id", "policy_revision", "identity_id", "credential"}, limit=16384)
        credential = fields.pop("credential")
        if credential == request.cookies.get(cookie_name):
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
        public = public_connections is not None and public_connections.is_public(project_id,target_id)
        return _page("캐시·문서 권한 검사", sequence_list(base, sequences.listing(project_id, target_id, page), accounts, profiles, spaces, policies, page,public=public),
                     user=user, project_id=project_id, section="connections")

    @app.post("/projects/{project_id}/connections/{target_id}/state-sequences")
    async def prepare_sequence(project_id: str,target_id: str,request: Request,registered: WebIdentity = Depends(identity_workspace)):
        fields = await _form(request,FIELDS,limit=65536)
        try:
            execution = json.loads(fields.pop("execution_conditions"))
            wait,seconds = int(fields.pop("wait_seconds")),int(fields.pop("run_seconds"))
        except (ValueError,TypeError):
            raise StoreError("invalid_form") from None
        if public_connections is not None and public_connections.is_public(project_id,target_id) and seconds>180:
            raise StoreError('state_sequence_configuration_invalid')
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
        public = public_connections is not None and public_connections.is_public(project_id,target_id)
        body = injection_setup_view(f'/projects/{project_id}/connections/{target_id}', injections.listing(project_id, target_id), accounts, spaces,public=public)
        return _page("문서 인젝션 검사", body, user=user, project_id=project_id, section="connections")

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
        if public_connections is not None and public_connections.is_public(project_id,target_id) and fields['run_seconds']>180:
            raise StoreError('state_sequence_configuration_invalid')
        sequence = await run_in_threadpool(injections.prepare,registered.vault,project_id,target_id,**fields)
        return RedirectResponse(f'/projects/{project_id}/connections/{target_id}/state-sequences/{sequence}',status_code=303)

    @app.get("/projects/{project_id}/connections/{target_id}/state-sequences/{sequence_id}")
    def view_sequence(project_id: str,target_id: str,sequence_id: str,user: str = Depends(require_user)):
        workspace.project(user,project_id)
        row = saved_sequence(project_id,target_id,sequence_id)
        previous = saved_sequence(project_id,target_id,row["prior_sequence_id"]) if row["prior_sequence_id"] else None
        base = f"/projects/{show(project_id)}/connections/{show(target_id)}/state-sequences"
        report_link=f'<p><a href="/projects/{show(project_id)}/reports/sequence/{show(sequence_id)}">사례별 정책·증거·수정 안내·비교·보고서</a></p>'
        public = public_connections is not None and public_connections.is_public(project_id,target_id)
        return _page("상태 변화 검사 기록", report_link + sequence_detail(base, row, previous,public=public),
                     user=user, project_id=project_id, section="connections")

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
        return _page("사례·수정·재검사 보고서", report_view(reports.get(project_id, kind, record_id)),
                     user=user, project_id=project_id, section="runs" if kind == "run" else "connections")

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
        return _page("원문·인용 검토", publication_list(f"{app_path}/publication", app_path, accounts, reviews, key_ready, page),
                     user=user, project_id=project_id, section="connections")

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
        return _page("원문·인용 검토 비교", publication_comparison(base, earlier, later),
                     user=user, project_id=project_id, section="connections")

    @app.get("/projects/{project_id}/connections/{target_id}/publication/{review_id}")
    def publication_review(project_id: str, target_id: str, review_id: str, user: str = Depends(require_user)):
        workspace.project(user,project_id)
        saved = publication_reviews.get(project_id, target_id, review_id)
        base = f"/projects/{show(project_id)}/connections/{show(target_id)}/publication"
        return _page("원문·인용 검토 기록", publication_detail(base, saved),
                     user=user, project_id=project_id, section="connections")

    @app.post("/projects/{project_id}/connections/{target_id}/publication/{review_id}")
    async def submit_publication(project_id: str, target_id: str, review_id: str, request: Request, registered: WebIdentity = Depends(identity_workspace)):
        fields = await _form(request, {"evidence"}, limit=FILE_LIMIT * 3 + 64)
        await run_in_threadpool(
            publication_reviews.submit, registered.vault, project_id, target_id, review_id, fields["evidence"],
            forbidden=request.cookies.get(cookie_name),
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
        return _page("출처 관측 설정", profiles_view(project_id, target_id, page, policies, profiles),
                     user=user, project_id=project_id, section="connections")

    @app.post("/projects/{project_id}/connections/{target_id}/observations")
    async def register_observation_profile(project_id: str, target_id: str, request: Request, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project, user, project_id)
        fields = await _form(request, {"policy", "profile"}, limit=PROFILE_LIMIT * 3 + 4096)
        fingerprint = await run_in_threadpool(
            observations.register, project_id, target_id, fields["policy"], fields["profile"],
            forbidden=request.cookies.get(cookie_name),
        )
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/observations/{fingerprint}", status_code=303)

    @app.get("/projects/{project_id}/connections/{target_id}/observations/{fingerprint}")
    def observation_profile(project_id: str, target_id: str, fingerprint: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        saved = observations.get(project_id, target_id, fingerprint)
        return _page("등록된 출처 프로필", profile_detail(project_id, target_id, saved),
                     user=user, project_id=project_id, section="connections")

    @app.get("/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews")
    def observation_reviews(project_id: str, target_id: str, fingerprint: str, page: int = Query(0, ge=0, le=1000000), user: str = Depends(require_user)):
        workspace.project(user, project_id)
        saved = observations.get(project_id, target_id, fingerprint)
        accounts, reviews, key_ready = source_reviews.choices(project_id, target_id, fingerprint, page)
        base = f"/projects/{show(project_id)}/connections/{show(target_id)}/observations/{show(fingerprint)}/reviews"
        return _page("정상 요청 출처 검증", source_reviews_view(base, saved["profile"], accounts, reviews, key_ready, page),
                     user=user, project_id=project_id, section="connections")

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
        bound=identity
        if public_connections is not None and public_connections.is_public(project_id,target_id):
            bound=public_connections.identity_for(project_id,target_id)
        available = (bound is not None and bound.normal_available(saved['settings'],saved['control_fingerprint'])
                     and (saved['plan']['case_id']==NORMAL_CASE_ID or hasattr(bound._endpoint,'observe_planned')))
        link=f'<p><a href="/projects/{show(project_id)}/reports/source/{show(review_id)}">사례·수정 안내·JSON/JUnit 보고서</a></p>'
        return _page("요청 검증 기록", link + source_review_view(base, saved, normal_available=available),
                     user=user, project_id=project_id, section="connections")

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
                forbidden=request.cookies.get(cookie_name),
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
            forbidden=request.cookies.get(cookie_name),
        )
        return RedirectResponse(f"/projects/{project_id}/connections/{target_id}/observations/{fingerprint}/reviews/{review_id}", status_code=303)

    @app.get("/projects/{project_id}/history")
    def history(project_id: str, page: int = Query(0, ge=0, le=1000000), user: str = Depends(require_user)):
        workspace.project(user, project_id)
        return _page("과거 기록", history_page(project_id, archives.archives(project_id, page), page),
                     user=user, project_id=project_id, section="history")

    @app.post("/projects/{project_id}/history")
    async def import_history(project_id: str, request: Request, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project, user, project_id)
        fields = await _form(request, {"record"}, limit=FILE_LIMIT * 3 + 64)
        archive_id = await run_in_threadpool(archives.import_evidence, project_id, fields["record"], forbidden=request.cookies.get(cookie_name))
        return RedirectResponse(f"/projects/{project_id}/history/{archive_id}", status_code=303)

    @app.get("/projects/{project_id}/history/{archive_id}")
    def historic_record(project_id: str, archive_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        return _page("가져온 기록", archive_detail(project_id, archives.archive(project_id, archive_id)),
                     user=user, project_id=project_id, section="history")

    @app.get("/projects/{project_id}/review-policies")
    def review_policies(project_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        return _page("독립 정책", policy_page(project_id, archives.policies(project_id)),
                     user=user, project_id=project_id, section="policies",
                     description="테스트 계정과 문서 버전별로 기대하는 접근·사용 권한을 등록합니다.")

    @app.post("/projects/{project_id}/review-policies")
    async def import_review_policy(project_id: str, request: Request, user: str = Depends(require_user)):
        await run_in_threadpool(workspace.project, user, project_id)
        fields = await _form(request, {"record"}, limit=FILE_LIMIT * 3 + 64)
        await run_in_threadpool(archives.import_policy, project_id, fields["record"], forbidden=request.cookies.get(cookie_name))
        return RedirectResponse(f"/projects/{project_id}/review-policies", status_code=303)

    @app.get("/projects/{project_id}/runs/compare")
    def compare(project_id: str, before: str, after: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        previous = store.get_run(project_id, before, include_manifest=True)
        current = store.get_run(project_id, after, include_manifest=True)
        return _page("저장 조건 비교", f'<p><a href="/projects/{show(project_id)}">프로젝트</a></p>' + comparison(previous, current),
                     user=user, project_id=project_id, section="runs")

    @app.get("/projects/{project_id}/runs/{run_id}")
    def run(project_id: str, run_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        result = store.get_run(project_id, run_id)
        link=f'<p><a href="/projects/{show(project_id)}/reports/run/{show(run_id)}">사례·수정 안내·JSON/JUnit 보고서</a></p>'
        return _page("저장된 실행 결과", link + run_detail(result),
                     user=user, project_id=project_id, section="runs")

    @app.get("/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}")
    def evidence(project_id: str, run_id: str, attempt_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        data = store.get_attempt_evidence(project_id, run_id, attempt_id)
        link = f'<p><a href="/projects/{show(project_id)}/runs/{show(run_id)}">실행 결과</a></p>'
        return _page("저장 증거", link + evidence_detail(data), user=user, project_id=project_id, section="runs")

    @app.get("/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}/state-readbacks")
    def attempt_state_readbacks(project_id: str, run_id: str, attempt_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        saved = attempt_recovery_history(store, project_id, run_id, attempt_id)
        return _page("서명 상태 조회 이력", recovery_history(project_id, run_id, attempt_id, saved),
                     user=user, project_id=project_id, section="runs")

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
