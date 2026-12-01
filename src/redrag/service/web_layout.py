"""Shared HTML layout for the local workspace."""

from html import escape
from importlib.resources import files
from urllib.parse import quote

from fastapi.responses import HTMLResponse


WORKSPACE_CSS = files("redrag.service").joinpath("static", "workspace.css").read_text(encoding="utf-8")

_BRAND = '<a class="brand" href="/"><span class="brand-mark" aria-hidden="true"></span>RedRAG</a>'
_PROJECT_NAV = (
    ("overview", "", "개요"),
    ("connections", "/connections", "앱 연결"),
    ("policies", "/review-policies", "독립 정책"),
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
        f'<title>{escape(title)} · RedRAG</title><link rel="stylesheet" href="/workspace.css"></head>'
        '<body><a class="skip-link" href="#main-content">본문으로 건너뛰기</a>'
        f'{content}</body></html>',
        status_code=status,
    )


def _project_nav(project_id: str | None, section: str) -> str:
    current = ' aria-current="page"' if project_id is None else ""
    links = f'<a class="nav-link" href="/"{current}>모든 프로젝트</a>'
    if project_id is not None:
        root = f"/projects/{quote(project_id, safe='')}"
        items = []
        for key, path, label in _PROJECT_NAV:
            current = ' aria-current="location"' if key == section else ""
            items.append(f'<li><a class="nav-link" href="{root}{path}"{current}>{label}</a></li>')
        links += '<div class="project-nav"><p>현재 프로젝트</p><ul>' + "".join(items) + '</ul></div>'
    return f'<nav class="workspace-nav" aria-label="워크스페이스 메뉴"><div class="nav-inner">{links}</div></nav>'


def page(
    title: str,
    body: str,
    *,
    user: str | None = None,
    status: int = 200,
    project_id: str | None = None,
    section: str = "overview",
    description: str = "",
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
        '<div class="workspace-bar"><span class="workspace-label">개발자 워크스페이스</span>'
        f'<div class="workspace-user"><span class="user-name">{escape(user)}</span>'
        '<form action="/logout" method="post"><button type="submit">로그아웃</button></form></div></div>'
        f'{_project_nav(project_id, section)}{main}</div>',
        status=status,
    )


def login_page(error: bool = False) -> HTMLResponse:
    alert = '<p class="error" role="alert">사용자 이름과 비밀번호를 확인하세요.</p>' if error else ""
    return _document(
        "로그인",
        f'<header class="guest-bar">{_BRAND}<span class="workspace-label">개발자 워크스페이스</span></header>'
        '<main class="login-layout" id="main-content" tabindex="-1">'
        '<div class="login-intro">'
        '<p class="login-title">RAG 문서 <br>정책 검증</p>'
        '<p class="login-description">테스트 계정으로 챗봇을 검사하고, 어떤 문서가 사용됐는지 증거를 확인하세요.</p>'
        '<figure class="boundary-map"><figcaption>검증 흐름</figcaption>'
        '<ol class="boundary-steps">'
        '<li><span>테스트 계정</span><small>실제 요청</small></li>'
        '<li><span>문서 사용</span><small>독립 정책 대조</small></li>'
        '<li><span>증거 확인</span><small>수정과 재검사</small></li>'
        '</ol></figure></div>'
        '<section class="login-panel" aria-labelledby="login-title">'
        f'<h1 id="login-title">로그인</h1>{alert}'
        '<form action="/login" method="post">'
        '<label>사용자 이름<input name="username" autocomplete="username" maxlength="64" required></label>'
        '<label>비밀번호<input name="password" type="password" autocomplete="current-password" required></label>'
        '<button class="button-primary" type="submit">로그인</button></form></section></main>',
        status=401 if error else 200,
    )


def policy_badge(value: str | None) -> str:
    label = str(value) if value is not None else "—"
    tone = _POLICY_BADGES.get(label, "pending")
    return f'<span class="policy-badge policy-{tone}">{escape(label)}</span>'
