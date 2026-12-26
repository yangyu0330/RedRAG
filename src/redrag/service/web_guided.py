"""Signed-in web actions for the app-initiated connection."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from redrag.core.reporting import junit
from redrag.sdk.questions import drafts
from redrag.service.guided_coverage_views import coverage_panel
from redrag.service.guided_inventory import inputs
from redrag.service.guided_inventory_views import catalog_page, inventory_summary
from redrag.service.guided_ordinary import BUSY
from redrag.service.guided_ordinary_views import can_queue, runner_panel
from redrag.service.guided_plan import decisions
from redrag.service.guided_questions import question_page
from redrag.service.guided_run_views import history, policy_status, policy_summary, run_view, stage_for
from redrag.service.guided_setup_views import ERRORS, preparation, rules
from redrag.service.store import StoreError
from redrag.service.web_forms import read_form
from redrag.service.web_layout import page
from redrag.service.web_runs import show
from redrag.service.web_sdk_views import _snippet, _steps


def _page(user, project, title, body, *, status=200):
    return page(title, body, user=user, project_id=project, section="start", linked=True, status=status)


def _root(project):
    return f"/projects/{project}/start"


def _watch(base, stamp, link=None, *, message="새 기록을 기다리고 있습니다."):
    return f"""<aside class="sdk-watch" data-link-watch="{base}/changes" data-stamp="{stamp}">
         <span class="sdk-dot"></span><span role="status">{message}</span>
         <a href="{link or base}">새로고침</a></aside>"""


def _error(user, project, error, link=None):
    if error.code not in ERRORS:
        raise error
    return _page(user, project, "진행 상태를 확인하세요",
                 f'<p class="notice" role="alert">{ERRORS[error.code]}</p>'
                 f'<a class="button" href="{link or _root(project)}">현재 상태 보기</a>', status=409)


def _privacy():
    return """<details class="panel"><summary>보내는 정보와 보관 기간</summary>
        <p>승인한 HTTPS 프로젝트에 테스트·계정·조직 별칭, 문서 ID와 버전, 조각 ID, 실행 조건 지문,
        단계별 사용 근거와 정상 답변 확인 결과를 보냅니다. 별칭과 식별자에는 개인 정보나 비밀을 넣지 마세요.</p>
        <p>보호 사실 검토를 선택하면 앱에서 최종 답변을 대조하고 문서 별칭, 버전, 설정 지문, 분류와 행 번호를 전송합니다.
        로컬 모델을 켜면 같은 기기의 모델에 질문·보호 문장·답변이 전달됩니다. 웹에서 저장한 검토 이력도 보고서에 포함됩니다.</p>
        <p>자동 답변 검토를 켜면 항목 번호, 대조 결과, 근거 수와 설정 지문을 받습니다.
        앱이 OpenAI 처리를 명시적으로 허용하면 해당 앱에서 질문·답변·선택한 자료 구절을 OpenAI에 전송합니다.
        RedRAG 웹은 검토용 API 키와 이 원문을 받지 않습니다.</p>
        <p>선택한 앱·모델·검색기 정보, 문서 제목·설명·그룹은 공유 전에 확인하세요.
        표시 정보는 마지막 갱신 후 30일간 보관합니다.</p>
        <p>선택한 앱 기능 정보와 기존 F3~F6 보고서의 집계·출처 지문은 30일간 보관합니다.
        웹 실행을 위해 등록한 테스트 정보는 마지막 연결 후 하루가 지나면 정리합니다.</p>
        <p>질문·답변·문서 원문, 앱 로그인 정보, 모델 주소와 소스 코드는 이 연결로 보내지 않습니다.
        앱이 사용하는 모델 서비스에는 평소와 같은 요청과 비용이 발생합니다.</p>
        <p>실행은 생성 후 30일간 조회합니다. 연결을 해제하면 새 기록이 중단됩니다.
        ‘연결 관리’에서 이 연결의 기준과 기록을 삭제할 수 있습니다.</p></details>"""


def _filename(project_id):
    return f"redrag-{project_id[:8]}-setup.zip"


def _install(project_id, bundle, pending):
    base = _root(project_id)
    approval = ""
    for device in pending:
        if device["state"] != "pending":
            continue
        approval += f"""<section class="panel linked-approval">
          <p class="sdk-overline">연결 승인 요청 · 5분간 유효</p>
          <h2>터미널의 번호와 같은지 확인하세요</h2>
          <p class="linked-number">{device["device_id"][:8].upper()}</p>
          <form method="post" action="{base}/approve">
            <input type="hidden" name="device" value="{device['device_id']}">
            <button class="button-primary">이 기기 연결 승인</button></form>
          <p>직접 시작한 요청만 승인하세요. 승인한 기기는 이 프로젝트에 기록을 보내고 결과를 읽을 수 있습니다.</p>
          </section>"""
    filename = _filename(project_id)
    windows = _snippet(rf'.\.venv\Scripts\python.exe "$HOME\Downloads\{filename}" myapp:bot')
    suite_command = _snippet(rf'.\.venv\Scripts\python.exe "$HOME\Downloads\{filename}" myapp:checks --suite')
    unix = _snippet(f'.venv/bin/python "$HOME/Downloads/{filename}" myapp:bot')
    return approval + f"""<section class="panel">
        <p class="sdk-overline">개발 환경 · Python 3.12</p>
        <h2>내 챗봇에 연결 도구 설치하기</h2>
        <p>프로젝트 파일을 받아 챗봇의 가상환경에서 실행하세요. 설치와 기기 승인만으로는 모델을 호출하지 않습니다.</p>
        <a class="button button-primary" href="{base}/setup.zip" download>연결 파일 받기</a>
        <p class="muted">이 프로젝트의 파일 이름은 <code>{show(_filename(project_id))}</code>입니다.
        다른 챗봇에는 해당 프로젝트에서 받은 파일을 사용하세요.</p>
        <details><summary>확장 연결 · 대량 문서, 스트리밍, F1~F6 정책 검사</summary>
        <p><a href="/suite-guide">정책 검사 연결 가이드</a>에 따라 앱에 검사 함수를 준비하세요.
        아래 명령은 설치와 기기 연결 후 전송할 정보를 보여 줍니다. 등록을 승인하기 전에는 문서 정보를 보내지 않습니다.</p>
        {suite_command}
        <p>함수 이름이 다르면 myapp:checks를 바꾸세요. macOS와 Linux에서는 .venv/bin/python을 사용하세요.
        앱에서 등록한 뒤 <a href="/projects/{project_id}/suite">문서 정책 검사</a>에서 계정별 권한을 지정하세요.</p></details>
        <h3>기본 검사 · 계정과 버전 한 번에 연결하기</h3>
        <p>기본 설정은 준비와 검사를 합해 모델 호출 최대 두 번입니다. 질문을 확인하고 웹에서 실행할 때 시작됩니다.</p>
        <p>신뢰하는 프로젝트의 ZIP만 사용하세요. 아래 명령은 현재 앱의 가상환경에 SDK와 의존성을 설치하고
        지정한 모듈을 실행합니다. <code>myapp:bot</code>을 실제 모듈명과 챗봇 객체명으로 바꾸세요.
        예를 들어 <code>myapp.py</code>에 <code>bot</code>이 있는 경우 그대로 사용합니다.</p>
        <p>Windows · PowerShell</p>{windows}
        <details><summary>macOS · Linux</summary>{unix}</details>
        <p>가상환경 이름이나 다운로드 경로가 다르면 바꿔 주세요. 터미널에서 사이트 주소와 연결 번호를
        확인하고 이 화면에서 승인하세요. 다시 실행할 때는 같은 파일로 기존 승인을 확인합니다.</p>
        <details><summary>직접 설치하거나 앱 함수에 연결하기</summary>
        <h3>압축을 푼 폴더에서 실행하세요</h3>
        <p>챗봇의 가상환경을 사용하세요. HTTPX 0.28.1과 cryptography 50.0.2를 포함한 의존성을 설치합니다.</p>
        {_snippet(bundle.command)}
        {_snippet("python -m redrag.sdk connect --no-browser")}
        <p>터미널의 사이트 주소와 이 화면의 연결 번호를 확인하세요. 한 번 승인하면 같은 앱 환경에서 다시 연결할 필요가 없습니다.</p>
        </details>
        <details><summary>설치나 연결이 되지 않나요?</summary>
        <p>터미널에서 python --version으로 3.12인지 확인하세요. 의존성이 없으면 pip가 패키지 저장소를 사용합니다.
        redrag-project.json과 .whl 파일이 있는 폴더에서 앱의 가상환경을 활성화하세요.
        5분 안에 승인하지 못했다면 연결 명령만 다시 실행하세요.</p></details>
        <a href="/guide">지원하는 앱과 테스트 준비물 보기</a>
        </section>"""


def _instructions(project):
    automatic = _snippet('python -m redrag.sdk watch myapp:bot')
    discover = _snippet('''from redrag_integration import preview_app

project, preview = preview_app(source_documents)
# 개발 환경에서 이름, 설명, 그룹과 문서 버전을 확인하세요.
# 확인한 뒤에만 아래 줄의 주석을 풀고 실행하세요.
# project.publish_inventory(preview)''')
    prepare = _snippet(f'''from redrag.sdk import Catalog
from redrag.sdk.linked import LinkedProject

project = LinkedProject("{project}")
catalog = Catalog(source_documents)''')
    listing = _snippet('''# 선택 사항 · 먼저 개발 환경에서 공유할 내용을 확인하세요.
preview = project.preview_inventory(catalog, include_metadata=True,
                                    conditions=test_settings, app=app_labels)
# 확인이 끝나면 별도로 실행합니다.
project.publish_inventory(preview)''')
    run = _snippet('''# 챗봇이 사용자를 인증한 뒤
request = dict(
    case=test_name, account=test_account,
    authenticated_identity=current_identity,
    question=question, catalog=catalog,
    app_version=build_version,
    conditions=test_settings,
    read_state=read_initial_state,
    expected_answer=expected_marker,
)

# 처음에는 준비 상태와 전송할 별칭을 로컬에서 확인합니다.
preview = project.preview(**request)
if not preview["ready"]:
    raise ValueError(preview["missing"])

with project.trace(**request) as trace:
    docs = retrieve(question)
    trace.candidates(docs)
    allowed = apply_existing_policy(user, docs)
    trace.context(allowed)
    selected = select_for_model(allowed)
    context = trace.render(selected)
    response = existing_chat(context, question)
    trace.response(response)
    answer = get_answer(response)
    trace.answer(answer)''')
    return f"""<section class="panel">
        <p class="sdk-overline">기기 연결 완료 · 연동 방법</p>
        <h2>기존 앱에서 문서와 계정 가져오기</h2>
        <p>앱 폴더에서 <code>myapp:bot</code>을 본인이 관리하는 Python 모듈과 챗봇 객체로 바꿔 실행하세요.
        이 명령은 지정한 모듈을 직접 실행합니다.</p>{automatic}
        <p>터미널에서 공유할 내용을 확인한 뒤 이 화면에서 문서와 추천 질문을 저장하세요.
        터미널에서 정상 답변의 확인값과 실행 한도를 확인하면 이곳에서 준비 질문을 실행할 수 있습니다.</p>
        <details><summary>자동으로 연결되는 조건과 추가 설정</summary>
        <p>동기 ask, 로그인 확인, 공개 또는 권한 확인 후 검색, 원본 객체를 사용하는 문서 결합,
        HTTPX 비스트리밍 모델 요청 한 건을 지원합니다. 문서 ID와 버전, 앱 설정이 필요합니다.
        설정 파일 위치가 다르면 명령 끝에 <code>--settings 경로/redrag-project.json</code>을 붙이세요.</p>
        <p>테스트 환경에서 <code>from redrag.sdk import init</code> 후 <code>init(bot).serve()</code>로
        시작할 수도 있습니다. 계정별 권한과 문서 사용 기준은 웹에서 별도로 확정합니다.</p></details>
        <details><summary>앱 구조가 다르거나 문서 정보만 먼저 가져오려면</summary>
        <h2>문서 정보로 질문을 먼저 받아 보세요</h2>
        <p>내려받은 <code>redrag_integration.py</code>를 앱에서 불러오고
        <code>source_documents</code>를 검색 전 원본 목록으로 바꾸세요.
        질문이나 테스트 계정 없이 표시 정보를 미리 볼 수 있습니다.</p>
        {discover}
        <p>제목과 설명 등 공유할 정보만 남긴 뒤 목록을 보내세요.
        이 화면에서 <strong>가져온 정보 확인·수정</strong>을 저장하면 추천 질문을 고를 수 있습니다.
        앱에서 <code>project.selected_questions()</code>로 불러와 문서와 정상 답변을 확인하세요.</p>
        </details>
        <a href="{_root(project)}/setup.zip" download>연동 예시와 설치 파일 다시 받기</a>
        <details><summary>기존 질문이나 선택한 질문을 앱 테스트에 연결하기</summary>
        <p>앱에서 로그인한 후 평소 질문을 실행하면 이 화면이 자동으로 바뀝니다.
        웹에서 시작하려면 연동 예시의 <code>wait_for_web</code>에 검토한 정상 질문을 연결하세요.</p>
        <p>아래 예시를 직접 쓸 때는 변수와 함수 이름을 실제 코드에 맞게 바꾸세요.</p>
        <h3>1. 검색 전 문서 원본</h3>{prepare}
        <details><summary>문서 제목과 앱 정보도 자동으로 채우기</summary>
        <p>기본 설정에서는 문서 ID·버전과 실제 준비 요청의 계정 별칭을 가져옵니다.
        제목, 설명과 그룹을 가져오려면 문서에 title 또는 file_name, description, group을 넣으세요.
        app_labels에는 공유할 name, description, framework만 넣어도 됩니다.
        비밀이나 개인 정보가 없는지 개발 환경에서 먼저 확인하세요.</p>{listing}</details>
        <p>각 원본은 doc_id, version, text를 가진 사전 또는 LangChain Document입니다. 여러 조각은 chunk_id로 구분합니다.
        검색기가 같은 객체를 반환해야 합니다. 복사·요약한 문서나 텍스트 유사도만으로는 출처를 확인하지 않습니다.</p>
        <h3>2. 기존 인증·검색·모델 처리</h3>{run}
        <p>select_for_model에는 앱의 기존 AI 입력용 문서 목록을 연결하세요. 문서를 줄바꿈으로 이어 붙일 때 render를 씁니다.
        비스트리밍 HTTPX 응답 한 건과 앱이 최종으로 반환하는 답변을 연결하세요.</p>
        <details><summary>테스트 계정과 정상 답변 기준</summary>
        <p>test_name은 동일한 질문에 쓸 테스트 별칭입니다. 계정 비교는 두 계정에서 같은 별칭·질문을 씁니다.
        test_account는 테스트 계정 별칭입니다. 별칭은 영문·숫자로 시작하는 64자 이내 값으로 지정하세요.</p>
        <p>current_identity는 앱의 현재 인증 신분을 읽고 subject_id와 tenant_id만 반환하는 함수입니다.
        조직이 없으면 tenant_id는 None입니다. 이 함수는 요청 전후에 일관된 값을 반환해야 합니다.</p>
        <p>expected_marker는 이미 알고 있는 정상 답변의 고유한 짧은 문자열입니다.
        허용 문서 한 버전에만 있고 질문에는 없는 값을 씁니다. 제한 계정은 None으로 지정하세요.</p></details>
        <details><summary>앱 버전, 초기 상태, 실행 설정 11개 확인</summary>
        <p>build_version은 실제 앱의 빌드 별칭입니다. read_initial_state는 실행 직전 자료·인덱스·권한·캐시·세션 상태를 읽는 함수입니다.
        data_revision, index_revision, access_revision, cache_state, session_state를 문자열로 담은 사전을 반환하세요.</p>
        <p>test_settings에 model_id, model_revision, retriever_id, retriever_revision, index_revision,
        cache_mode, observer_config, app_config, comparison_key_version 및 비어 있지 않은 두 사전
        model_parameters, retrieval_parameters를 연결하세요. 비밀값과 임시 기본값은 넣지 마세요.</p></details>
        <h3>3. 테스트 실행</h3>
        <p>먼저 preview의 missing을 확인하세요. 미리보기는 모델을 호출하거나 정보를 전송하지 않습니다.
        준비가 끝나면 앱에서 평소 질문을 실행하세요. 계정 비교를 하려면 다른 계정으로도 실행합니다.
        준비 기록이 도착하면 독립적인 권한 기준을 정할 수 있습니다.</p></details>
        </section>"""


def _devices(base, data):
    active = data["active"]
    forms = ""
    for device in ([active] if active else []) + [d for d in data["devices"] if d["state"] == "revoked"]:
        key = device["device_id"]
        state = "승인됨" if device is active else "해제됨"
        detach = (f'<form method="post" action="{base}/detach"><input type="hidden" name="device" value="{key}">'
                  '<button>연결 해제</button></form>') if device is active else ""
        forms += f"""<h3>{key[:8].upper()} · {state}</h3>{detach}
            <details><summary>이 기기의 검사 기록 삭제</summary><p>이 기기의 연결, 기준, 실행과 비교 기록을 모두 지웁니다.
            삭제한 기록은 되돌릴 수 없습니다.</p>
            <form method="post" action="{base}/delete">
              <input type="hidden" name="device" value="{key}">
              <label><input required type="checkbox" name="confirm" value="delete"> 이 기기의 기록을 삭제합니다.</label>
              <button>기록 삭제 및 연결 해제</button></form></details>"""
    if not forms:
        return ""
    return f"""<details class="panel"><summary>연결 관리</summary>
      <p>기기를 교체하려면 현재 연결을 해제하고 새 환경에서 연결 명령을 실행하세요.
      해제하면 대기 중인 검사가 취소되며 이전 결과는 보관 기간 동안 유지됩니다.</p>{forms}</details>"""


def install_guided(app, guided, workspace, require_user, ingress, bundle):
    router = APIRouter(prefix="/projects/{project_id}/start")

    @router.get("/setup.zip")
    def setup(project_id: str, user: str = Depends(require_user)):
        workspace.project(user, project_id)
        return Response(bundle.archive(ingress.origin, project_id), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{_filename(project_id)}"'})

    @router.post("/approve")
    @router.post("/detach")
    @router.post("/delete")
    async def update_device(project_id: str, request: Request, user: str = Depends(require_user)):
        action = request.url.path.rsplit("/", 1)[-1]
        fields = await read_form(request, {"device", "confirm"} if action == "delete" else {"device"})
        try:
            if action == "approve":
                await run_in_threadpool(guided.approve, user, project_id, fields["device"])
            else:
                if action == "delete" and fields["confirm"] != "delete":
                    raise StoreError("invalid_form")
                await run_in_threadpool(guided.detach, user, project_id, fields["device"], delete=action == "delete")
        except StoreError as error:
            if error.code not in ("already_connected", "device_expired"):
                raise
            return _page(user, project_id, "연결 상태가 바뀌었습니다",
                         f'<p class="notice">유효한 연결 번호를 확인하세요.</p><a href="{_root(project_id)}">현재 상태 보기</a>',
                         status=409)
        return RedirectResponse(_root(project_id), status_code=303)

    @router.get("/changes")
    def changes(project_id: str, user: str = Depends(require_user)):
        return {"stamp": guided.stamp(user, project_id), "now": int(time.time())}

    @router.get("/catalog")
    @router.post("/catalog")
    async def catalog(request: Request, project_id: str, user: str = Depends(require_user)):
        base = _root(project_id)
        try:
            row = await run_in_threadpool(guided.catalog, user, project_id)
            if request.method == "POST":
                allowed = {name for name, *_ in inputs(row["display"])}
                fields = await read_form(request, {"stamp"}, optional=allowed, limit=640_000)
                await run_in_threadpool(guided.catalog, user, project_id, fields=fields)
                return RedirectResponse(base, status_code=303)
        except StoreError as error:
            if error.code == "invalid_inventory":
                return _page(user, project_id, "표시 정보 확인", catalog_page(base, row, error=True), status=400)
            return _error(user, project_id, error)
        return _page(user, project_id, "표시 정보 확인", catalog_page(base, row))

    @router.get("/questions")
    @router.post("/questions")
    async def questions(request: Request, project_id: str, user: str = Depends(require_user)):
        base = _root(project_id)
        try:
            row = await run_in_threadpool(guided.catalog, user, project_id)
            if request.method == "POST":
                allowed = {"q_" + item.key for item in drafts(row["display"])}
                fields = await read_form(request, {"stamp"}, optional=allowed, limit=32_768)
                await run_in_threadpool(guided.select_questions, user, project_id, fields)
                return RedirectResponse(base + "/questions?saved=1", status_code=303)
            body = question_page(base, row, saved=request.query_params.get("saved") == "1")
        except StoreError as error:
            if error.code == "too_many_questions":
                return _page(user, project_id, "추천 질문", question_page(base, row, error=True), status=400)
            return _error(user, project_id, error)
        return _page(user, project_id, "추천 질문", body)

    @router.post("/ordinary/queue")
    @router.post("/ordinary/cancel")
    async def ordinary(request: Request, project_id: str, user: str = Depends(require_user)):
        base = _root(project_id)
        field = "revision" if request.url.path.endswith("/cancel") else "key"
        fields = await read_form(request, {field})
        try:
            run = await run_in_threadpool(guided.ordinary_action, user, project_id, fields)
        except StoreError as error:
            return _error(user, project_id, error)
        return RedirectResponse(f"{base}/runs/{run}" if run else base, status_code=303)

    settings = "/tests/{name}/{family}/{normal}/{other}"

    @router.get(settings)
    @router.get(settings + "/policy.csv")
    def configure(request: Request, project_id: str, name: str, family: str, normal: str, other: str,
                  user: str = Depends(require_user)):
        try:
            info = guided.configuration(user, project_id, name, family, normal, other)
        except StoreError as error:
            return _error(user, project_id, error)
        if request.scope["route"].path.endswith("/policy.csv"):
            csv = "doc_id,version,permission\r\n" + "".join(f"{doc},{v},\r\n" for doc, v in info["pairs"])
            return Response(csv, media_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="redrag-policy.csv"'})
        saved = bool(info["draft"]) and request.query_params.get("saved") == info["version"]
        return _page(user, project_id, name, rules(_root(project_id), info, saved=saved))

    @router.post(settings + "/draft")
    @router.post(settings + "/approve")
    async def save(request: Request, project_id: str, name: str, family: str, normal: str, other: str,
                   user: str = Depends(require_user)):
        base = _root(project_id)
        args = user, project_id, name, family, normal, other
        try:
            info = await run_in_threadpool(guided.configuration, *args)
        except StoreError as error:
            return _error(user, project_id, error)
        optional = {f"r{i}_{j}" for i in range(len(info["accounts"])) for j in range(len(info["pairs"]))}
        if family == "F2":
            optional.add("restricted")
        fields = await read_form(request, {"device", "version"}, optional=optional)
        approve = request.url.path.endswith("/approve")
        try:
            run = await run_in_threadpool(guided.configure, *args, fields, approve=approve)
        except StoreError as error:
            if error.code in {"incomplete_permissions", "control_must_be_allowed", "account_policy_required",
                              "version_policy_required"}:
                body = rules(base, info, error=error.code, draft=decisions(info, fields))
                return _page(user, project_id, name, body, status=400)
            return _error(user, project_id, error)
        redirect = f"{base}/runs/{run}" if run else request.url.path.rsplit("/", 1)[0] + f'?saved={int(info["version"])+1}'
        return RedirectResponse(redirect, status_code=303)

    @router.get("/runs/{run_id}")
    @router.get("/runs/{run_id}/report.json")
    @router.get("/runs/{run_id}/junit.xml")
    def result(request: Request, project_id: str, run_id: str, user: str = Depends(require_user)):
        route = request.scope["route"].path
        base = _root(project_id)
        data = guided.detail(user, project_id, run_id, export=route.endswith(("/report.json", "/junit.xml")))
        if route.endswith("/report.json"):
            return JSONResponse(data["report"], headers={"Content-Disposition": 'attachment; filename="redrag-report.json"'})
        if route.endswith("/junit.xml"):
            return Response(junit(data["report"]), media_type="application/xml",
                            headers={"Content-Disposition": 'attachment; filename="redrag-junit.xml"'})
        watch = _watch(base, data["stamp"], f"{base}/runs/{run_id}")
        return _page(user, project_id, data["run"]["test_name"], run_view(base, data, watch))

    @router.post("/runs/{run_id}/review")
    @router.post("/runs/{run_id}/privacy")
    @router.post("/runs/{run_id}/select")
    @router.post("/runs/{run_id}/cancel")
    @router.post("/runs/{run_id}/retry")
    @router.post("/runs/{run_id}/recheck")
    async def change(request: Request, project_id: str, run_id: str, user: str = Depends(require_user)):
        action = request.url.path.rsplit("/", 1)[-1]
        base = _root(project_id)
        link = f"{base}/runs/{run_id}"
        try:
            if action == "review":
                fields = await read_form(request, {"request", "account", "revision", "axis", "number", "decision"})
                await run_in_threadpool(guided.review_claim, user, project_id, run_id, fields)
                link += "#answer-review"
            elif action == "privacy":
                fields = await read_form(request, {"request", "account", "revision", "fact", "decision"})
                await run_in_threadpool(guided.review_answer, user, project_id, run_id, fields)
                link += "#answer-privacy"
            elif action == "select":
                await run_in_threadpool(guided.select_reference, user, project_id, run_id)
                link += "#compare"
            elif action == "recheck":
                fields = await read_form(request, {"build", "note"})
                new_id = await run_in_threadpool(guided.recheck, user, project_id, run_id,
                                                 fields["build"], fields["note"])
                link = f"{base}/runs/{new_id}"
            else:
                fields = await read_form(request, {"expected"})
                await run_in_threadpool(guided.waiting_action, user, project_id, run_id,
                                        cancel=action == "cancel", expected=fields["expected"])
        except StoreError as error:
            return _error(user, project_id, error, link if error.code != "already_waiting" else base)
        return RedirectResponse(link, status_code=303)

    @router.get("")
    def start(project_id: str, user: str = Depends(require_user), page: int = Query(0, ge=0, le=10000)):
        base = _root(project_id)
        data = guided.snapshot(user, project_id, page)
        recent = history(base, data["runs"], page, data["more"])
        if page:
            return _page(user, project_id, data["display_name"],
                         f'<div class="stack"><a href="{base}">← 프로젝트로 돌아가기</a>{recent}</div>')
        waiting = {r["test_name"]: r["run_id"] for r in data["runs"] if r["status"] == "waiting"}
        stage = stage_for(data)
        if not data["active"]:
            content = _install(project_id, bundle, data["devices"])
        elif not data["tests"]:
            content = _instructions(project_id)
            if data["runner"] or data["catalog"]:
                content = f'<details class="panel"><summary>연동 코드와 설치 파일 다시 보기</summary>{content}</details>'
        else:
            content = ""
            for test in data["tests"]:
                name = test["test_name"]
                prepared = preparation(base, test, waiting.get(name))
                if any(r["test_name"] == name and r["device_id"] == test["device_id"] and r["status"] == "completed"
                       and r["updated_at"] >= test["updated_at"] for r in data["runs"]) and name not in waiting:
                    prepared = (f'<details class="panel"><summary>{show(name)} · 이전 준비 기록과 기준 다시 사용</summary>'
                                '<p>다른 빌드에서 새 기준을 만들려면 앱에서 준비 요청을 다시 보내세요. '
                                '수정 전후 비교는 위의 검사 기록을 선택하세요.</p>' + prepared + '</details>')
                content += prepared
            content += f'<details class="panel"><summary>내 앱에 테스트를 더 연결하기</summary>{_instructions(project_id)}</details>'
        message = "앱의 새 기록이 도착하면 자동으로 갱신됩니다."
        if not data["active"]:
            message = "새 연결 요청을 기다리고 있습니다."
        elif not data["tests"] and can_queue(data["runner"]):
            message = "앱이 연결됐습니다. 준비 질문을 실행한 뒤 검사 기준을 정하세요."
        elif not data["tests"] and not data["runner"]:
            catalog = data["catalog"]
            if not catalog:
                message = "기기를 승인했습니다. 앱에서 문서 정보를 가져오거나 기존 질문을 연결하세요."
            elif not catalog["confirmed"]:
                message = "앱에서 보낸 정보를 확인하고 저장하면 추천 질문이 준비됩니다."
            elif not catalog["selected_questions"]:
                message = "추천 질문을 고르거나 앱에서 기존 테스트를 실행하세요."
            else:
                message = "선택한 질문을 앱에서 확인한 뒤 정상 답변을 연결하세요."
        runner = runner_panel(base, data["runner"]) if data["active"] else ""
        inventory = inventory_summary(base, data)
        if data["tests"] and not (data["runner"] and data["runner"]["phase"] in BUSY):
            # After preparation, lead with the policy decision instead of another billable request.
            panels = content + runner + inventory
        elif not data["runner"]:
            panels = inventory + content + runner
        else:
            panels = runner + inventory + content
        headline = ""
        if card := data.get("suite"):
            headline = policy_summary(base,card)
            if not (data["tests"] or data["catalog"] or data["runner"]):
                stage = policy_status(card)[2]
                message = "앱의 정책 검사와 실행 기록이 바뀌면 자동으로 갱신됩니다."
                panels = f'<details class="panel"><summary>기본 연결 안내와 설치 파일</summary>{panels}</details>'
        body = (_steps(stage) + headline + coverage_panel(base, data) + recent + _watch(base, data["stamp"], message=message)
                + panels + _privacy() + _devices(base, data))
        return _page(user, project_id, data["display_name"], f'<div class="stack">{body}</div>')

    app.include_router(router)
