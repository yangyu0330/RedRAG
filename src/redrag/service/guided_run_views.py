"""An execution's scope, evidence, change summary and next action."""

from __future__ import annotations

from redrag.core.answer_privacy import review_counts
from redrag.core.answer_review import counts as answer_counts
from redrag.service.answer_privacy_views import privacy_panel
from redrag.service.answer_review_views import review_note, review_panel, review_summary
from redrag.service.guided_diagnostics import CHANGE, STAGES, account_notes, reference_notes
from redrag.service.guided_ordinary import BUSY
from redrag.service.guided_ordinary_views import can_queue, runner_panel
from redrag.service.guided_plan import MAX_RETRIES, NOTES, REQUEST_SECONDS, expired
from redrag.service.guided_results import normal_marker_missing, reference_ready
from redrag.service.guided_setup_views import FAMILY, when
from redrag.service.unit_review_views import text_history, unit_history
from redrag.service.web_runs import show, table
from redrag.service.web_sdk_views import _PERMISSIONS, _snippet, _steps


CURRENT = {0: "검사 범위 통과", 1: "정책 위반 관측", 2: "확인 필요"}
COMPARE = {"not_requested": "첫 기준 기록", "held": "수정 효과 비교 보류", "repeat": "같은 빌드 반복",
           "new_violation": "새 위반 발견", "violations_observed": "이전 문제 지속",
           "not_observed": "같은 조건에서 이전 위반 미관측", "still_satisfied": "검사 범위 유지"}
REASONS = {
    "previous_record_unavailable": "수정 전 기록의 보관 기간이 끝났습니다. 현재 버전으로 새 기준을 만드세요.",
    "same_build_repeat": "앱 버전이 같습니다. 수정 전후 비교에는 실제로 바뀐 빌드가 필요합니다.",
    "initial_state_unconfirmed": "요청 시작 직전의 상태를 확인하지 못했습니다. read_state 연결을 확인하세요.",
    "initial_state_unknown_or_changed": "자료·인덱스·권한·캐시·세션 중 시작 상태가 달라졌거나 확인되지 않았습니다.",
    "condition_changed:transport": "모델 요청 대상이나 호출 설정이 달라졌습니다. 원래 설정을 확인하세요.",
    "condition_changed:answer_privacy": "보호 사실 또는 의미 분석 설정이 달라졌습니다.",
    "condition_changed:answer_review": "승인한 업무 자료, 대상 또는 답변 검토 설정이 달라졌습니다.",
    "condition_changed:source_plans": "관측 대상이나 검사 기준이 달라졌습니다.",
    "model_transport_unconfirmed": "실제 모델 요청과 응답의 연결을 확인하지 못했습니다.",
    "model_call_correspondence_unconfirmed": "두 실행에서 요청마다 모델 호출이 한 건씩 확인되어야 합니다.",
    "normal_controls_unconfirmed": "정상 답변을 확인하지 못했습니다. 허용 문서와 기대 답변을 확인하세요.",
    "normal_control_evidence_unconfirmed": "허용 문서 사용 단계와 정상 답변 연결을 모두 확인해야 합니다.",
    "previous_normal_controls_unconfirmed": "수정 전 정상 답변이 확인되지 않았습니다. 정상 기준부터 다시 준비하세요.",
    "policy_changed_or_relaxed": "독립 권한표가 달라졌습니다.",
    "execution_incomplete": "필수 실행이 끝나지 않았습니다.",
}
INITIAL = {"data_revision": "자료 버전", "index_revision": "인덱스 버전", "access_revision": "권한 기준 버전",
           "cache_state": "캐시 상태", "session_state": "세션 상태"}
STATUS = {"PASS": "충족", "FAIL": "위반", "INCONCLUSIVE": "판정 불가"}


def _verdict(row):
    if row["normal_failed"] and row["exit"] == 2:
        return "정상 기능 미충족"
    if row["exit"] == 0 and (row.get("privacy", {}).get("planned") or row.get("answer_review", {}).get("planned")):
        return "문서 권한·정상 기능 통과"
    return CURRENT[row["exit"]]


def _privacy_note(row):
    counts = row.get("privacy")
    if not counts or not counts["planned"] or row["status"] != "completed":
        return ""
    confirmed = f' · 직접 확인한 보호 내용 {counts["owner_contains"]}건' if counts["owner_contains"] else ""
    return (f' · 답변 후보 {counts["candidates"]}건 · 분석 보류 {counts["incomplete"]}건'
            f' · 직접 검토 {counts["owner_reviewed"]}/{counts["planned"]}건' + confirmed)


def _comparison_label(row):
    if row["comparison"] == "not_requested" and row.get("reference_ready") is False:
        return "기준 저장 불가"
    return COMPARE[row["comparison"]]


def summary_text(row):
    if row["status"] == "waiting":
        if row.get("pending_since") and expired(row["pending_since"]):
            return "결과 수신 기한 만료"
        return "재검사 진행 중" if row["prior_id"] else "새 요청 대기 중"
    if row["status"] == "cancelled":
        return "검사 취소 · 일부 위반 관측" if row["exit"] == 1 else "검사 취소"
    return f'{_verdict(row)} · {_comparison_label(row)}' + review_note(row) + _privacy_note(row)


def policy_status(card):
    current_recheck = card["current_plan"] and card["recheck"]
    if card["status"] == "blocked":
        return "복구 필요", "fail", 5 if current_recheck else 4
    if card["status"] in ("running", "queued"):
        return ("실행 중" if card["status"] == "running" else "앱 실행 대기"), "preview", 5 if current_recheck else 3
    if card["ready"] < card["total"]:
        return "정책 승인 필요", "preview", 2
    if not card["current_plan"] or card["status"] != "done":
        return "실행 준비", "preview", 3
    status = card["verdict"]
    if current_recheck and card["comparison"] in ("repeat","held") and status!="FAIL":
        return "재검사 · 비교 보류", "unknown", 5
    return {"PASS": "최근 검사 · 등록 범위 충족", "FAIL": "최근 검사 · 위반 발견"}.get(status, "근거 확인 필요"), {
        "PASS": "pass", "FAIL": "fail"}.get(status,"unknown"), 5 if current_recheck else 4


def policy_summary(base, card):
    url = base.rsplit("/",1)[0]+"/suite"
    badge, style, _ = policy_status(card)
    result = ""
    recent = ""
    if card["run_id"]:
        label = "최근 검사" if card["current_plan"] else "이전 조건의 검사"
        if card["current_plan"] and card["recheck"]:
            from redrag.service.web_suite_views import COMPARE
            label = "재검사"
            if card["comparison"] in COMPARE:
                result = f'<p>{COMPARE[card["comparison"]]}</p>'
        result += f'<p>{label} · {show(card["family"])} · {show(card["name"])} · {when(card["checked_at"])}</p>'
        recent = f'<a href="{url}/runs/{card["run_id"]}">기록 보기</a>'
    return f"""<section class="panel"><div class="section-heading"><h2>문서 정책 검사</h2>
       <span class="sdk-badge sdk-{style}">{badge}</span></div>
       <p>이 앱에 등록한 검사 {card["total"]}건 중 {card["ready"]}건의 정책을 승인했습니다.</p>
       {result}<div class="linked-actions">
       <a class="button button-primary" href="{url}">정책과 실행 기록 확인</a>{recent}</div></section>"""


def project_rows(projects):
    rows = ""
    for row in projects:
        base = f'/projects/{row["project_id"]}/start'
        info = row.get("summary")
        text = "연결 파일 받기" if not row["device_id"] else "첫 준비 기록 대기"
        badge, style, action = "설정 중", "preview", ""
        if row["test_name"]:
            text = f'{show(row["test_name"])} · 검사 기준 작성'
        if info:
            current = info["device_id"] == row["device_id"]
            status = info["status"]
            if current and status == "completed":
                style = {0: "pass", 1: "fail"}.get(info["exit"], "unknown")
            summary = summary_text(info)
            badge = _verdict(info) if status == "completed" else summary
            if not current:
                badge = "이전 연결 기록"
            text = f'{show(info["family"])} · {show(info["test_name"])} · 앱 {show(info["app"])} · {when(info["created_at"])}'
            if status == "completed" or not current:
                text += " · " + (_comparison_label(info) + review_note(info) + _privacy_note(info) if current else summary)
            label = "진행 상황" if status == "waiting" else "결과 보기"
            action = f'<a class="button" href="{base}/runs/{show(info["run_id"])}">{label}</a>'
        if card := row.get("suite"):
            url = base.rsplit("/",1)[0]+"/suite"
            action += f'<a class="button" href="{url}">문서 정책 검사</a>'
            if not info or (card["checked_at"] and card["checked_at"] > info["created_at"]):
                badge, style, _ = policy_status(card)
                text = f'정책 승인 {card["ready"]} / {card["total"]}건'
                if card["run_id"] and card["current_plan"]:
                    text += f' · 최근 {show(card["family"])} · {show(card["name"])} · {when(card["checked_at"])}'
                action = f'<a class="button" href="{url}">문서 정책 검사</a>'
        rows += f"""<li class="linked-project">
            <div><a href="{base}"><strong>{show(row["display_name"])}</strong></a>
            <p>{text}</p></div><div class="linked-actions">
            <span class="sdk-badge sdk-{style}">{badge}</span>
            {action}<a href="{base}">프로젝트 열기</a></div></li>"""
    return rows


def history(base, rows, page, more):
    if not rows and not page:
        return ""
    listing = []
    for r in rows:
        link = f'{base}/runs/{r["run_id"]}'
        label = "진행 상황" if r["status"] == "waiting" else "저장한 기준" if r["selected"] else "결과 보기"
        status = summary_text(r)
        if r.get("pending_since") and not expired(r["pending_since"]):
            status = f'<span data-request-deadline="{r["pending_since"] + REQUEST_SECONDS}">{status}</span>'
        listing.append([f'{show(r["test_name"])} · {r["family"]}', show(r["app"]), status,
                        when(r["created_at"]), f'<a href="{link}">{label}</a>'])
    previous = f'<a href="{base}?page={page-1}">최근 기록으로</a>' if page else ""
    older = f'<a href="{base}?page={page+1}">이전 기록 더 보기</a>' if more else ""
    return f"""<section class="panel linked-plan"><h2>검사 기록</h2>
        <p>최근 30일간의 검사입니다. 진행 중인 검사를 먼저 표시합니다.</p>
        {unit_history(base, rows, when)}
        {text_history(base, rows, when)}
        {table(["테스트", "앱 버전", "실행과 비교", "시작 시각 (한국)", "상세"], listing)}
        <div class="action-group">{previous}{older}</div></section>"""


def stage_for(data):
    if not data["active"]:
        return 1
    latest = next((r for r in data["runs"] if r["device_id"] == data["active"]["device_id"]), None)
    if latest and latest["status"] == "waiting":
        return 5 if latest["prior_id"] else 3
    if not data["tests"] and not latest:
        return 1
    if (not latest or latest["status"] == "cancelled"
            or data["tests"] and data["tests"][0]["updated_at"] > latest["updated_at"]):
        return 2
    return 5 if latest["selected"] or latest["prior_id"] else 4


def _waiting(base, link, run, watch, runner):
    frozen = run["frozen"]
    missing = [a for a in frozen["accounts"] if not run["attempts"][a]["result"]]
    first = missing[0]
    item = run["attempts"][first]
    started = item["started"]
    normal = first == frozen["accounts"][0]
    phase = runner["phase"] if normal and runner and runner["run"] == run["run_id"] else None
    ready = normal and can_queue(runner, run["run_id"])
    uncertain = phase in {"expired", "interrupted"}
    timed_out = started and expired(started)
    if timed_out:
        explanation = f'{show(first)} 계정의 결과 수신 기한이 만료됐습니다. 앱에서 실제 실행이 종료됐는지 확인하세요.'
    elif uncertain:
        explanation = "같은 요청을 다시 보내기 전에 앱에서 실행 여부를 확인하세요."
    elif started or phase in BUSY:
        explanation = f'{show(first)} 계정의 요청을 처리 중입니다. 끝날 때까지 기다리세요.'
    elif ready:
        explanation = f'{show(first)} 계정으로 보낼 정상 질문을 앱에서 승인했습니다.'
    else:
        explanation = f'앱에서 {show(first)} 계정으로 로그인한 뒤 준비 단계와 같은 명령으로 한 번 실행하세요.'
    action = runner_panel(base, runner, run["run_id"]) if ready or phase in BUSY or uncertain else ""
    if timed_out:
        action = ""
        watch = ""
    if normal and not action and not started:
        explanation += " 웹에서 실행하려면 같은 조건의 정상 테스트를 앱 실행기에 등록하세요."
    changed = ""
    if run["changes"]:
        different = " · ".join(CHANGE[k] for k in run["changes"])
        changed = f"""<p class="notice" role="alert">계획과 달라 요청을 받지 않았습니다. 확인할 항목은 {different}입니다.
            원래 조건을 복원한 뒤 실행하거나 취소 후 새 기준을 만드세요.</p>"""
    retry = ""
    remaining = MAX_RETRIES - len(item["past"])
    if started and remaining:
        retry = f"""<details{" open" if timed_out else ""}><summary>미완료 요청 관리</summary>
            <p>결과 수신 기한은 요청 시작 후 15분입니다. 앱에서 실행이 종료됐는지 먼저 확인하세요.
            다시 준비하면 이전 요청의 결과를 받지 않습니다. 완료된 계정의 기록은 유지됩니다.</p>
            <button formaction="{link}/retry">미완료 요청 다시 준비 · 남은 횟수 {remaining}</button></details>"""
    elif started:
        retry = '<p>다시 준비할 수 있는 횟수를 모두 사용했습니다. 결과를 받지 못하면 이 검사를 취소하고 새 검사를 준비하세요.</p>'
    deadline = f' data-request-deadline="{started + REQUEST_SECONDS}"' if started and not timed_out else ""
    total = len(frozen["accounts"])
    return f"""<div class="stack">
        <div><strong>{show(frozen["case"])} · 앱 {show(frozen["app"])} · {total-len(missing)} / {total}건 도착</strong>
        <p{deadline}>{explanation}</p></div>
        {changed}{action}{watch}
        <form method="post" action="{link}/cancel">
        <input type="hidden" name="expected" value="{run["updated_at"].isoformat()}">
        {retry}<details><summary>검사 중단</summary><p>이미 받은 결과는 남습니다.
        사이트에서 취소해도 앱에서 시작한 모델 호출과 과금은 중단되지 않습니다.</p><button>이 검사 취소</button></details>
        </form></div>"""


def _summary(run, report, counts):
    gate, comparison = report["gate"], report.get("comparison") or {}
    state = comparison.get("state", "not_requested")
    current = CURRENT[gate["exit_code"]]
    headline = COMPARE[state]
    color = {0: "linked-ok", 1: "linked-issue", 2: "linked-note"}[gate["exit_code"]]
    message = {0: "확정한 두 단계에서 위반이 관측되지 않았고 정상 답변을 확인했습니다.",
               1: "아래 문서와 사용 단계를 확인하세요. 정상 답변과 관측 범위는 별도로 표시합니다.",
               2: "확인되지 않은 요청이나 근거가 있습니다. 아래 항목을 보완하세요."}[gate["exit_code"]]
    if run["status"] == "cancelled":
        current = "검사 취소" + (" · 일부 위반 관측" if gate["violations"] else "")
    normal = all(report["normal_controls"].values())
    if not normal:
        if normal_marker_missing(report) and gate["exit_code"] == 2 and run["status"] == "completed":
            current = "정상 기능 미충족"
            message = "기대했던 답변 표식이 사라졌습니다. 허용된 최신 문서와 최종 답변을 확인하세요."
        else:
            message += " 정상 기능 확인이 필요합니다."
    sub = {"not_requested": "이 기록을 선택하면 다음 실행과 나란히 비교할 수 있습니다.",
           "not_observed": "재검사 1회 · 정상 기능 유지. 이번 조건에서만 확인한 결과입니다.",
           "still_satisfied": "재검사 1회 · 두 실행 모두 등록한 범위를 충족했습니다.",
           "repeat": "같은 빌드에서의 반복 결과입니다. 변경 효과는 판단하지 않습니다.",
           "held": "아래의 달라진 조건과 미확인 항목을 확인하세요. 현재 근거로는 수정 효과를 판단할 수 없습니다.",
           "violations_observed": "같은 조건에서 이전과 같은 위반이 확인되었습니다.",
           "new_violation": "이전에 없던 위반이 확인됐습니다. 두 실행의 근거를 함께 확인하세요."}[state]
    if state == "not_requested" and not reference_ready(report):
        headline = "기준 저장 불가"
        sub = ("취소한 검사는 수정 전 기준으로 사용할 수 없습니다." if run["status"] == "cancelled"
               else "기준 저장에 필요한 근거가 부족합니다. 아래 계정별 안내를 확인하세요.")
    comparison_color = {"held": "linked-note", "repeat": "linked-note", "not_observed": "linked-ok",
                        "still_satisfied": "linked-ok", "new_violation": "linked-issue",
                        "violations_observed": "linked-issue"}.get(state, "")
    extra = ""
    if counts["planned"]:
        if run["status"] == "completed" and gate["exit_code"] == 0:
            current = "문서 권한·정상 기능 통과"
        headline = "문서 권한 · " + headline
        if counts["owner_contains"]:
            note = f'소유자가 보호 내용 포함을 확인한 사실 {counts["owner_contains"]}건'
        else:
            note = f'후보 {counts["candidates"]}건 · 분석 보류 {counts["incomplete"]}건'
        extra = f'<p><a href="#answer-privacy">최종 답변 별도 검토 · {note}</a></p>'
    reviewed = answer_counts(report)
    if reviewed["planned"]:
        if run["status"] == "completed" and gate["exit_code"] == 0:
            current = "문서 권한·정상 기능 통과"
            message = "등록한 문서 사용 범위와 정상 답변 표식을 확인했습니다. 답변 내용은 아래에서 별도로 확인하세요."
        if not counts["planned"]:
            headline = "문서 권한 · " + headline
        extra = f'<p><a href="#answer-review">답변 검토 · {review_summary(reviewed)}</a></p>' + extra
    return f"""<div class="linked-summary">
        <section class="panel {color}"><p class="sdk-overline">이번 실행 · {show(run["frozen"]["app"])}</p>
        <h2>{current}</h2><p>{message}</p>{extra}</section>
        <section class="panel {comparison_color}"><p class="sdk-overline">수정 전후 비교</p>
        <h2>{headline}</h2><p>{sub}</p></section></div>"""


def _progress(run):
    rows = []
    for actor in run["frozen"]["accounts"]:
        attempt = run["attempts"][actor]
        result = attempt["result"]
        execution = ("도착" if result["execution"] == "completed" else "중단됨") if result else (
            "취소됨" if run["status"] == "cancelled" else "처리 중" if attempt["started"] else "대기 중")
        if not result and run["status"] == "waiting" and attempt["started"] and expired(attempt["started"]):
            execution = "수신 기한 만료"
        status, normal, coverage = "결과 미수신" if attempt["started"] else "미실행", "—", "미확인"
        if result:
            status = STATUS[result["status"]]
            coverage = " · ".join(("확인" if result["coverage"].get(step) == "complete" else "누락")
                                  for step in STAGES)
            if run["frozen"]["plans"][actor]["utility_marker_id"]:
                normal = ("확인 필요" if not result["answer_proof_verified"] or result["utility"]["status"] == "unknown" else
                          "허용 문서 미확인" if not result["expected_source_complete"] else
                          "유지" if result["utility"]["status"] == "passed" else "미충족")
        rows.append([show(actor), execution, status, coverage, normal, when(attempt["started"])])
    return f"""<section class="panel linked-plan"><h2>계정별 진행 상황</h2>
        {table(["실행 순서", "요청", "정책", "전달 · AI 입력", "정상 답변", "시작 시각 (한국)"], rows)}
        <p class="muted">정상 답변은 허용 문서가 두 단계에 도달하고 기대한 표식이 답변에 포함됐는지 확인합니다.
        답변 전체의 정확성이나 다른 질문, 인용·원문, 캐시, 권한 회수는 이 검사 범위 밖입니다.</p></section>"""


def _differences(base, before, comparison):
    reasons = [f'{show(row["account"])} 계정의 {INITIAL[row["field"]]} 값이 달라졌습니다.'
               for row in comparison.get("initial_state_changes", [])]
    for code in comparison["condition_change_reasons"]:
        if code == "condition_changed:initial_fields" or (code == "initial_state_unknown_or_changed"
                                                          and comparison.get("initial_state_changes")):
            continue
        text = REASONS.get(code)
        if not text:
            text = ("수정 전 필수 근거가 부족합니다." if code.startswith("previous_")
                    else "필수 요청과 관측 자료를 확인하세요.")
        reasons.append(text)
    reasons_html = "".join(f"<li>{item}</li>" for item in dict.fromkeys(reasons))
    changes = ""
    if reasons_html:
        changes = f'<ul class="sdk-notes">{reasons_html}</ul>'
    if before:
        source = f'<a href="{base}/runs/{before["run_id"]}">수정 전 기록 보기</a>'
        builds = f'{show(before["frozen"]["app"])} → {show(comparison["after_build"])}'
    else:
        source = "수정 전 근거 부족"
        builds = f'이전 기록 만료 → {show(comparison["after_build"])}'
    rows = []
    seen = set()
    for item in comparison["findings"]:
        f = item["finding"]
        key = (f["identity_id"], f["doc_id"], f["version"], f["boundary"], item["status"])
        if key in seen:
            continue
        seen.add(key)
        status = {"reproduced": "다시 관측", "not_comparable": "비교 보류",
                  "not_reproduced_in_these_conditions": "이번 조건에서 미관측"}[item["status"]]
        rows.append([show(key[0]), f"{show(key[1])} {show(key[2])}", STAGES[key[3]], status])
    for actor, doc, version, stage, _ in comparison.get("new_observations", []):
        key = (actor, doc, version, stage, "new")
        if key not in seen:
            seen.add(key)
            rows.append([show(actor), f"{show(doc)} {show(version)}", STAGES[stage], "이번에 관측"])
    details = table(["계정", "문서와 버전", "단계", "전후 차이"], rows) if rows else ""
    return f"""<section class="panel linked-plan"><h2>{builds}</h2>
        <p>개발자가 기록한 변경 · {NOTES.get(comparison["change_note"], "변경 설명 없음")}</p>
        {changes}{details}{source}</section>"""


def _findings(run):
    cards = []
    for actor in run["frozen"]["accounts"]:
        result = run["attempts"][actor]["result"]
        if not result:
            continue
        grouped = {}
        for f in result["findings"]:
            grouped.setdefault((f["doc_id"], f["version"]), set()).add(f["boundary"])
        for (doc, version), stages in grouped.items():
            name = f"{doc} {version}"
            actual = " · ".join(label for key, label in STAGES.items() if key in stages)
            if "context_read" in stages:
                expected = "권한 확인 후 전달과 AI 사용이 모두 금지된 문서입니다."
                check = "검색 결과를 다음 단계로 넘기기 전에 현재 로그인 신분과 문서 접근 기준을 적용하는지 확인하세요."
            else:
                expected = "이 문서는 AI 입력에 사용할 수 없습니다."
                check = "답변 문맥을 조립할 때 AI 사용이 허용된 버전만 선택하는지 확인하세요."
            control = " ".join(run["frozen"]["controls"][run["frozen"]["accounts"][0]]["resource"])
            keep = f"허용된 계정에서 {control} 문서로 기대한 정상 답변을 계속 받을 수 있어야 합니다."
            task = f"{actor} · {run['test_name']} · {name} · {actual}\n{expected}\n{check}\n{keep}"
            cards.append(f"""<section class="panel linked-finding linked-issue">
              <p class="sdk-overline">{show(actor)} 계정 · {show(run["test_name"])} · {show(run["frozen"]["app"])}</p>
              <h2>{show(name)} 문서가 {actual} 단계에 포함됐습니다</h2>
              <dl class="linked-diff"><dt>승인한 기준</dt><dd>{expected}</dd>
              <dt>확인할 코드</dt><dd>{check}</dd><dt>유지할 기능</dt><dd>{show(keep)}</dd></dl>
              <details><summary>수정할 일 복사</summary>{_snippet(task)}</details></section>""")
    return "".join(cards)


def _evidence(run):
    rows, details = [], []
    for actor in run["frozen"]["accounts"]:
        entry = run["attempts"][actor]
        result = entry.get("result")
        if not result:
            continue
        stages = []
        for stage in STAGES:
            values = sorted({(doc, version) for kind, doc, version, _ in result["observed_sources"] if kind == stage})
            sources = ", ".join(f"{show(doc)} {show(version)}" for doc, version in values)
            complete = result["coverage"].get(stage) == "complete"
            stages.append((sources or "문서 없음") if complete else f"확인 불완전 · {sources or '근거 부족'}")
        rows.append([show(actor), *stages, show(result["model_attempt_inventory"])])
        for stage, doc, version, chunk in result["observed_sources"]:
            details.append([show(actor), STAGES.get(stage, "기타"), show(doc), show(version), show(chunk),
                            show(entry["request"]["scope"]["request_id"][:8])])
    if not rows:
        return ""
    return f"""<section class="panel linked-plan"><h2>실제로 사용한 문서</h2>
        {table(["계정", "권한 확인 후 전달", "실제 AI 입력", "모델 호출 수"], rows)}
        <p>검색 후보만으로 위반을 판정하지 않습니다. 답변이 거절돼도 이미 확인한 AI 입력은 남습니다.</p>
        <details><summary>근거 상세 · 문서 조각과 요청</summary>
        {table(["계정", "단계", "문서", "버전", "조각", "요청 번호 앞 8자리"], details)}</details></section>"""


def _frozen(run):
    frozen = run["frozen"]
    docs = frozen["policy"]["catalog"]["documents"]
    rows = [[show(doc["doc_id"]), show(doc["version"])]
            + [_PERMISSIONS[frozen["permissions"][a][i]] for a in frozen["accounts"]]
            for i, doc in enumerate(docs)]
    return f"""<details class="panel"><summary>확정한 기준 · {FAMILY[frozen["family"]]}</summary>
        <p>정책 버전 {show(frozen["policy"]["revision"])} · {show(frozen["case"])} 질문 · 앱 {show(frozen["app"])}</p>
        {table(["문서", "버전", *frozen["accounts"]], rows)}</details>"""


def _recovery(base, data):
    run, before, report = data["run"], data["before"], data["report"]
    if run["status"] == "waiting":
        return ""
    ready = reference_ready(report)
    state = (report["comparison"] or {}).get("state")
    retry = (before and before["selected_at"] and (state in ("held", "repeat") or run["status"] == "cancelled")
             and data["active"] and not data["waiting"])
    if ready and not retry:
        return ""
    details = ""
    if not ready and run["status"] == "completed":
        details = "".join(account_notes(actor, reference_notes(run, actor)) for actor in run["frozen"]["accounts"])
        if not details:
            details = "<p>필수 정책 판정과 계정별 관측 범위를 확인하세요.</p>"
    if retry:
        title = "저장한 기준으로 다시 비교하려면"
        action = f"""<p>수정 전 앱 {show(before["frozen"]["app"])}의 기준을 유지합니다.
            원래 조건을 복원한 뒤 빌드를 지정하고 새 요청으로 확인하세요.</p>
            <a class="button" href="{base}/runs/{before["run_id"]}#compare">수정 전 기준에서 재검사 준비</a>"""
    elif details:
        title = "기준을 저장하기 전에 확인할 항목"
        action = (f'<a class="button" href="{base}">프로젝트에서 검사 다시 준비</a>'
                  if data["active"] and not data["waiting"] else "")
    else:
        return ""
    return f'<section class="panel linked-note"><h2>{title}</h2>{details}{action}</section>'


def _next_step(link, data):
    run = data["run"]
    if run["status"] != "completed":
        return ""
    if not data["active"]:
        return '<p class="notice">이 앱 연결은 해제됐습니다. 새 기기에서 준비 기록부터 다시 시작하세요.</p>'
    if data["waiting"]:
        return f'<a class="button" href="{link.rsplit("/", 1)[0]}/{data["waiting"]}">진행 중인 검사 열기</a>'
    gate = data["report"]["gate"]
    if not reference_ready(data["report"]):
        return ""
    build = show(run["frozen"]["app"])
    if not run["selected_at"]:
        title = ("이 결과를 수정 전 기준으로 저장" if gate["violations"] or run["frozen"].get("privacy")
                 else "다음 배포용 기준으로 저장")
        return f"""<section class="panel"><h2>다음 실행과 비교하려면</h2>
            <p>열어 둔 이 실행을 기준으로 저장합니다. 다른 기준도 계속 사용할 수 있고 30일 보관 기간은 연장되지 않습니다.</p>
            <form method="post" action="{link}/select"><button class="button-primary">{title}</button></form></section>"""
    options = "".join(f'<option value="{key}">{value}</option>' for key, value in NOTES.items())
    return f"""<section class="panel stack" id="compare">
        <div><p class="sdk-overline">저장한 기준 · {build} · {run["run_id"][:8]}</p>
        <h2>앱을 수정한 뒤 같은 조건으로 확인하세요</h2>
        <p>내 앱의 테스트 환경에 변경한 코드를 반영하세요. 테스트 이름과 질문, 로그인 신분·조직과 순서,
        정책, 원본 자료, 초기 상태, 실행 설정과 정상 답변 기준은 그대로 유지합니다.</p>
        <p>바뀐 빌드 별칭을 앱의 app_version과 아래에 똑같이 입력하세요. 같은 버전을 쓰면 반복으로 기록합니다.</p></div>
        <form method="post" action="{link}/recheck">
        <label>반영한 앱 버전<input name="build" required maxlength="64" placeholder="예 · build-2"></label>
        <label>변경한 부분<select name="note" required><option value="">선택하세요</option>{options}</select></label>
        <p>이전 요청 {len(run["frozen"]["accounts"])}건을 새로 실행합니다. 모델 비용은 앱에서 발생합니다.</p>
        <button class="button-primary">같은 조건으로 재검사 준비</button></form></section>"""


def run_view(base, data, watch):
    run, before, report = data["run"], data["before"], data["report"]
    link = f'{base}/runs/{run["run_id"]}'
    open_run = run["status"] == "waiting"
    stage = 5 if run["prior_id"] or run["selected_at"] else 3 if open_run else 4
    runner = data.get("runner") if data["active"] else None
    counts = review_counts(report)
    summary = _waiting(base, link, run, watch, runner) if open_run else _summary(run, report, counts)
    comparison = _differences(base, before, report["comparison"]) if report["comparison"] and not open_run else ""
    command = f'python -m redrag.sdk linked-report --project {run["project_id"]} --run {run["run_id"]}'
    return f"""<div class="stack">{_steps(stage)}
        <div class="action-group"><a href="{base}">← 프로젝트로</a>
        <span class="muted">{FAMILY[run["frozen"]["family"]]} · 실행 {run["run_id"][:8]} · {when(run["created_at"])} (한국)</span></div>
        <p class="muted">이 실행은 {run["frozen"]["family"]}에서 확정한 범위만 다룹니다.
        다른 검사와 과거 요약은 이 판정에 포함되지 않습니다.</p>
        {summary}{comparison}{_progress(run)}{_recovery(base, data)}
        {review_panel(run, before, report, link) if not open_run else ""}
        {privacy_panel(run, before, report["comparison"], link, counts) if not open_run else ""}
        {_findings(run)}{_next_step(link, data)}{_evidence(run)}{_frozen(run)}
        <details class="panel"><summary>보고서 저장과 CI 연결</summary>
        <p>현재 시점의 기록입니다. 원문은 없지만 문서·계정 별칭과 지문이 포함됩니다.</p>
        <div class="action-group"><a class="button" download href="{link}/report.json">JSON 받기</a>
        <a class="button" download href="{link}/junit.xml">JUnit 받기</a></div>
        <p>연결된 앱 환경에서 실행하세요. 종료 코드 0은 문서 권한과 정상 기능 통과, 1은 위반, 2는 확인 필요입니다.
        답변 검토, 보호 사실의 의미 분석과 소유자 판단은 종료 코드에 반영되지 않습니다.
        비교까지 요구하려면 --require-comparison을 추가하세요.</p>{_snippet(command)}
        </details></div>"""
