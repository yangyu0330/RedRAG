"""Team membership, in-product notifications, usage and the operator help desk."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from redrag.sdk.suite_inventory import require
from redrag.service import suite_team as team
from redrag.service.guided_setup_views import when
from redrag.service.web_forms import read_form
from redrag.service.web_runs import show, table
from redrag.service.web_suite_views import action, root, select, view

ROLES = {"viewer": "조회자", "operator": "실행 담당자"}
MESSAGES = {
    "PASS": "등록 범위 충족",
    "FAIL": "위반 발견",
    "INCONCLUSIVE": "근거 확인 필요",
    "recovered": "변경 복구 확인",
    "locked": "변경 복구 필요",
    "skipped": "대기·진행 중인 검사로 예약 건너뜀",
    "answered": "지원 답변 도착",
    "expired": "앱 실행 대기 만료",
    "billing": "요금제 상태 변경",
}
REASONS = {"setup": "설정 도움", "failure": "실행 오류", "question": "이용 문의", "request": "처리 요청"}
STATES = {"open": "접수", "answered": "답변 도착", "closed": "종료"}


def _members(db, project):
    base = root(project)
    people = db.execute(
        """
        SELECT username,role,joined AS at,'member' AS kind FROM redrag.suite_members WHERE project_id=%s
        UNION ALL SELECT recipient,role,expires,'invite' FROM redrag.suite_invites
        WHERE project_id=%s AND expires>clock_timestamp() ORDER BY at
    """,
        (project, project),
    ).fetchall()
    shares = db.execute(
        """
        SELECT * FROM redrag.suite_shares WHERE project_id=%s AND expires>clock_timestamp() ORDER BY expires
    """,
        (project,),
    ).fetchall()
    rows = [
        [
            show(r["username"]),
            ROLES[r["role"]],
            ("가입 " if r["kind"] == "member" else "초대 만료 ") + when(r["at"]),
            action(base + "/remove", "모든 접근 철회", recipient=r["username"]),
        ]
        for r in people
    ]
    links = [
        [
            show(r["recipient"]),
            f'<a href="{base}/runs/{r["run_id"]}">{r["run_id"][:10]}</a>',
            when(r["expires"]),
            action(base + "/unshare", "공유 해제", recipient=r["recipient"], run=r["run_id"]),
        ]
        for r in shares
    ]
    return f"""<section class="panel"><h2>팀원 초대</h2>
        <p>조회자는 정책과 검사 결과를 볼 수 있습니다. 실행 담당자는 승인된 검사의 실행 요청과 대기 취소도 할 수 있습니다.
        기기, 정책 변경, 요금제와 공유는 소유자만 관리합니다.</p>
        <form method="post" action="{base}/invite">
        <label>가입자 이름<input name="recipient" required maxlength="64"></label>
        <label>접근 권한{select("role", ROLES, "viewer")}</label><button>일회용 초대 코드 만들기</button></form>
        {table(["계정", "권한", "시각", "관리"], rows) if rows else ""}
        <h3>공유한 보고서</h3>
        {table(["계정", "보고서", "만료", "관리"], links) if links else "<p>공유한 검사 결과가 없습니다.</p>"}
        </section>"""


def _usage(db, project):
    data = team.usage(db, project)
    base = root(project)
    rows = db.execute(
        """
        SELECT ticket_id,topic,code,status,reply,updated_at FROM redrag.suite_tickets
        WHERE project_id=%s ORDER BY updated_at DESC LIMIT 30
    """,
        (project,),
    ).fetchall()
    tickets = [
        [
            f"{team.TOPICS[r['topic']]} · {REASONS[r['code']]}<br>{when(r['updated_at'])}",
            STATES[r["status"]],
            show(r["reply"]),
            action(base + "/close", "종료", ticket=r["ticket_id"]) if r["status"] != "closed" else "—",
        ]
        for r in rows
    ]
    price = data["price"] if data["price"] is not None else ""
    limit = data["call_limit"] or ""
    terms = "팀" if data["paid"] else "기본"
    cost = f"{data['cost']:,.2f}원" if data["tokens"] and not data["unpriced"] else "단가 또는 토큰 정보 부족"
    return f"""<section class="panel"><h2>이번 달 정책 검사 · {terms}</h2>
      <p>UTC 기준 매월 1일에 새로 집계합니다. 앱이 수락한 확장 검사만 집계합니다. 기본 연결의 검사와 외부 사용료는 별도입니다.</p>
      <div class="suite-stats">
       <div>수락한 실행<strong>{data["runs"]:,} / {data["limit"]:,}건</strong></div>
       <div>확인된 호출 시도<strong>{data["calls"]:,}회</strong></div>
       <div>확인된 토큰<strong>{data["tokens"]:,}개</strong></div>
       <div>모델 비용 추정<strong>{cost}</strong></div></div>
      <p>미완료·근거 부족 {data["pending"]}건은 최대 호출 수로 예약합니다. 예약 포함 {data["charged"]:,}회,
      토큰 미확인 {data["unknown"]}회, 단가 미설정 {data["unpriced"]}건입니다.</p>
      <form method="post" action="{base}/limits"><label>월 호출 상한 · 빈칸이면 별도 제한 없음
      <input type="number" min="1" max="1000000" name="limit" value="{limit}"></label>
      <label>새 실행의 모델 토큰 1,000개당 예상 비용 · 원
      <input type="number" min="0" max="10000000" name="price" value="{price}"></label>
      <button>예산 설정 저장</button></form><a href="{base}/billing">요금제와 결제 내역</a></section>
      <section class="panel"><h2>지원 요청</h2>
      <p>접수하면 운영자가 이 화면에 답변을 남깁니다. 원문·계정 정보·인증키는 제출하지 마세요.</p>
      <form method="post" action="{base}/support"><label>분야{select("topic", team.TOPICS)}</label>
      <label>필요한 지원{select("code", REASONS)}</label><button>요청 접수</button></form>
      {table(["문의", "상태", "답변", "관리"], tickets) if tickets else ""}
      <a href="/privacy">데이터 전송과 삭제 안내</a></section>"""


def install(app, store, require_user):
    router = APIRouter(prefix="/projects/{project}/suite")

    @app.get("/shared")
    def shared(user: str = Depends(require_user)):
        with store._connect() as db:
            memberships = db.execute(
                """
                SELECT project_id, display_name, role FROM redrag.suite_members m JOIN redrag.web_projects p USING(project_id)
                WHERE m.username=%s ORDER BY joined DESC
            """,
                (user,),
            ).fetchall()
            shares = db.execute(
                """
                SELECT s.project_id, s.run_id, r.name, s.expires FROM redrag.suite_shares s
                JOIN redrag.suite_runs r USING(project_id,run_id)
                WHERE recipient=%s AND expires>clock_timestamp() AND r.created_at>clock_timestamp()-interval '30 days'
                ORDER BY expires DESC
            """,
                (user,),
            ).fetchall()
        rows = [
            [f'<a href="{root(r["project_id"])}">{show(r["display_name"])}</a>', ROLES[r["role"]]]
            for r in memberships
        ]
        links = [
            [
                f'<a href="{root(r["project_id"])}/runs/{r["run_id"]}">{show(r["name"])}</a>',
                when(r["expires"]),
            ]
            for r in shares
        ]
        return view(
            user,
            None,
            "초대와 공유",
            f"""<section class="panel"><h2>팀에 참여하기</h2>
           <form method="post"><label>초대 코드<input type="password" autocomplete="off" name="code" required></label>
           <button>초대 수락</button></form>{table(["팀 프로젝트", "권한"], rows) if rows else ""}</section>
           <section class="panel"><h2>나에게 공유된 결과</h2>
           {table(["검사", "만료 시각"], links) if links else "<p>공유된 보고서가 없습니다.</p>"}</section>""",
        )

    @app.post("/shared")
    async def join(request: Request, user: str = Depends(require_user)):
        form = await read_form(request, {"code"})
        project = await run_in_threadpool(team.accept, store, user, form["code"])
        return RedirectResponse(root(project), status_code=303)

    @router.get("/team")
    def members(project: str, user: str = Depends(require_user)):
        base = root(project)
        with team.access(store, user, project) as (db, access):
            member_panel = _members(db, project) if access.role == "owner" else ""
            alerts = db.execute(
                """
                SELECT a.*,a.alert_id>coalesce(s.latest,0) AS unread FROM redrag.suite_alerts a
                LEFT JOIN redrag.suite_seen s ON a.project_id=s.project_id AND s.username=%s
                WHERE a.project_id=%s ORDER BY a.alert_id DESC LIMIT 50
            """,
                (user, project),
            ).fetchall()
        rows = [
            [
                when(a["created_at"]),
                ("새 알림 · " if a["unread"] else "") + MESSAGES[a["kind"]],
                f'<a href="{base}/runs/{a["run_id"]}">검사 보기</a>' if a["run_id"] else "—",
            ]
            for a in alerts
        ]
        body = '<section class="panel"><h2>프로젝트 알림</h2>'
        body += (
            table(["시각", "내용", "기록"], rows)
            + action(base + "/seen", "모두 읽음", latest=alerts[0]["alert_id"])
            if rows
            else "<p>아직 알림이 없습니다.</p>"
        )
        return view(user, project, "팀과 알림", body + "</section>" + member_panel, "team", role=access.role)

    @router.get("/usage")
    def usage(project: str, user: str = Depends(require_user)):
        with team.access(store, user, project, "owner") as (db, _):
            return view(user, project, "사용량과 지원", _usage(db, project), "usage")

    def change(project, user, name, data):
        base = root(project)
        with team.access(store, user, project, "viewer" if name == "seen" else "owner") as (db, _):
            if name == "invite":
                code = team.invite(db, project, user, data["recipient"], data["role"])
                return view(
                    user,
                    project,
                    "초대 코드",
                    f"""<section class="panel">
                    <p>지정된 계정만 24시간 안에 한 번 사용할 수 있습니다. 받는 사람이 로그인한 뒤 초대와 공유에서 입력합니다.</p>
                    <code>{code}</code><p>전달 메시지는 자동 발송하지 않습니다.</p><a href="{base}/team">팀으로 돌아가기</a>
                    </section>""",
                    "team",
                )
            if name == "remove":
                team.remove(db, project, data["recipient"])
            elif name in ("share", "unshare"):
                team.share(db, project, data["run"], data["recipient"], delete=name == "unshare")
            elif name == "seen":
                require(data["latest"].isascii() and data["latest"].isdigit() and len(data["latest"]) <= 18)
                db.execute(
                    """
                    INSERT INTO redrag.suite_seen SELECT project_id,%s,alert_id FROM redrag.suite_alerts
                    WHERE project_id=%s AND alert_id=%s ON CONFLICT(project_id,username)
                    DO UPDATE SET latest=greatest(excluded.latest,redrag.suite_seen.latest)
                """,
                    (user, project, int(data["latest"])),
                )
            elif name == "support":
                team.support(db, project, data["topic"], data["code"])
            elif name == "close":
                db.execute(
                    """
                    UPDATE redrag.suite_tickets SET status='closed',updated_at=clock_timestamp()
                    WHERE project_id=%s AND ticket_id=%s
                """,
                    (project, data["ticket"]),
                )
            elif name == "limits":

                def number(key, low, high):
                    v = data[key]
                    if v == "":
                        return None
                    require(v.isascii() and v.isdigit() and len(v) <= 8 and low <= int(v) <= high)
                    return int(v)

                db.execute(
                    """
                    INSERT INTO redrag.suite_config(project_id,cost_per_thousand,call_limit) VALUES (%s,%s,%s)
                    ON CONFLICT(project_id) DO UPDATE SET cost_per_thousand=excluded.cost_per_thousand,
                       call_limit=excluded.call_limit
                """,
                    (project, number("price", 0, 10000000), number("limit", 1, 1000000)),
                )
        section = "/usage" if name in ("limits", "support", "close") else "/team"
        return RedirectResponse(base + section, status_code=303)

    @router.post("/invite")
    @router.post("/remove")
    @router.post("/share")
    @router.post("/unshare")
    @router.post("/seen")
    @router.post("/limits")
    @router.post("/support")
    @router.post("/close")
    async def submit(request: Request, project: str, user: str = Depends(require_user)):
        name = request.url.path.split("/")[-1]
        fields = {
            "invite": "recipient role",
            "remove": "recipient",
            "share": "run recipient",
            "unshare": "run recipient",
            "seen": "latest",
            "limits": "limit price",
            "support": "topic code",
            "close": "ticket",
        }
        data = await read_form(request, set(fields[name].split()))
        return await run_in_threadpool(change, project, user, name, data)

    app.include_router(router)
