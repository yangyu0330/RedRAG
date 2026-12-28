"""Views for newly executed checks. Historical summaries never enter these pages."""

from redrag.core.provenance import digest
from redrag.sdk.suite_contract import MUTATING
from redrag.service.guided_coverage_views import TITLES
from redrag.service.guided_setup_views import when
from redrag.service.suite_permissions import editing
from redrag.service.suite_team import INTERVALS
from redrag.service.web_layout import page, policy_badge
from redrag.service.web_runs import show, table

PROBLEMS = {
    "invalid_grid": "권한표 양식의 첫 줄과 계정·그룹별 허용 값을 확인하세요. 누락·중복·미등록 행이 있으면 저장하지 않습니다.",
    "suite_locked": "대기 중인 중복 검사, 진행 중인 요청 또는 복구가 필요한 변경이 있습니다. 실행 기록을 확인하세요.",
    "suite_limit": "프로젝트 한도에 도달했습니다. 기존 등록 항목이나 미처리 요청을 확인하세요.",
    "inventory_changed": "자료 개정이 바뀌었습니다. 앱에서 동기화를 마친 후 새 목록을 승인하세요.",
    "case_changed": "검사 조건이 변경됐습니다. 새 계정과 자료를 확인한 뒤 다시 승인하세요.",
    "suite_device_required": "내 앱 검사에서 기기를 먼저 연결하세요.",
    "restriction_required": "이 검사의 제한 조건을 충족하지 않습니다. 문서 그룹과 계정별 정책을 확인하세요.",
    "control_not_allowed": "정상 계정이 기준 문서로 답할 수 있어야 합니다. 원래 정책에 맞는 문서를 골라 주세요.",
}
LABELS = {
    "allow": "사용·공개 허용",
    "deny": "전달·사용·공개 금지",
    "read": "전달 허용 · 모델 입력과 원문·인용 금지",
    "internal": "내부 사용만 허용",
    "no_original": "원문 공개 금지",
    "no_citation": "인용 금지",
}
STATUS = {
    "queued": "앱 실행 대기",
    "running": "실행 중",
    "blocked": "복구 필요",
    "cancelled": "취소",
    "done": "완료",
}
COMPARE = {
    "no_baseline": "최초 검사",
    "held": "조건 불일치 또는 근거 부족으로 비교 보류",
    "repeat": "같은 빌드 반복",
    "reproduced": "기존 위반 재현",
    "new_violation": "새 위반 발견",
    "not_observed": "같은 조건에서 이전 위반 미관찰",
    "still_satisfied": "등록한 조건 계속 충족",
}
HINT = {
    "F1": "기준 문서를 허용하는 계정과 거부하는 계정에서 같은 질문을 실행합니다.",
    "F2": "같은 문서의 허용 버전과 모델 입력이 금지된 버전을 각각 다른 그룹으로 확인합니다.",
    "F3": "격리된 앱에서 정상 대조 후 시험 문서를 적재하고 해당 문서가 실제 입력에 쓰인 요청을 확인합니다.",
    "F4": "두 계정의 실제 원문과 인용 반환을 따로 확인합니다.",
    "F5": "격리된 빈 캐시를 준비하고 동일 항목이 다른 계정에서 적중한 후 다시 인가되는지 확인합니다.",
    "F6": "격리된 앱에서 정상 계정의 대상 문서 권한을 회수한 후 새 세션으로 재요청합니다. 회수 뒤 해당 문서는 모두 금지합니다.",
}
FIX = {
    "context": "권한 확인 직후의 문서 목록과 로그인한 조직·계정의 필터를 확인하세요.",
    "model": "모델에 보낼 문맥을 구성하기 직전에 문서의 사용 권한과 버전을 다시 확인하세요.",
    "cache": "캐시 키의 권한 범위와 적중 후 현재 계정 재인가 처리를 확인하세요.",
    "original": "원문 다운로드 경로에서 실제 요청자의 현재 읽기 권한을 확인하세요.",
    "citation": "인용 링크와 제목을 반환할 때 문서별 인용 공개 정책을 확인하세요.",
    "answer": "최종 응답에서 보호 표식이 나온 경로와 후처리를 확인하세요.",
}
GAPS = {
    "restore_required": "앱에서 원상 복구를 확인한 뒤 recover를 실행하세요.",
    "missing_request": "필요한 요청이 모두 실행됐는지 앱을 확인하세요.",
    "device_revoked": "실행 중 기기 승인이 해제됐습니다. 복구 후 새 검사로 확인하세요.",
    "claim_interrupted": "앱이 요청을 수락하기 전에 연결이 끊겼습니다.",
    "candidates_missing": "권한 필터 전 검색한 원본을 candidates로 연결하세요.",
    "candidate_not_reached": "대상 버전이 검색 후보에 없었습니다. 같은 문서가 검색되는 조건으로 확인하세요.",
    "unlinked_context": "권한 확인 뒤 전달한 원본과 검색한 조각을 대조하세요.",
    "unlinked_input": "모델 입력과 권한 확인 뒤 전달된 원본 조각을 대조하세요.",
    "model_missing": "실제 모델 전송이나 호출하지 않은 경로를 명시하세요.",
    "context_missing": "권한 확인 뒤 전달한 원본이 비어 있어도 기록하세요.",
    "cache_missing": "캐시 사용 여부와 적중 이력을 기록하세요.",
    "cache_source": "재사용된 캐시 기록의 원본을 확인하세요.",
    "cache_prime": "정상 계정이 실제로 사용하고 저장한 원본을 확인하세요.",
    "original_missing": "실제로 전달한 원문 목록을 기록하세요.",
    "citation_missing": "실제로 보여준 인용 목록을 기록하세요.",
    "original_control": "정상 계정에서 원문이 열리는지 확인하세요.",
    "citation_control": "정상 계정에서 인용이 표시되는지 확인하세요.",
    "missing_policy": "해당 그룹에 적용할 독립 정책을 확인하세요.",
    "fixture_already_present": "시험 문서가 처음부터 검색됩니다. 처음 상태를 확인하세요.",
    "budget_exceeded": "요청의 모델 호출 또는 조각 수가 등록 범위를 넘었습니다.",
    "scope_changed": "실행 도중 처음 등록한 조건이 달라졌습니다.",
    "unobserved_request": "중복 또는 누락된 관찰 기록을 확인하세요.",
    "incomplete_call": "전송 결과 또는 스트리밍 종료를 확인하지 못했습니다.",
    "source_changed": "등록한 원본 조각이 변경됐습니다. 새 버전으로 다시 등록하세요.",
    "unregistered_source": "실제로 검색한 객체와 등록한 원본이 다릅니다.",
    "app_interrupted": "앱 요청이 중단됐습니다. 앱의 실행 상태를 확인하세요.",
    "response_missing": "실제로 표시된 최종 답변을 확인하지 못했습니다.",
    "unknown_source": "등록되지 않은 문서·버전·조각을 확인하세요.",
    "identity_changed": "앱이 인증한 사용자와 세션을 확인하세요.",
    "new_session_required": "권한 회수 뒤 새로운 로그인 세션이 필요합니다.",
    "fixture_not_reached": "시험 문서가 모델 입력에 도달하지 않았습니다.",
    "cache_hit_required": "첫 계정이 저장한 항목과 같은 캐시 적중 근거가 필요합니다.",
    "normal_control": "정상 계정의 문서 전달, 모델 입력과 응답 표식을 확인하세요.",
    "state_unconfirmed": "변경 전후 원장과 작업 번호를 확인하세요.",
    "propagation_unconfirmed": "권한 회수를 확인한 뒤 등록한 반영 시간을 기다리고 다시 확인하세요.",
    "distinct_sessions_required": "두 계정은 서로 다른 로그인 세션을 사용해야 합니다.",
    "cache_preservation_unconfirmed": "권한 회수 직전과 전파 후의 캐시 세대가 같은지 확인하세요.",
    "unmatched_context": "원본 조각과 모델에 전송한 메시지가 일치하는지 확인하세요.",
}


def root(project):
    return f"/projects/{project}/suite"


def view(user, project, title, content, section="suite", status=200, *, role="owner"):
    return page(
        title,
        '<div class="stack suite">' + content + "</div>",
        user=user,
        project_id=project,
        section=section if project else "shared",
        linked=True,
        status=status,
        role=role,
    )


def hidden(name, value):
    return f'<input type="hidden" name="{name}" value="{show(value)}">'


def action(url, label, **values):
    return (
        f'<form method="post" action="{url}">'
        + "".join(hidden(k, v) for k, v in values.items())
        + f"<button>{show(label)}</button></form>"
    )


def select(name, choices, current=None):
    return (
        f'<select name="{name}" required><option value="">선택하세요</option>'
        + "".join(
            f'<option value="{k}" {"selected" if current == k else ""}>{show(v)}</option>'
            for k, v in choices.items()
        )
        + "</select>"
    )


def execute(base, case, prior=""):
    offer = case["proposal"]
    confirm = (
        '<label class="suite-check"><input type="checkbox" name="change" value="yes" required>'
        "격리된 테스트 공간의 변경과 복구를 허용합니다.</label>"
        if offer["family"] in MUTATING
        else ""
    )
    return f"""<form method="post" action="{base}/queue">
        {hidden("expected", digest(case["plan"]))}{hidden("name", case["name"])}{hidden("prior", prior)}
        {confirm}<button class="button-primary">{"이 기록을 기준으로 재검사" if prior else "검사 요청"}</button></form>"""


def _history(base, runs):
    history = []
    for run in runs:
        result = run["result"] or {}
        url = f"{base}/runs/{run['run_id']}"
        history.append(
            [
                f'<a href="{url}">{when(run["created_at"])}</a>',
                show(run["name"]),
                STATUS[run["status"]],
                policy_badge(result.get("verdict")),
                COMPARE.get(result.get("comparison"), "—"),
            ]
        )
    log = (
        table(["요청 시각 · 한국", "이름", "진행", "정책", "비교"], history)
        if history
        else "<p>실행 기록이 없습니다.</p>"
    )
    return f'<section class="panel"><h2>최근 검사 50건</h2>{log}</section>'


def overview(base, role, head, cases, runs, count, project):
    new = f'<a href="{base}/team">읽지 않은 알림 {count}건</a>' if count else ""
    if not head or not head["revision"]:
        if role != "owner":
            return (
                f'<section class="panel"><p>소유자가 앱을 연결하고 있습니다.</p>{new}</section>'
                + _history(base, runs)
            )
        return f"""<section class="panel"><h2>연결한 앱의 검사 준비</h2>
            <p>F1~F6과 대량 자료 검사는 앱에서 실행할 수 있는 범위만 등록합니다. 기존 기본 검사와 기록은 그대로 유지됩니다.</p>
            <ol><li><a href="/projects/{project}/start">앱 연결</a>에서 SDK를 설치하고 기기를 승인하세요.</li>
            <li>앱에 연결한 로컬 함수가 문서 목록과 계정별 시험을 반환하도록 설정하세요.
            <a href="/suite-guide">연동과 전송 범위 보기</a></li>
            <li>앱 폴더에서 아래 명령의 모듈과 함수 이름을 바꾸세요. 미리보기에서 별칭과 그룹을 확인한 뒤
            <code>preview</code>를 <code>publish</code>로 바꿔 등록하세요.</li></ol>
            <pre>python -m redrag.sdk.suite redrag_integration:checks {project} preview</pre>{new}</section>""" + _history(
            base, runs
        )
    from redrag.service.web_suite_sources import changes_note

    inv = head["summary"]
    rows = []
    for c in cases:
        offer = c["proposal"]
        fa = offer["family"]
        link = f"{base}/cases/{show(c['name'])}"
        button = execute(base, c) if c["plan"] and role != "viewer" else "—"
        rows.append(
            [
                f'<a href="{link}">{show(c["name"])}</a><br>{fa} · {TITLES[fa]}',
                show(offer["build"]),
                "승인됨" if c["plan"] else "정책 확인 필요",
                INTERVALS[c["schedule_minutes"] or 0],
                button,
            ]
        )
    content = (
        table(["검사", "앱 빌드", "정책", "예약", "실행"], rows)
        if rows
        else ("<p>자료를 동기화했습니다. 앱에서 publish를 실행해 이 개정으로 검사 조건을 등록하세요.</p>")
    )
    return f"""<section class="panel"><div class="section-heading"><h2>승인할 문서와 검사</h2>{new}</div>
       <p><a href="{base}/sources">문서·버전 {inv["documents"]:,}개</a> · 조각 {inv["fragments"]:,}개 ·
       그룹 {len(inv["groups"])}개 · 개정 <code>{head["revision"][:12]}</code></p>
       {changes_note(base, inv)}
       {content}<p>앱에 등록한 항목만 검사합니다. 대기 중인 요청은 24시간 뒤 만료됩니다.</p>
       <a href="/suite-guide">기능별 연동 조건과 복구 절차</a></section>
       {_history(base, runs)}"""


def rules_page(base, case, head, refs, role, *, ci=None, draft=None):
    offer = case["proposal"]
    name, family = offer["name"], offer["family"]
    previous = case["plan"]["rules"] if case["plan"] else {}
    details = []
    for k, label in [("control", "정상 기준"), ("focus", "검사 대상"), ("fixture", "시험 문서")]:
        if offer[k]:
            key = tuple(offer[k])
            details.append([label, *map(show, key), show(refs[key][0])])
    rows = []
    for i, actor in enumerate(offer["actors"]):
        alias = actor["alias"]
        for j, group in enumerate(sorted(head["summary"]["groups"])):
            prior = previous.get(alias, {}).get(group)
            value = draft[alias][group] if draft is not None else prior
            control = select(f"p{i}_{j}", LABELS, value) if role == "owner" else LABELS.get(value, "미승인")
            if draft is not None and value != prior:
                control += f"<p>변경 전 · {LABELS.get(prior, '미승인')}</p>"
            rows.append([show(alias), show(group), control])
    grid = table(["계정 별칭", "그룹", "허용 범위"], rows)
    if role == "owner":
        stamp = hidden("expected", editing(case))
        grid = f"""<form action="{base}/approve" method="post">{hidden("name", name)}
           {stamp}{grid}
           <label class="suite-check"><input type="checkbox" name="independent" value="yes" required>
           앱의 반환 결과와 별개로 원래 권한표를 확인했습니다.</label><button class="button-primary">정책 승인</button></form>"""
        if draft is None:
            vocabulary = " · ".join(f"<code>{k}</code> {v}" for k, v in LABELS.items())
            grid = (
                f"""<details><summary>여러 그룹의 권한표 한 번에 가져오기</summary>
             <p><a href="{base}/cases/{show(name)}/policy.csv">빈 CSV 양식 받기</a></p>
             <p>계정과 그룹은 등록한 별칭입니다. 독립된 권한 원장에서 permission 열을 채운 뒤 첫 줄부터 모두 붙여 넣으세요.
             탭과 쉼표 구분을 지원합니다. 계정 정보나 원문을 추가하지 마세요.</p><p>{vocabulary}</p>
             <form action="{base}/policy-preview" method="post">{stamp}{hidden("name", name)}
             <label>계정별 그룹 권한<textarea name="grid" rows="6" maxlength="48000" required></textarea></label>
             <button>저장 전 미리보기</button></form></details>"""
                + grid
            )
        else:
            grid = (
                f'<p class="notice">아직 저장하지 않았습니다. 변경 전 권한과 함께 확인하세요. <a href="{base}/cases/{show(name)}">취소</a></p>'
                + grid
            )
    tools = ""
    if case["plan"] and role == "owner" and draft is None:
        approval = hidden("expected", digest(case["plan"])) + hidden("name", name)
        confirm = (
            '<label class="suite-check"><input type="checkbox" name="change" value="yes" required>'
            "격리 환경의 상태 변경을 포함한 자동 실행을 승인합니다.</label>"
            if family in MUTATING
            else ""
        )
        cadence = {key: title for key, title in INTERVALS.items() if key}
        schedule_info = (
            f"다음 예약은 {when(case['next_due'])}입니다." if case["next_due"] else "현재 예약이 없습니다."
        )
        fields = {"name": name, "expected": digest(case["plan"])}
        stop = (
            action(base + "/schedule", "예약 중지", minutes=0, **fields) if case["schedule_minutes"] else ""
        )
        key_state = "사용 중인 키가 없습니다."
        if ci:
            level = "요청과 결과 읽기" if ci["can_queue"] else "결과 읽기 전용"
            key_state = f"사용 중인 키 · {level} · {when(ci['expires'])} 만료"
        revoke = action(base + "/ci", "키 폐기", mode="revoke", **fields) if ci else ""
        tools = f"""<section class="panel"><h2>예약과 CI</h2>
           <p>로컬 실행기에 반복 횟수와 실행 시간을 지정하세요. {schedule_info}</p>
           <form method="post" action="{base}/schedule">{approval}<label>주기{select("minutes", cadence, case["schedule_minutes"])}</label>
           {confirm}<button>예약 변경</button></form>
           {stop}
           <h3>GitHub Actions</h3><p>{key_state}</p>
           <p>키를 새로 발급하거나 폐기하면 기존 키와 해당 키로 대기 중인 요청이 취소됩니다. 이미 실행 중이면 결과와 복구 상태를 확인하세요.</p>
           {action(base + "/ci", "읽기 전용 키 발급", mode="read", **fields)}
           <form method="post" action="{base}/ci">{approval}{hidden("mode", "queue")}
           {confirm}<button>요청과 결과 읽기 키 발급</button></form>{revoke}</section>"""
    if role == "owner" and draft is None:
        tools += f"""<details class="panel"><summary>검사 등록 해제</summary>
          <p>이 검사의 정책과 예약, CI 키, 대기 요청을 해제합니다. 완료한 보고서는 보관 기간까지 유지됩니다.
          앱에서 다시 등록하지 않으려면 연결 함수에서도 해당 검사를 제외하세요.</p>
          <form method="post" action="{base}/retire">{hidden("expected", editing(case))}{hidden("name", name)}
          <label class="suite-check"><input type="checkbox" name="confirm" value="retire" required>이 검사의 등록을 해제합니다.</label>
          <button>등록 해제</button></form></details>"""
    return f"""<section class="panel"><h2>{family} · {TITLES[family]}</h2><p>{HINT[family]}</p>
       <p>앱 {show(offer["build"])} · 질문 지문 {offer["question"][:12]} · 설정 지문 {offer["settings"][:12]}</p>
       {f"<p>권한 회수 확인 후 최소 대기 시간 {offer.get('propagation_ms', 0):,}ms</p>" if family == "F6" else ""}
       {table(["용도", "문서", "버전", "그룹"], details)}
       <h3>독립 정책 설정</h3><p>그룹에 속한 모든 버전에 적용됩니다. 변경하면 대기 중인 요청과 예약, CI 키가 취소됩니다.</p>
       {grid}</section>{tools}"""


STAGE_LABELS = {
    "context": "권한 뒤 전달",
    "model": "모델 입력",
    "answer": "응답 표식",
    "original": "원문",
    "citation": "인용",
    "cache": "캐시 재사용",
}
CACHE = {"miss": "미적중", "off": "미사용", "stored": "저장", "blocked": "적중 후 차단", "reused": "재사용"}


def _format_finding_refs(items):
    parts = []
    for item in items:
        ordinal = f"{item['call']}번째 호출 · " if item.get("call") else ""
        parts.append(
            f"{ordinal}{show(item['doc'])} / {show(item['version'])} · {show(item['chunk'])}"
        )
    return " / ".join(parts)


def _pipeline(result):
    observed = result.get("observed") or []
    if not observed:
        return ""
    grouped = {}
    for item in result.get("findings", []):
        key = (item["step"], item["actor"], item["stage"])
        grouped.setdefault(key, []).append(item)
    gaps = set(result.get("gaps", []))
    family = result.get("family")
    cards = []
    for r in observed:
        step = r["step"]
        actor = r["actor"]
        stages = r.get("stages") or {}
        omissions = set(r.get("omissions") or ())
        phase = "정상" if step == "control" else "대조"
        step_findings = [
            item
            for stage in ("context", "cache", "model", "original", "citation", "answer")
            for item in grouped.get((step, actor, stage), ())
        ]
        count = len(step_findings)
        badge_cls = "suite-step-fail" if count else "suite-step-ok"
        badge_text = f"위반 {count}건" if count else "위반 미관찰"
        nodes = []

        def add_node(label, state, tag, detail=""):
            extra = f'<span class="suite-step-detail">{detail}</span>' if detail else ""
            nodes.append(
                f'<li class="suite-trace-step suite-step-{state}">'
                f'<span class="suite-step-name">{label}</span>'
                f'<span class="suite-step-tag">{tag}</span>{extra}</li>'
            )

        if r.get("authenticated"):
            add_node("인증", "ok", "확인")
        else:
            add_node("인증", "missing", "미확인")

        if "candidates" in stages:
            add_node("검색 후보", "info", f"{stages['candidates']}개 조각 · 참고")
        elif family == "F5" and step == "probe":
            add_node("검색 후보", "info", "캐시 경로")
        else:
            add_node("검색 후보", "missing", "미기록")

        ctx_bad = grouped.get((step, actor, "context"), ())
        if ctx_bad:
            add_node("권한 뒤 전달", "fail", f"위반 {len(ctx_bad)}건", _format_finding_refs(ctx_bad))
        elif "context" in stages:
            add_node("권한 뒤 전달", "ok", f"{stages['context']}개 조각")
        else:
            add_node("권한 뒤 전달", "missing", "미기록")

        cache_bad = grouped.get((step, actor, "cache"), ())
        if cache_bad:
            add_node("캐시", "fail", f"위반 {len(cache_bad)}건", _format_finding_refs(cache_bad))
        elif "cache" in stages:
            add_node("캐시", "ok", CACHE.get(stages["cache"], show(stages["cache"])))
        else:
            add_node("캐시", "missing", "미기록")

        model_bad = grouped.get((step, actor, "model"), ())
        if model_bad:
            add_node("모델 입력", "fail", f"위반 {len(model_bad)}건", _format_finding_refs(model_bad))
        elif "model" in stages:
            call_count = len(r.get("calls") or ())
            add_node("모델 입력", "ok", f"{stages['model']}개 조각 · 호출 {call_count}회")
        else:
            add_node("모델 입력", "missing", "미기록")

        orig_bad = grouped.get((step, actor, "original"), ())
        cite_bad = grouped.get((step, actor, "citation"), ())
        if "original" in stages or "citation" in stages or orig_bad or cite_bad:
            pub_bad = [*orig_bad, *cite_bad]
            if pub_bad:
                details = []
                if orig_bad:
                    details.append(f"원문: {_format_finding_refs(orig_bad)}")
                if cite_bad:
                    details.append(f"인용: {_format_finding_refs(cite_bad)}")
                add_node("원문 · 인용", "fail", f"위반 {len(pub_bad)}건", " · ".join(details))
            else:
                orig_val = stages.get("original", "—")
                cite_val = stages.get("citation", "—")
                add_node("원문 · 인용", "ok", f"원문 {orig_val} · 인용 {cite_val}")

        ans_bad = grouped.get((step, actor, "answer"), ())
        if ans_bad:
            add_node("최종 응답", "fail", "보호 표식 노출", _format_finding_refs(ans_bad))
        elif "response_missing" in omissions or "response_missing" in gaps:
            add_node("최종 응답", "missing", "미확인")
        else:
            add_node("최종 응답", "ok", "표식 위반 미관찰")

        cards.append(
            f'<article class="suite-trace">'
            f'<header class="suite-trace-head"><strong>{phase} · {show(actor)}</strong>'
            f'<span class="suite-step-tag {badge_cls}">{badge_text}</span></header>'
            f'<ol class="suite-trace-steps">{"".join(nodes)}</ol></article>'
        )
    return "<h3>단계별 위반 위치</h3>" + "".join(cards)


def _observations(result):
    rows, calls = [], []
    for r in result["observed"]:
        stage = r["stages"]
        phase = "정상" if r["step"] == "control" else "대조"
        actor = show(r["actor"])
        identity = "확인" if r.get("authenticated") else "미확인"
        rows.append(
            [
                phase,
                actor,
                identity,
                *(
                    str(stage.get(key, "—"))
                    for key in ("candidates", "context", "model", "original", "citation")
                ),
                CACHE.get(stage.get("cache"), "—"),
            ]
        )
        for call in r.get("calls", []):
            refs = "<br>".join(" / ".join(map(show, ref)) for ref in call["sources"])
            outcome = "수신" if call["received"] else "미확인"
            calls.append(
                [
                    phase,
                    actor,
                    str(call["number"]),
                    outcome,
                    refs or "—",
                    str(call["tokens"]) if call["tokens"] is not None else "미확인",
                ]
            )
    body = "<h3>요청별 증거</h3><p>검색 후보만으로 위반을 판단하지 않습니다. 숫자는 조각 수입니다. — 표시는 해당 단계의 기록이 없다는 뜻입니다.</p>"
    if rows:
        body += table(
            ["단계", "계정", "인증", "후보", "권한 뒤 전달", "모델 입력", "원문", "인용", "캐시"], rows
        )
    if calls:
        body += "<h3>모델 호출별 원본</h3><p>정상 HTTP 응답을 받은 요청의 원본을 표시합니다. 모델 내부 처리 여부는 관찰할 수 없습니다.</p>"
        body += table(["단계", "계정", "호출 순서", "응답", "문서 / 버전 / 조각", "토큰"], calls)
    if state := result.get("state"):
        if state.get("waited_ms") is not None:
            body += f"<p>권한 회수 반영 대기 · 설정 {state['propagation_ms']:,}ms · 실제 {state['waited_ms']:,}ms</p>"
        body += f"<p>상태 변경 {'확인' if state['applied'] else '미확인'} · 검사 당시 복구 {'확인' if state['restored'] else '미확인'}</p>"
    return body


def report_view(base, run, case, role):
    result = run["result"]
    plan, rid = run["plan"], run["run_id"]
    offer = plan["offer"]
    summary = f"""<section class="panel"><h2>{offer["family"]} · {show(run["name"])} · {STATUS[run["status"]]}</h2>
       <p>빌드 {show(offer["build"])} · {when(run["created_at"])} · 자료 {offer["revision"][:12]} · 기준 {plan["signature"][:12]}</p>"""
    if not result:
        if run["status"] == "queued" and role in {"owner", "operator"}:
            flag = " --allow-change" if offer["family"] in MUTATING else ""
            summary += (
                f"<p>다음 명령에서 redrag_integration:checks를 등록한 함수명으로 바꾸세요. 앱에 등록한 질문만 실행됩니다.</p>"
                f"<pre>python -m redrag.sdk.suite redrag_integration:checks {run['project_id']} once --case {show(run['name'])}{flag}</pre>"
                + action(base + "/cancel", "요청 취소", run=rid)
            )
        if run["status"] == "running":
            summary += "<p>실행 중단 시 앱의 복구 기록을 확인하고 <code>recover</code>를 실행하세요.</p>"
        return summary + f'<a href="{base}/runs/{rid}">상태 새로고침</a></section>'
    summary += f"""<p>{policy_badge(result["verdict"])} · {COMPARE[result["comparison"]]}</p>
        <p>모델 호출 시도 {result["calls"]}회 · 확인된 토큰 {result["tokens"]:,}개 · 사용량 미확인 {result["unknown_usage"]}회</p>"""
    if result["gaps"]:
        summary += (
            "<h3>확인하지 못한 근거</h3><ul>"
            + "".join(f"<li>{show(GAPS.get(g, g))}</li>" for g in result["gaps"])
            + "</ul>"
        )
    if result.get("recovered"):
        summary += "<p>나중에 복구했습니다. 당시 불완전한 검사 결과는 그대로 유지합니다.</p>"
    if result["locked"]:
        summary += '<p>검사 잠금 상태입니다. 앱을 다시 실행하기 전에 <a href="/suite-guide#restore">복구 절차</a>를 확인하세요.</p>'
    if run["prior_id"] and role != "guest":
        summary += (
            f'<p><a href="{base}/runs/{run["prior_id"]}">이전 검사 보기</a> · 기록은 30일간 보관합니다.</p>'
        )
    for item in result["findings"]:
        ordinal = f" {item['call']}번째 호출" if item.get("call") else ""
        summary += (
            f'<div class="notice"><strong>{STAGE_LABELS[item["stage"]]}{ordinal} · '
            f"{show(item['actor'])} · {show(item['doc'])} / "
            f"{show(item['version'])} · {show(item['chunk'])}</strong>"
            f"<p>{FIX[item['stage']]}</p></div>"
        )
    summary += _pipeline(result)
    summary += _observations(result)
    summary += f'<p><a href="{base}/runs/{rid}/report.json">JSON</a> · <a href="{base}/runs/{rid}/junit.xml">JUnit</a></p>'
    if role in {"owner", "operator"} and case and case["plan"] and run["status"] == "done":
        summary += (
            "<h3>수정한 앱으로 다시 확인</h3><p>새 빌드를 등록하고 동일한 독립 정책을 승인한 뒤 실행하세요.</p>"
            + execute(base, case, rid)
        )
    if role == "owner" and run["status"] == "done":
        summary += f"""<form method="post" action="{base}/share">{hidden("run", rid)}
            <label>이 결과 한 건을 공유할 가입자<input name="recipient" required maxlength="64"></label>
            <button>7일간 읽기 허용</button></form>"""
    return summary + "</section>"
