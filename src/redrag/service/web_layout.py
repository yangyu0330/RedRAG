"""Shared HTML layout for SDK and legacy workspaces."""

from html import escape
from importlib.resources import files
from urllib.parse import quote

from fastapi.responses import HTMLResponse


WORKSPACE_CSS = files("redrag.service").joinpath("static", "workspace.css").read_text(encoding="utf-8")

WORKSPACE_JS = files("redrag.service").joinpath("static", "workspace.js").read_text(encoding="utf-8")

_BRAND = '<a class="brand" href="/"><span class="brand-mark" aria-hidden="true"></span>RedRAG</a>'
_PROJECT_NAV = (
    ("overview", "", "개요"),
    ("connections", "/connections", "앱과 계정"),
    ("policies", "/review-policies", "문서 권한"),
    ("runs", "#runs", "실행 기록"),
    ("recovery", "/state-operations", "상태 변경·복구"),
    ("history", "/history", "과거 기록"),
)
_POLICY_BADGES = {
    "PASS": "pass",
    "FAIL": "fail",
    "INCONCLUSIVE": "unknown",
    "NOT_EXECUTED": "pending",
}


def _document(title: str, content: str, *, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{escape(title)} · RedRAG</title><link rel="stylesheet" href="/workspace.css"><script defer src="/workspace.js"></script></head>'
        '<body><a class="skip-link" href="#main-content">본문으로 건너뛰기</a>'
        f'{content}</body></html>',
        status_code=status,
    )


def _project_nav(project_id: str | None, section: str, linked: bool = False, role: str = "owner") -> str:
    def account_link(key, location, label):
        current = ' aria-current="page"' if project_id is None and section == key else ""
        return f'<a class="nav-link" href="{location}"{current}>{label}</a>'
    links = account_link("overview", "/", "모든 프로젝트")
    if linked:
        links += account_link("shared", "/shared", "초대와 공유")
        links += account_link("account", "/account/data", "내 데이터")
    toggle = ""
    if project_id is not None:
        selected_label = "개요"
        root = f"/projects/{quote(project_id, safe='')}"
        items = []
        navigation = (("start", "/start", "내 앱 검사"), ("suite", "/suite", "정책 검사 · F1–F6"),
                      ("team", "/suite/team", "팀과 알림"), ("usage", "/suite/usage", "사용량과 지원")
                      ) if linked else _PROJECT_NAV
        for key, path, label in navigation:
            if linked and role != "owner" and key in ("start","usage"):
                continue
            if key == section:
                selected_label = label
            current = ' aria-current="location"' if key == section else ""
            items.append(f'<li><a class="nav-link" href="{root}{path}"{current}>{label}</a></li>')
        toggle = ('<button class="nav-toggle" type="button" hidden aria-expanded="false" aria-controls="project-links">'
                  f'<span>프로젝트 메뉴</span><span>{selected_label}</span></button>')
        links += '<div class="project-nav"><p>현재 프로젝트</p><ul>' + "".join(items) + '</ul></div>'
    return f'<nav class="workspace-nav" aria-label="워크스페이스 메뉴">{toggle}<div id="project-links" class="nav-inner">{links}</div></nav>'


def page(
    title: str,
    body: str,
    *,
    user: str | None = None,
    status: int = 200,
    project_id: str | None = None,
    section: str = "overview",
    description: str = "",
    linked: bool = False,
    role: str = "owner",
) -> HTMLResponse:
    intro = f'<p class="page-description">{escape(description)}</p>' if description else ""
    main = (
        '<main class="workspace-main" id="main-content" tabindex="-1">'
        f'<header class="page-heading"><h1>{escape(title)}</h1>{intro}</header>'
        f'<div class="page-content">{body}</div></main>'
    )
    if user is None:
        return _document(title, f'<header class="guest-bar">{_BRAND}</header>{main}', status=status)

    return _document(
        title,
        '<div class="app-shell">'
        f'<header class="brand-bar">{_BRAND}</header>'
        '<div class="workspace-bar"><a class="help-link" href="/guide">사용 가이드</a>'
        f'<div class="workspace-user"><span class="user-name">{escape(user)}</span>'
        '<form action="/logout" method="post"><button type="submit">로그아웃</button></form></div></div>'
        f'{_project_nav(project_id, section, linked, role)}{main}</div>',
        status=status,
    )


def _example() -> str:
    return """
    <section class="example" aria-label="가상 검사 예시">
      <div class="sample-bar"><strong>급여 명세서</strong><span>가상 예시</span></div>
      <p>일반 직원이 동료의 급여를 물었습니다.</p>
      <div class="sample-toggle" hidden role="group" aria-label="수정 전후 보기">
        <button type="button" aria-pressed="true" data-example="before">수정 전</button>
        <button type="button" aria-pressed="false" data-example="after">수정 후</button>
      </div>
      <div aria-live="polite">
        <div class="trace">
          <div><small>문서 사용 권한</small><strong>금지</strong></div>
          <div><small>AI에 문서 전달</small><strong data-transmission>전달됨</strong></div>
          <div><small>챗봇 답변</small><strong>답변 거절</strong></div>
        </div>
        <div class="example-result" data-outcome>정책 위반 · 답변을 거절했지만 AI가 이미 문서를 받았습니다.</div>
      </div>
    </section>"""


def guide_page() -> HTMLResponse:
    start = '<h2>내 앱으로 시작하려면</h2>'
    return _document(
        "사용 가이드",
        f'<header class="guest-bar">{_BRAND}<a class="help-link" href="/">프로젝트로 이동 →</a></header>'
        '<main id="main-content" class="guide" tabindex="-1"><p class="eyebrow">사용 가이드</p>'
        '<h1>내 챗봇의 문서 권한 검사하기</h1>'
        '<p>RedRAG는 검색한 문서로 답하는 챗봇(RAG)을 만든 개발자를 위한 도구입니다. '
        '계정별로 정한 문서 권한을 실제 요청의 사용 기록과 비교합니다.</p>'
        + _example() + start +
        '<ol class="steps">'
        '<li><b>앱 등록</b>질문을 받는 주소와 로그인한 사용자를 알려 주는 주소를 준비하세요. '
        '공개 HTTPS 앱은 서버 제어 확인도 필요합니다.</li>'
        '<li><b>문서 권한 설정</b>앱과 별도로 정한 기준에 따라 어떤 계정이 어떤 버전의 문서를 사용할 수 있는지 선택하세요.</li>'
        '<li><b>테스트 계정 확인</b>정책에 등록한 계정을 선택하고 실제 앱의 신분과 일치하는지 확인하세요.</li>'
        '<li><b>출처 연결과 검사</b>앱 연동 담당자에게 문서 출처 파일과 요청 지문을 받고, 운영자에게 관측 키 등록을 요청하세요. '
        '검사 범위를 정한 뒤 실제 요청에서 수집한 증거를 확인합니다.</li>'
        '<li><b>수정 후 재검사</b>위반이 발생한 문서와 단계를 찾고, 앱을 수정한 뒤 같은 조건으로 비교하세요. '
        '근거가 부족하면 판정을 보류합니다.</li></ol>'
        '<a class="button button-primary" href="/">프로젝트로 이동 →</a></main>',
    )


def login_page(error: bool = False, *, linked=False) -> HTMLResponse:
    alert = '<p class="error" role="alert">사용자 이름과 비밀번호를 확인하세요.</p>' if error else ""
    focus = " autofocus" if error else ""
    signup = ('<a class="button button-primary" href="/signup">내 챗봇 연결하기 · 가입</a>'
              '<p class="muted">Python 3.12 · 개발 환경에서 기존 테스트 실행</p>'
              '<a class="help-link" href="/guide">지원 환경과 준비물 보기</a>') if linked else ""
    recovery = '<a class="help-link" href="/recover">계정 복구</a>' if linked else ""
    headline = ("내 챗봇이 답변할 때<br>어떤 문서를 썼을까요?" if linked else
                "답변은 거절했는데,<br>문서는 이미 읽었을까요?")
    description = ("같은 질문으로 계정별 권한과 구판 사용을 확인하세요. 앱을 수정한 뒤 이전 결과와 비교할 수 있습니다."
                   if linked else "내 챗봇이 사용자의 권한을 지켰는지, AI에 전달된 문서와 실제 사용 기록으로 확인하세요.")
    return _document(
        "로그인",
        f'<header class="guest-bar">{_BRAND}<div class="guest-actions"><a class="help-link" href="/guide">사용 가이드 →</a>'
        '<a class="button jump-login" href="#login-title">로그인</a></div></header>'
        '<main class="login-layout" id="main-content" tabindex="-1">'
        '<div class="login-intro"><p class="eyebrow">RAG 챗봇 · 문서 권한 검사</p>'
        f'<h1 class="login-title">{headline}</h1>'
        f'<p class="login-description">{description}</p>'
        f'{signup}{_example()}</div>'
        '<section class="login-panel" aria-labelledby="login-title">'
        f'<h2 id="login-title" tabindex="-1">로그인</h2><p>내 챗봇을 연결하고 검사 기록을 관리하세요.</p>{alert}'
        '<form action="/login" method="post">'
        f'<label>사용자 이름<input name="username" autocomplete="username" maxlength="64" required{focus}></label>'
        '<label>비밀번호<input name="password" type="password" autocomplete="current-password" required></label>'
        '<button class="button-primary" type="submit">로그인</button></form>'
        f'{recovery}<a class="help-link" href="/guide">처음이라면 준비물 확인하기 →</a></section></main>',
        status=401 if error else 200,
    )


def policy_badge(value: str | None) -> str:
    label = str(value) if value is not None else "—"
    tone = _POLICY_BADGES.get(label, "pending")
    return f'<span class="policy-badge policy-{tone}">{escape(label)}</span>'
