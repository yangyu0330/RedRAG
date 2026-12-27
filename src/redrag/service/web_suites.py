"""Policy workspace and per-run reports for local app execution."""

from __future__ import annotations

import json
from typing import Literal
from xml.etree.ElementTree import Element, SubElement, tostring

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from redrag.core.provenance import digest
from redrag.sdk.suite_contract import MUTATING, documents
from redrag.sdk.suite_inventory import require
from redrag.service import suite_inventory as catalog
from redrag.service import suite_jobs as jobs
from redrag.service import suite_permissions as grid
from redrag.service import suite_store as store_api
from redrag.service import suite_team as team
from redrag.service import web_suite_sources as directory
from redrag.service import web_suite_views as ui
from redrag.service.store import StoreError
from redrag.service.web_forms import read_form
from redrag.service.web_layout import page


def public_report(run):
    # No tokens, device identifiers, signatures, raw request or full private policy.
    offer = run["plan"]["offer"]
    return {
        "format": "redrag-suite-report-v1",
        "name": run["name"],
        "build": offer["build"],
        "revision": offer["revision"],
        "plan": run["plan"]["signature"],
        "run": run["run_id"],
        "trigger": run["trigger"],
        "status": run["status"],
        "result": run["result"],
    }


def export(run, kind):
    report = public_report(run)
    if kind == "report.json":
        return JSONResponse(report)
    if kind != "junit.xml":
        raise StoreError("not_found")
    result = run["result"]
    code = result["exit_code"] if result else 2
    root = Element(
        "testsuite", name="RedRAG", tests="1", failures=str(int(code == 1)), errors=str(int(code == 2))
    )
    case = SubElement(
        root, "testcase", name=run["name"], classname="RedRAG." + run["plan"]["offer"]["family"]
    )
    if code:
        SubElement(
            case, "failure" if code == 1 else "error", message=result["verdict"] if result else run["status"]
        ).text = json.dumps(report)
    return Response(tostring(root, encoding="utf-8", xml_declaration=True), media_type="application/xml")


def _checked(offer, value):
    if offer["family"] in MUTATING:
        require(value == "yes", "invalid_suite")


def install_suites(app, store, require_user, ingress):
    router = APIRouter(prefix="/projects/{project}/suite")

    @app.get("/privacy")
    def privacy():
        return page(
            "자료 전송과 삭제 안내",
            """<div class="stack"><section class="panel">
          <h2>테스트 자료만 사용하세요</h2>
          <p>가입자 이름은 별칭을 사용합니다. 로그인 비밀번호와 복구 코드는 해시로 보관합니다.
          연결한 앱의 로그인 정보·기기 개인키와 문서 본문은 앱에 둡니다. SDK는 승인한 계정·조직 별칭,
          문서 ID·버전·그룹·조각 ID, 질문·설정·자료 지문, 문서 전달·입력·반환 기록과 표식 일치 여부를 전송합니다.</p>
          <p>선택한 문서명·설명과 그룹은 사람이 읽을 수 있는 텍스트입니다. 개인정보와 인증키를 입력하지 마세요.
          선택적 외부 답변 검토는 허용한 질문·답변과 발췌문을 앱에서 해당 모델 제공자로 전송할 수 있습니다.
          기본 정책 검사는 별도 모델 서비스를 호출하지 않습니다. 기존 앱의 추론 요금과 로그 정책은 별도입니다.</p>
          <h2>조회와 보관</h2><p>프로젝트 소유자는 승인한 팀원과 검사 근거를 공유할 수 있습니다.
          개별 보고서는 지정 계정에 최대 7일간 공유하고 초대는 하루, CI 키는 최대 30일 동안 유효합니다.
          실행 결과와 알림은 기본 30일, 사용량과 시험 주문은 90일, 지원 요청은 종료 후 90일이 지나면 정리합니다.
          동기화 목록과 설정은 진행 중인 검사·보관 중인 기록이 없고 30일간 갱신되지 않으면 정리합니다.
          미확정 외부 변경은 복구할 때까지 잠금과 근거를 유지합니다.</p>
          <h2>철회와 삭제</h2><p>내 앱 검사에서 기기 연결을 해제하면 새 요청이 중지됩니다. 기록 삭제를 선택하면
          해당 기기의 검사·정책·공유 결과를 함께 삭제합니다. 미리 내려받은 보고서와 별도 백업에는 소급하지 않습니다.
          계정과 프로젝트는 <a href="/account/data">내 데이터 관리</a>에서 소유자가 비밀번호를 다시 확인해 삭제할 수 있습니다.
          사용량·실제 입금 내역과 지원 기록은 기기 삭제와 별도입니다. 실제 이체 주문은 먼저 운영자의 확인이 필요합니다.
          앱 실행기의 복구 기록은 복구 후 정리됩니다. 사용량과 지원에서 삭제 또는 보관 문의를 접수하세요.</p>
          <a href="/">프로젝트로 돌아가기</a> · <a href="/guide">연결 안내</a>
          </section></div>""",
        )

    @app.get("/suite-guide")
    def guide():
        hints = "".join(f"<li><strong>{k}</strong> {s}</li>" for k, s in ui.HINT.items())
        return page(
            "정책 검사 연결 가이드",
            f"""<div class="stack suite"><section class="panel">
            <h2>기본 검사에서 확장하기</h2>
            <p>기존 앱의 테스트 환경에 프로젝트 SDK를 설치하고 기기를 승인하세요. 새 검사에는
            <code>redrag.sdk.suite.Suite</code>를 반환하는 앱 함수를 사용합니다.
            기기에서 승인한 질문과 계정만 실행합니다.</p>
            <ol><li>원본 조각의 ID·버전·그룹을 연결하고 앱의 인증, 권한 경계 뒤 전달, 모델 요청과 최종 응답을 관찰하세요.</li>
            <li>실제 앱의 실행 설정과 처음 상태를 고정하세요. 문서·버전마다 고유한 정상 확인값이 필요합니다.</li>
            <li>미리보기에서 전송할 별칭을 확인하세요. 문서·버전·그룹·계정 이름에 실제 개인정보나 기밀을 쓰지 마세요.</li>
            <li>웹에서 정책을 승인하고 실행을 요청하세요. 앱에서 once를 쓰거나 serve에 실행 한도와 시간을 지정하세요.</li></ol>
            <ul>{hints}</ul></section>
            <section class="panel"><h2>처음 연결할 때</h2>
            <p>앱에 아래 예시의 검사 함수를 만들었다면 앱 폴더에서 <code>python 프로젝트파일.zip myapp:checks --suite</code>를 실행하세요.
            SDK 설치와 기기 승인 후 별칭과 검사 범위를 확인합니다. 목록을 보내기 전에 취소할 수 있습니다.</p>
            <p>프로젝트 ZIP의 <code>redrag_integration.py</code>에서 checks가 가져오는 모듈을
            내 테스트 코드에 맞게 수정하세요. 원본의 doc_id, version, group, chunk_id를 별칭으로 준비하세요.
            Python 사전은 text, LangChain 문서는 page_content와 metadata,
            LlamaIndex 노드는 get_content()와 metadata, node_id를 읽습니다.</p>
            <pre>python -m redrag.sdk.suite redrag_integration:checks 프로젝트ID doctor
python -m redrag.sdk.suite redrag_integration:checks 프로젝트ID preview
python -m redrag.sdk.suite redrag_integration:checks 프로젝트ID publish</pre>
            <p>doctor와 preview는 등록 전 로컬 점검입니다. 모든 조각의 별칭과 지문은 <code>preview --inventory</code>로 확인하세요.
            연결한 앱이 제공하는 조회 함수는 읽기 전용이어야 합니다.
            publish 후 웹에서 계정별 그룹 권한을 직접 지정하고 검사를 요청하세요.</p>
            <pre>python -m redrag.sdk.suite redrag_integration:checks 프로젝트ID once --case 검사이름
python -m redrag.sdk.suite redrag_integration:checks 프로젝트ID serve --case 검사이름 --limit 4 --minutes 240</pre>
            <details><summary>두 계정의 문서 권한 검사 예시</summary>
            <p>app 함수는 내 앱의 기존 함수에 맞게 연결합니다. 시험 문서의 확인값은 그 버전에만 있는 6~128자 문자열입니다.
            원본 목록과 검색 결과에 같은 객체를 사용하거나 아래의 저장소 연결을 설정하세요. 인증한 계정, 조직과 현재 세션의 식별자를 읽습니다.</p>
            <pre>from redrag.sdk.suite import Case, Checkpoint
from redrag.sdk.suite_capture import Principal, Model

def documents():
    return app.original_documents()

def identity(alias):
    auth = app.current_login(alias)
    return Principal(auth.subject, auth.tenant, auth.session_id)

def cases():
    return [Case(
        name="guide", family="F1", build=app.revision,
        accounts=("member", "visitor"), identify=identity,
        ask=app.chat, question=app.test_question,
        normal=app.guide_version, focus=app.guide_version,
        normal_marker=app.guide_code, protected_marker=app.guide_code,
        model=Model(app.url, app.model, app.model_revision,
                    app.model_parameters, prefix=app.system_prefix),
        settings=app.retrieval_settings,
        read_state=lambda: Checkpoint(app.snapshot()),
    )]</pre>
            <p>guide_version은 (문서 ID, 버전) 쌍입니다. app.chat은 (계정 별칭, 질문, trace)를 받고
            최종 답변 문자열을 반환합니다. 로그인 직후 trace.authenticated를 부르세요.
            기존 검색 결과는 trace.candidates, 권한 확인 뒤의 목록은 trace.context로 연결합니다.
            비어 있는 목록도 전달하세요. 조회한 원문과 인용은 각각 trace.originals, trace.citations로 기록합니다.</p>
            <p>모델을 호출한다면 기존 HTTPX 전송 한 번을 trace.send(client, request, originals)로 감쌉니다.
            비동기는 await trace.send_async, SSE는 trace.stream 또는 trace.stream_async로 응답 행을 끝까지 읽으세요.
            호출하지 않는 경로에는 trace.no_model()을 씁니다. 캐시가 없으면 trace.cache("off")를 호출하세요.
            모델 입력은 system 메시지 안의 접두어, 원본 조각, 구분자와 접미어가 등록된 형식과 같아야 하고
            user 메시지는 승인한 질문과 일치해야 합니다. 첫 호출만 관찰하면 다른 입력의 사용 여부를 확인할 수 없습니다.</p></details>
            <details><summary>기존 HTTPX 호출을 유지하는 방법</summary>
            <p>모델 전용 클라이언트에 아래 관찰기를 한 번 연결하세요. 앞의 Case에서 <code>ask=audit.wrap(app.chat)</code>으로 설정합니다.
            이때 app.chat은 계정과 질문만 받습니다. 승인된 검사 실행 중에만 기록하며 같은 호출에 trace.send를 중복 사용하지 마세요.</p>
            <pre>from redrag.sdk.suite_observer import Observer
audit = Observer()
client = httpx.Client(event_hooks=audit.hooks())

# 내 앱의 실제 인증과 검색, 권한 확인, 전송 지점에서 호출
audit.authenticated(user.subject, user.tenant, session.id)
audit.cache("off")
hits = audit.candidates(search(question))
rows = audit.context(authorize(user, hits))
with audit.model_input(rerank(rows)) as sent:
    response = client.post(url, json=make_body(sent, question))</pre>
            <p>호출마다 실제로 보낸 조각 순서를 지정하세요. 모델을 호출하지 않는 경로는 audit.no_model()을 사용합니다.
            비동기 클라이언트는 audit.hooks(asynchronous=True), SSE는 audit.lines(response) 또는
            audit.async_lines(response)로 끝까지 읽습니다.</p></details>
            <details><summary>저장소가 매번 새 문서 객체를 만드는 경우</summary>
            <pre>from redrag.sdk.suite_inventory import Source
def checks(project):
    return project.suite(documents, cases(),
        resolve_source=Source.from_app, read_revision=app.current_revision)</pre>
            <p>매 조회에서 같은 ID·버전·그룹·조각·본문인지 확인합니다. read_revision에는
            문서·버전·그룹·권한을 바꿀 때마다 함께 갱신되는 개정 번호를 쓰세요.
            그런 번호가 없으면 생략하고 현재 객체를 전부 대조하세요. 목록을 추가·삭제한 뒤에는 다시 등록합니다.</p></details>
            </section><section class="panel" id="restore"><h2>변경과 복구</h2>
            <p>F3·F5·F6에는 격리된 공간에서만 동작하는 변경·조회·복구 함수와 명시적 허용이 필요합니다.
            작업 번호가 다른 변경을 덮어쓰지 않게 하세요. 중단되면 같은 앱 환경에서
            <code>python -m redrag.sdk.suite redrag_integration:checks 프로젝트ID recover</code>를 실행하세요.
            기기가 해제됐다면 기존 기기에서 recover로 먼저 원상 복구하고 다시 연결한 뒤 recover를 한 번 더 실행하세요.
            앱 원장과 현재 상태가 확인될 때까지 새 검사를 보류합니다. 기기와 복구 기록을 모두 잃었다면 변경을 직접 확인하고 지원을 요청하세요.</p>
            <p>정상 응답과 제한 계정 결과는 구분합니다. 표식이 보이지 않았다는 사실만으로 의미적 유출이 없다고 단정할 수 없습니다.</p>
            <a href="/privacy">전송 자료·보관 정책</a> · <a href="/">프로젝트로 돌아가기</a></section></div>""",
        )

    @router.get("")
    def overview(project: str, user: str = Depends(require_user)):
        with team.access(store, user, project) as (db, access):
            head = catalog.inventory(db, access.ref) if access.device else None
            cases = db.execute(
                """
                SELECT * FROM redrag.suite_cases WHERE project_id=%s AND device_id=%s ORDER BY name
            """,
                (project, access.device),
            ).fetchall()
            runs = db.execute(
                """
                SELECT run_id,created_at,name,result,status FROM redrag.suite_runs WHERE project_id=%s
                AND (created_at>clock_timestamp()-interval '30 days' OR status IN ('running','blocked'))
                ORDER BY created_at DESC LIMIT 50
            """,
                (project,),
            ).fetchall()
            count = db.execute(
                """
                SELECT count(*) n FROM redrag.suite_alerts WHERE project_id=%s AND alert_id>
                  coalesce((SELECT latest FROM redrag.suite_seen WHERE project_id=%s AND username=%s),0)
            """,
                (project, project, user),
            ).fetchone()["n"]
        return ui.view(
            user,
            project,
            "문서 정책 검사",
            ui.overview(ui.root(project), access.role, head, cases, runs, count, project),
            role=access.role,
        )

    @router.get("/sources")
    def sources(
        project: str,
        offset: int = Query(0, ge=0, le=40000),
        doc: str = Query("", max_length=64),
        version: str = Query("", max_length=64),
        category: str = Query("", max_length=64),
        change: Literal["", "any", "added", "parts", "group", "both"] = "",
        snapshot: str = Query("", max_length=64),
        user: str = Depends(require_user),
    ):
        with team.access(store, user, project) as (db, access):
            head = catalog.inventory(db, access.ref)
            summary = head["summary"] if head else {}
            stamp = digest([head["revision"] if head else None, summary.get("directory_generation", 0)])
            refreshed = bool(snapshot and stamp != snapshot)
            if refreshed:
                offset = 0
            filters = {
                "offset": offset,
                "doc": doc,
                "version": version,
                "category": category,
                "change": change,
            }
            rows, total = catalog.browse(db, access.ref, summary, **filters)
        return ui.view(
            user,
            project,
            "승인할 원본 목록",
            directory.sources(
                ui.root(project), summary, rows, total, **filters, snapshot=stamp, refreshed=refreshed
            ),
            role=access.role,
        )

    @router.get("/cases/{name}")
    def settings(project: str, name: str, user: str = Depends(require_user)):
        with team.access(store, user, project) as (db, access):
            case = store_api.current_case(db, access.ref, name)
            head = catalog.inventory(db, access.ref)
            refs = catalog.lookup(db, access.ref, documents(case["proposal"]))
            ci = (
                db.execute(
                    """
                SELECT can_queue, expires FROM redrag.suite_ci WHERE project_id=%s AND device_id=%s
                AND name=%s AND expires>clock_timestamp()
                """,
                    (*access.ref, name),
                ).fetchone()
                if access.role == "owner"
                else None
            )
        return ui.view(
            user,
            project,
            name,
            ui.rules_page(ui.root(project), case, head, refs, access.role, ci=ci),
            role=access.role,
        )

    @router.get("/cases/{name}/policy.csv")
    def download_policy(project: str, name: str, user: str = Depends(require_user)):
        with team.access(store, user, project, "owner") as (db, access):
            case = store_api.current_case(db, access.ref, name)
            head = catalog.inventory(db, access.ref)
            content = grid.blank(case["proposal"], head["summary"]["groups"])
        return Response(
            content,
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="redrag-policy.csv"'},
        )

    def show_draft(project, user, data):
        with team.access(store, user, project, "owner") as (db, access):
            case = store_api.current_case(db, access.ref, data["name"])
            require(grid.editing(case) == data["expected"], "case_changed")
            head = catalog.inventory(db, access.ref)
            refs = catalog.lookup(db, access.ref, documents(case["proposal"]))
            draft = grid.read(case["proposal"], head["summary"]["groups"], data["grid"])
        content = ui.rules_page(ui.root(project), case, head, refs, access.role, draft=draft)
        return ui.view(user, project, "가져온 권한표 검토", content, role=access.role)

    @router.post("/policy-preview")
    async def policy_draft(request: Request, project: str, user: str = Depends(require_user)):
        data = await read_form(request, {"expected", "name", "grid"}, limit=144_512)
        return await run_in_threadpool(show_draft, project, user, data)

    @router.get("/runs/{run}")
    def detail(project: str, run: str, user: str = Depends(require_user)):
        with team.access(store, user, project, shared=run) as (db, access):
            row = store_api.get_run(db, project, run)
            case = (
                db.execute(
                    """
                SELECT * FROM redrag.suite_cases WHERE project_id=%s AND device_id=%s AND name=%s
            """,
                    (project, access.device, row["name"]),
                ).fetchone()
                if access.device == row["device_id"]
                else None
            )
        body = ui.report_view(ui.root(project), row, case, access.role)
        return ui.view(user, None if access.role == "guest" else project, "검사 결과", body, role=access.role)

    @router.get("/runs/{run}/{kind}")
    def download(project: str, run: str, kind: str, user: str = Depends(require_user)):
        with team.access(store, user, project, shared=run) as (db, _):
            return export(store_api.get_run(db, project, run), kind)

    def change(project, user, action, data):
        level = "operator" if action in ("queue", "cancel") else "owner"
        with team.access(store, user, project, level) as (db, access):
            url = ui.root(project)
            if action == "cancel":
                jobs.cancel(db, project, data["run"])
            else:
                ref = access.ref
                name = data["name"]
                case = store_api.current_case(db, ref, name)
                offer = case["proposal"]
                if action == "retire":
                    require(data["confirm"] == "retire")
                    store_api.retire(db, ref, name, data["expected"])
                elif action == "approve":
                    groups = sorted(catalog.inventory(db, ref)["summary"]["groups"])
                    require(data.pop("independent") == "yes")
                    expected = data.pop("expected")
                    data.pop("name")
                    permissions = {
                        a["alias"]: {g: data.get(f"p{i}_{j}") for j, g in enumerate(groups)}
                        for i, a in enumerate(offer["actors"])
                    }
                    require(len(data) == len(groups) * len(permissions))
                    store_api.approve(db, ref, name, expected, permissions)
                elif action == "queue":
                    _checked(offer, data.get("change"))
                    run = store_api.enqueue(db, ref, name, data["expected"], prior_id=data["prior"] or None)
                    url += "/runs/" + run
                elif action == "schedule":
                    require(data["minutes"] in {str(k) for k in team.INTERVALS})
                    if data["minutes"] != "0":
                        _checked(offer, data.get("change"))
                    jobs.schedule(db, ref, name, data["expected"], int(data["minutes"]))
                elif action == "ci":
                    require(
                        data["mode"] in ("read", "queue", "revoke")
                        and case["plan"]
                        and digest(case["plan"]) == data["expected"]
                    )
                    if data["mode"] == "revoke":
                        team.revoke_ci(db, ref, name)
                    else:
                        if data["mode"] == "queue":
                            _checked(offer, data.get("change"))
                        secret = team.issue_ci(db, ref, case, queue=data["mode"] == "queue")
                        from redrag.service.suite_ci import secret_view

                        return secret_view(user, project, name, secret, ingress.origin, data["mode"])
        return RedirectResponse(url, status_code=303)

    @router.post("/approve")
    @router.post("/retire")
    @router.post("/queue")
    @router.post("/cancel")
    @router.post("/schedule")
    @router.post("/ci")
    async def submit(request: Request, project: str, user: str = Depends(require_user)):
        action = request.url.path.rsplit("/", 1)[-1]
        expected = {
            "cancel": {"run"},
            "approve": {"name", "expected", "independent"},
            "retire": {"name", "expected", "confirm"},
            "queue": {"name", "prior", "expected"},
            "schedule": {"name", "expected", "minutes"},
            "ci": {"name", "expected", "mode"},
        }[action]
        optional = {f"p{i}_{j}" for j in range(128) for i in range(2)} if action == "approve" else {"change"}
        data = await read_form(request, expected, limit=24_000, optional=optional)
        return await run_in_threadpool(change, project, user, action, data)

    app.include_router(router)
    from redrag.service import suite_billing, suite_ci, web_suite_team

    suite_ci.install(app, store)
    web_suite_team.install(app, store, require_user)
    suite_billing.install(app, store, require_user)
