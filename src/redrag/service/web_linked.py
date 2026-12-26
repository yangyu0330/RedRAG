"""Explicitly enabled HTTPS developer onboarding. No direct access to local SDK ledgers."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from html import escape
from io import BytesIO
from importlib.resources import files
import json
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from redrag.service.guided_store import GuidedStore
from redrag.service.store import StoreError
from redrag.service.web_forms import read_form
from redrag.service.web_layout import page
from redrag.service.web_store import SESSION_SECONDS


@dataclass(frozen=True)
class SetupBundle:
    wheel: Path
    certificate: str | None = None

    def __post_init__(self):
        if (not self.wheel.is_file() or not re.fullmatch(r"redrag-[0-9a-z.]+(?:\+sdk\.[a-f0-9]{16})?-py3-none-any\.whl", self.wheel.name)
                or not 0 < self.wheel.stat().st_size <= 16 * 1024 * 1024
                or self.certificate is not None and (not self.certificate.startswith("-----BEGIN CERTIFICATE-----")
                                                       or "PRIVATE" in self.certificate)):
            raise ValueError("invalid_sdk_bundle")

    @property
    def command(self):
        return f'python -m pip install "./{self.wheel.name}[linked]"'

    def archive(self, origin, project):
        if not re.fullmatch("[0-9a-f]{32}", project):
            raise StoreError("invalid_configuration")
        data = BytesIO()
        if self.certificate is None:
            from redrag.service.ingress import WebIngress
            config = dict(version="redrag-https-1", project=project, origin=WebIngress(origin).origin)
        else:
            if (not re.fullmatch(r"https://127\.0\.0\.1:[1-9][0-9]{3,4}", origin)
                    or not 1024 <= int(origin.rsplit(":", 1)[-1]) <= 65535):
                raise StoreError("invalid_configuration")
            config = dict(version="redrag-loopback-1", project=project, origin=origin, ca=self.certificate)
        with ZipFile(data, "w", compression=ZIP_DEFLATED) as archive:
            settings = json.dumps(config).encode()
            wheel = self.wheel.read_bytes()
            launcher = files("redrag.service").joinpath("setup_zip.py").read_text("utf8")
            launcher = (launcher.replace("REDRAG_WHEEL_FILENAME", self.wheel.name)
                        .replace("REDRAG_WHEEL_CHECKSUM", sha256(wheel).hexdigest())
                        .replace("REDRAG_CONFIG_CHECKSUM", sha256(settings).hexdigest()))
            archive.writestr("__main__.py", launcher)
            archive.writestr("redrag-project.json", settings)
            archive.writestr(self.wheel.name, wheel)
            template = files("redrag.sdk").joinpath("linked_template.py").read_text("utf8")
            archive.writestr("redrag_integration.py", template.replace("PROJECT_ID_PLACEHOLDER", project))
            archive.writestr("README.txt", "신뢰하는 프로젝트에서 받은 ZIP만 사용하세요.\n"
                             + f"앱 폴더에서 Python 3.12 가상환경으로 python redrag-{project[:8]}-setup.zip myapp:bot을 실행하세요.\n"
                             + "가상환경에 SDK와 의존성을 설치하고 기기를 연결한 뒤 개발자가 지정한 앱을 실행합니다.\n"
                             + f"F1~F6 검사 함수를 준비한 앱은 python redrag-{project[:8]}-setup.zip myapp:checks --suite 로 연결합니다.\n"
                             + "앱의 검사 등록 전에 별칭을 확인하세요. 웹 승인과 실행은 별도입니다.\n"
                             + "수동으로 설치할 때는 압축을 푼 폴더에서 순서대로 실행합니다.\n"
                             + self.command + "\npython -m redrag.sdk connect --no-browser\n"
                             + "사이트에서 연결 번호를 확인한 뒤 승인하세요.\n"
                             + "지원하는 동기 앱은 앱 폴더에서 python -m redrag.sdk watch myapp:bot을 실행하세요.\n"
                             + "myapp:bot을 직접 관리하는 모듈과 앱 객체로 바꾸세요. 모듈 코드를 실행합니다.\n"
                             + "설정 파일이 다른 폴더에 있으면 --settings 뒤에 redrag-project.json 경로를 지정하세요.\n"
                             + "세부 연결은 redrag_integration.py를 열고 기존 테스트 함수와 연결하세요.\n"
                             + "project.preview(**request)로 보내기 전에 별칭과 누락 항목을 확인할 수 있습니다.\n"
                             + "질문이 없다면 preview_app으로 앱과 문서 정보를 검토합니다.\n"
                             + "공유할 값만 남겨 publish_inventory로 보낸 뒤 웹에서 정보를 확인하고 추천 질문을 선택합니다.\n"
                             + "review_questions로 선택 목록을 불러와 문서 버전과 정상 답변을 확인합니다.\n"
                             + "정상 질문을 웹에서 실행하려면 로그인과 예상 답변을 확인한 뒤 wait_for_web을 사용하세요.\n"
                             + "자동 답변 검토는 redrag_integration.py의 approved_review 안내를 읽고 prepare에 review를 전달하세요.\n"
                             + "자동 연결은 웹의 계정 설정 예시를 개인 폴더에 저장한 뒤 --review-file과 경로를 추가하세요.\n"
                             + "OpenAI에 질문·답변·선택 구절을 전송할 때만 --allow-openai-review와 앱 환경의 OPENAI_API_KEY를 사용하세요.\n"
                             + "업무 표의 열이나 승인한 서술형 자료를 한 번 연결할 수 있습니다. 검토용 키와 원문은 웹에 올리지 마세요.\n"
                             + "별도 지정한 보호 문장을 검토할 때만 웹의 계정별 설정 양식을 사용하세요.\n"
                             + "ZIP 또는 watch 명령에 --privacy-file과 파일 경로를 추가합니다. 개인 파일을 공유하지 마세요.\n"
                             + f"{origin}/projects/{project}/start\n")
        return data.getvalue()


def linked_guide():
    return page("내 챗봇 연결 준비", """
        <div class="stack"><section class="panel"><h2>내 앱에서 기존 테스트를 실행할 수 있나요?</h2>
        <p>기본 연결은 Python 3.12, HTTPX의 비스트리밍 응답과 원본 문서를 사용하는 개발용 챗봇부터 지원합니다.
        확인한 조합은 Python 3.12.10, LangChain Core 1.8.1, HTTPX 0.28.1입니다.</p>
        <ul class="sdk-notes"><li>본인이 관리하는 테스트 앱에서 로그인한 사용자를 확인할 수 있어야 합니다.</li>
        <li>문서 ID와 버전이 있는 원본 목록을 준비하세요. 제목과 설명으로 정상 질문을 추천받을 수 있습니다.
        정상 답변의 표식은 질문에 없고 허용 문서 한 버전에만 있어야 합니다.</li>
        <li>계정 비교에는 권한이 다른 두 계정, 버전 비교에는 같은 문서의 서로 다른 두 버전이 필요합니다.</li>
        <li>모델 요청은 system 문맥과 user 질문 한 쌍입니다. 기본 자동 연결에서는 콜백만 있는 앱과 스트리밍 응답을 지원하지 않습니다.</li></ul>
        <p>비동기·스트리밍, 대량 자료, 캐시·권한 회수 검사는 <a href="/suite-guide">정책 검사 연동</a>을 참고하세요.</p>
        <h2>자동 답변 검토</h2>
        <p>고객에게 반환하는 답변을 실제 모델 입력과 별도로 승인한 업무 자료에 각각 대조합니다.
        예를 들어 모델 원답이 맞았는데 앱이 배송비를 변경했다면 최종 답변 가공 단계를 점검할 수 있습니다.</p>
        <p>기기 연결 후 계정 설정에서 검토 양식을 확인하세요. CSV의 열과 문서 그룹별 공유 범위를 한 번 연결하거나
        승인한 서술형 구절을 JSONL로 준비합니다. 각 문장의 정답을 직접 적지 않아도 됩니다.</p>
        <p>서술형은 기기 내 모델 또는 직접 허용한 OpenAI API로 분석합니다. 외부 처리는 질문과 답변,
        선택한 자료 구절을 전송하며 비용이 발생합니다. 이 웹서비스에는 원문과 검토용 키를 보내지 마세요.
        결과는 검토 후보이며 문서 사용 정책의 판정과 분리됩니다.</p>
        <details><summary>가입 전 확인할 전송 범위</summary>
        <p>사이트에는 테스트와 로그인 신분·조직의 별칭, 문서 ID·버전·조각 ID, 질문과 설정·초기 상태의 지문,
        문서 사용 단계와 정상 답변 확인 결과가 전달됩니다. 별칭에는 실명이나 이메일을 쓰지 마세요.</p>
        <p>선택 사항으로 앱 이름·설명, 모델·검색기·프레임워크 별칭과 문서 제목·설명·그룹을 공유할 수 있습니다.
        전송 전에 개발 환경에서 공개할 항목만 남기세요.</p>
        <p>F1·F2에 새 요청을 사용합니다. F3~F6는 앱의 기능 여부와 과거 보고서의 요약을 선택해 공유할 수 있습니다.
        과거 기록은 현재 검사와 별개로 표시합니다.</p>
        <p>질문, 답변, 문서 원문, 앱 소스와 앱의 로그인 정보는 보내지 않습니다.
        개발 환경에서 기존 모델을 호출하므로 평소와 같은 비용이 발생할 수 있습니다.
        검사는 생성 후 30일간 조회하며 프로젝트에서 기기별로 삭제할 수 있습니다.</p></details>
        <details><summary>아직 자동 테스트가 없다면</summary>
        <p>연결 파일의 <code>preview_app</code>으로 앱과 문서 정보를 미리 보세요.
        공유할 항목만 확인한 뒤 사이트에 보내면 문서별로 질문을 추천합니다.
        허용된 문서 한 버전에만 있는 짧은 답변을 고르고 같은 조건에서 반복할 수 있게 준비하세요.</p>
        <p>앱 내부를 연결할 수 없으면 URL이나 과거 기록만으로 권한 확인 이후의 문서 사용을 판정하지 않습니다.</p></details>
        <h2>처음부터 재검사까지</h2>
        <ol class="sdk-notes"><li>사이트 가입 후 프로젝트를 만들고 앱 환경에서 연결 도구를 설치합니다.</li>
        <li>추천 질문을 고르거나 기존 질문을 사용합니다. 준비 기록을 보내고 별도 권한표로 검사 기준을 승인합니다.</li>
        <li>앱에서 승인한 정상 질문을 웹에서 한 건씩 시작하거나 앱에서 같은 테스트를 직접 실행합니다.</li>
        <li>문제가 보이면 사용 단계와 조치를 확인하고 수정 전 기록을 선택합니다.</li>
        <li>앱을 수정하고 새 빌드 버전으로 같은 테스트를 실행해 전후 차이를 봅니다.</li></ol>
        <p>챗봇을 외부에 공개할 필요가 없습니다. 앱에서 SDK가 이 사이트로 연결합니다.
        기기를 승인할 때 터미널의 사이트 주소와 연결 번호를 확인하세요.</p>
        <div class="action-group"><a class="button button-primary" href="/">프로젝트로 이동</a>
        <a href="/signup">처음이라면 가입하기</a></div></section></div>""")


def _registration(recover, error="", *, retry_after=None):
    heading = "계정 복구" if recover else "RedRAG 가입"
    target = "/recover" if recover else "/signup"
    notice = f'<p class="error" role="alert">{escape(error)}</p>' if error else ""
    extra = ('<label>가입할 때 보관한 복구 코드<input name="recovery" type="password" autocomplete="off" required></label>'
             '<p>이전 로그인과 앱 연결을 해제합니다. 진행 중인 검사는 취소되며 기존 결과는 보관됩니다.</p>') if recover else ""
    response = page(heading, f"""<section class="panel linked-entry">
        <p>RedRAG 사이트에서 사용할 계정입니다. 챗봇의 테스트 계정은 앱에서 확인합니다.</p>
        <p><a href="/privacy">전송 자료와 보관·삭제 안내</a></p>
        {notice}<form action="{target}" method="post">
        <label>사용자 이름<input name="username" required autocomplete="username" maxlength="64"
          pattern="[A-Za-z0-9][A-Za-z0-9_.\\-]*" placeholder="영문·숫자로 시작하는 별칭"></label>
        {extra}<label>새 비밀번호<input name="password" type="password" required minlength="12" maxlength="256"
        autocomplete="new-password" placeholder="12자 이상"></label>
        <label>비밀번호 확인<input name="confirm" type="password" required autocomplete="new-password"></label>
        <button class="button-primary">{heading}</button></form>
        <a href="/login">로그인으로 돌아가기</a></section>""", status=429 if retry_after else 400 if error else 200)
    if retry_after:
        response.headers["Retry-After"] = str(retry_after)
    return response


def _json_unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


async def _payload(request):
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise ValueError
    content = bytearray()
    async for block in request.stream():
        if len(content) + len(block) > 262144:
            raise ValueError
        content.extend(block)
    value = json.loads(content, object_pairs_hook=_json_unique)
    if type(value) is not dict:
        raise ValueError
    return value


def _app_request(guided, action, project, token, payload):
    if action.startswith(("suite-", "inventory-")):
        from redrag.service.suite_store import from_device
        return from_device(guided, project, token, action, payload)
    if action == "pair" and set(payload) == {"public_key"}:
        return guided.pair(project, token, payload["public_key"])
    if action == "status" and not payload:
        return {"state": guided.pair_status(project, token)}
    if action == "inventory" and set(payload) == {"inventory"}:
        return guided.publish_inventory(project, token, payload["inventory"])
    if action == "questions" and not payload:
        return guided.selected_questions(project, token)
    if action == "features" and set(payload) == {"declaration"}:
        return guided.declare_features(project, token, payload["declaration"])
    if action == "prior" and set(payload) == {"summary"}:
        return guided.add_prior(project, token, payload["summary"])
    if action == "poll" and set(payload) == {"instance", "offers", "remaining"}:
        return guided.poll(project, token, payload["instance"], payload["offers"], payload["remaining"])
    if action == "offline" and set(payload) == {"instance"}:
        return guided.offline(project, token, payload["instance"])
    if action == "interrupted" and set(payload) == {"ticket"}:
        return guided.interrupted(project, token, payload["ticket"])
    if action == "begin" and set(payload) == {"sample", "ticket"} and type(payload["ticket"]) is dict:
        return guided.begin(project, token, payload["sample"], ticket=payload["ticket"])
    if action == "begin" and set(payload) == {"sample"}:
        return guided.begin(project, token, payload["sample"])
    if action == "finish" and set(payload) == {"case", "account", "request", "packet"}:
        return guided.finish(project, token, payload["case"], payload["account"], payload["request"], payload["packet"])
    if action == "report" and set(payload) == {"run"}:
        return guided.app_report(project, token, payload["run"])
    raise StoreError("invalid_request")


def install_linked(app, store, workspace, require_user, cookie_name, ingress, bundle, public_login):
    from redrag.service.web_guided import install_guided
    guided = GuidedStore(store)
    router = APIRouter()

    @router.get("/signup")
    def signup():
        return _registration(False)

    @router.get("/recover")
    def recovery():
        return _registration(True)

    def enroll(fields, recover, previous):
        with public_login.enrollment(fields["username"]) as retry_after:
            if retry_after:
                message = ("다른 요청을 처리하고 있습니다. 잠시 뒤 다시 시도하세요." if retry_after == 1
                           else "요청 한도에 도달했습니다. 1분 뒤 다시 시도하세요.")
                return _registration(recover, message, retry_after=retry_after)
            if fields["password"] != fields["confirm"] or len(fields["password"]) < 12:
                return _registration(recover, "12자 이상의 비밀번호를 두 칸에 똑같이 입력하세요.")
            try:
                code, token = workspace.enroll_session(fields["username"], fields["password"],
                                                      recovery=fields.get("recovery"), previous=previous)
            except StoreError:
                return _registration(recover, "사용자 이름과 복구 코드를 확인하세요." if recover else
                                     "사용할 수 없는 이름입니다. 영문·숫자로 시작하는 다른 별칭을 입력하세요.")
        response = page("복구 코드를 보관하세요", f"""<section class="panel linked-entry">
            <p>비밀번호를 잊었을 때 한 번 쓸 수 있습니다. 이 화면을 나가면 다시 표시되지 않습니다.</p>
            <details class="linked-backup"><summary>복구 코드 보기 · 화면 공유를 멈춘 뒤 열어 주세요</summary>
            <code class="linked-recovery">{escape(code)}</code>
            <p>개인 암호 관리자에 보관하세요. 챗봇 코드나 공유할 검사 기록에는 넣지 마세요.</p></details>
            <a class="button button-primary" href="/">프로젝트로 이동 →</a></section>""")
        response.set_cookie(cookie_name, token, httponly=True, secure=True, samesite="strict",
                            path="/", max_age=SESSION_SECONDS)
        return response

    @router.post("/signup")
    @router.post("/recover")
    async def register(request: Request):
        recover = request.url.path == "/recover"
        keys = {"username", "password", "confirm"} | ({"recovery"} if recover else set())
        fields = await read_form(request, keys)
        return await run_in_threadpool(enroll, fields, recover, request.cookies.get(cookie_name))

    @router.post("/app-link/{project_id}/{action}")
    async def from_app(request: Request, project_id: str, action: str):
        auth = request.headers.getlist("authorization")
        if request.cookies or len(auth) != 1 or not re.fullmatch("Bearer [a-f0-9]{64}", auth[0]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            data = await _payload(request)
            return await run_in_threadpool(_app_request, guided, action, project_id, auth[0][7:], data)
        except StoreError as exc:
            return JSONResponse({"error": exc.code}, status_code=409)
        except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
            return JSONResponse({"error": "invalid_sample"}, status_code=400)

    app.include_router(router)
    install_guided(app, guided, workspace, require_user, ingress, bundle)
    from redrag.service.web_suites import install_suites
    install_suites(app, store, require_user, ingress)
    from redrag.service import suite_privacy
    suite_privacy.install(app, store, workspace, require_user, cookie_name, public_login)
    return guided
