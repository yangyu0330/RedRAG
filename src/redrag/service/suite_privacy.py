"""Self-service erasure for the linked HTTPS site. No deletion via an SDK or CI token."""

from __future__ import annotations

import hmac
import re
from html import escape

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from psycopg import errors
from starlette.concurrency import run_in_threadpool

from redrag.service.store import StoreError, _token_hash
from redrag.service.web_forms import read_form
from redrag.service.web_layout import page
from redrag.service.web_store import _password, _password_hash


def _delete_project(db, owner, project):
    # Serialize with device claims, queued work, state changes, shares and billing.
    row = db.execute(
        "SELECT 1 FROM redrag.web_projects WHERE username=%s AND project_id=%s FOR UPDATE",
        (owner, project),
    ).fetchone()
    if not row:
        raise StoreError("not_found")
    if db.execute(
        "SELECT 1 FROM redrag.suite_runs WHERE project_id=%s AND status IN ('running','blocked')",
        (project,),
    ).fetchone():
        raise StoreError("state_restore_required")
    if db.execute(
        """SELECT 1 FROM redrag.suite_orders WHERE project_id=%s AND mode='transfer'
        AND status IN ('pending','paid','refunded')""",
        (project,),
    ).fetchone():
        return "payment"
    # Legacy targets, archives and API credentials use restrictive foreign keys.
    # Refuse to remove these projects, including when a racing insert wins.
    db.execute("DELETE FROM redrag.web_projects WHERE project_id=%s", (project,))
    db.execute("DELETE FROM redrag.projects WHERE project_id=%s", (project,))
    return "removed"


def erase(store, user, cookie, password, project=None):
    try:
        secret = _password(password)
        token = _token_hash(cookie)
    except StoreError:
        return "credentials"
    with store._connect() as db:
        record = db.execute(
            "SELECT password_salt,password_hash FROM redrag.web_users WHERE username=%s", (user,)
        ).fetchone()
    if not record or not hmac.compare_digest(
        _password_hash(secret, record["password_salt"]), record["password_hash"]
    ):
        return "credentials"
    try:
        with store._connect() as db:
            # Re-read the account and the exact session after password verification.
            current = db.execute(
                "SELECT password_salt,password_hash FROM redrag.web_users WHERE username=%s FOR UPDATE",
                (user,),
            ).fetchone()
            if (
                current != record
                or not db.execute(
                    """SELECT 1 FROM redrag.web_sessions
                   WHERE username=%s AND token_hash=%s AND expires_at>clock_timestamp() FOR UPDATE""",
                    (user, token),
                ).fetchone()
            ):
                return "credentials"
            if project is not None:
                return _delete_project(db, user, project)
            if db.execute("SELECT 1 FROM redrag.web_projects WHERE username=%s", (user,)).fetchone():
                return "projects"
            db.execute("DELETE FROM redrag.suite_invites WHERE recipient=%s", (user,))
            db.execute("DELETE FROM redrag.web_users WHERE username=%s", (user,))
            return "removed"
    except errors.ForeignKeyViolation:
        return "other_data"


def _form(project, label):
    code = escape(project[:8] if project else label)
    kind = "프로젝트" if project else "내 계정"
    return f"""<details class="panel"><summary>{kind} 삭제 · {escape(label)} {escape(project[:8])}</summary>
      <p>삭제한 내용은 이 화면에서 복구할 수 없습니다. 확인을 위해 <code>{code}</code>을 입력하세요.</p>
      <form action="/account/erase" method="post">
        <input type="hidden" name="project" value="{escape(project)}">
        <label>확인 문구<input name="confirmation" autocomplete="off" required></label>
        <label>현재 비밀번호<input type="password" name="password" autocomplete="current-password" required></label>
        <label><input type="checkbox" name="erase" value="yes" required> 삭제 범위를 확인했습니다.</label>
        <button>{kind} 영구 삭제</button>
      </form></details>"""


def install(app, store, workspace, require_user, cookie_name, public_login):
    @app.get("/account/data")
    def data(user: str = Depends(require_user)):
        projects = workspace.projects(user)
        forms = "".join(_form(row["project_id"], row["display_name"]) for row in projects)
        closure = (
            _form("", user) if not projects else "<p>소유한 프로젝트를 정리한 뒤 탈퇴할 수 있습니다.</p>"
        )
        return page(
            "내 데이터 관리",
            f"""<div class="stack"><section class="panel"><h2>프로젝트 정리</h2>
            <p>소유한 프로젝트 하나의 기기, 문서 목록, 정책, 실행 결과, 초대와 공유, 예약, CI 키,
            시험 주문과 사용량, 지원 기록을 함께 삭제합니다. 팀원도 해당 프로젝트에 접근할 수 없게 됩니다.
            진행 또는 복구 중인 검사, 실제 입금 기록과 이전 방식의 자료는 먼저 확인해야 합니다.</p>
            <p>챗봇 원본, 기기 파일, 다운로드와 별도 백업은 남습니다.
            <a href="/privacy">전송 및 보관 안내</a>를 확인하세요.</p></section>{forms}
            <section class="panel"><h2>회원 탈퇴</h2>
            <p>탈퇴하면 로그인, 복구 코드, 다른 팀의 멤버십, 받은 초대와 보고서 접근 권한이 사라집니다.
            다른 소유자의 프로젝트는 유지됩니다.</p>{closure}</section>
            <a href="/">프로젝트로 돌아가기</a></div>""",
            user=user,
            linked=True,
            section="account",
        )

    def submit(user, cookie, fields):
        project = fields["project"]
        if (
            (project and not re.fullmatch("[a-f0-9]{32}", project))
            or fields["erase"] != "yes"
            or (fields["confirmation"] != (project[:8] if project else user))
        ):
            raise StoreError("invalid_form")
        with public_login.enrollment(user) as delay:
            if delay:
                response = page("요청 한도", "<p>잠시 뒤 다시 시도하세요.</p>", status=429)
                response.headers["Retry-After"] = str(delay)
                return response
            result = erase(store, user, cookie, fields["password"], project or None)
        if result != "removed":
            feedback = {
                "credentials": "현재 비밀번호와 로그인 상태를 확인하세요.",
                "projects": "소유한 프로젝트가 남아 있습니다.",
                "payment": "실제 이체 주문 확인과 보관이 필요합니다. 사용량과 지원에서 문의하세요.",
                "other_data": "이전 연결의 자료가 있어 삭제를 중지했습니다. 운영자에게 문의하세요.",
            }
            return page(
                "삭제 보류",
                f'<p>{feedback[result]}</p><a href="/account/data">내 데이터로 돌아가기</a>',
                status=403 if result == "credentials" else 409,
                user=user,
                linked=True,
                section="account",
            )
        if project:
            return RedirectResponse("/account/data", status_code=303)
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(cookie_name, httponly=True, secure=True, samesite="strict", path="/")
        return response

    @app.post("/account/erase")
    async def remove(request: Request, user: str = Depends(require_user)):
        form = await read_form(request, {"project", "confirmation", "password", "erase"})
        return await run_in_threadpool(submit, user, request.cookies.get(cookie_name), form)
