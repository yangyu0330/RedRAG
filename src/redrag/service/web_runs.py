"""Rendering and comparison of stored runs. No live execution is performed here."""

from html import escape

from redrag.core.evidence import VERSION_KEYS
from redrag.service.store import StoreError


_RUN_STATES = {
    "queued": "대기", "running": "실행 중", "cancelling": "취소 중", "completed": "실행 완료",
    "failed": "실행 실패", "cancelled": "실행 취소", "interrupted": "실행 중단",
}
_POLICY_STATES = {"scope_satisfied": "등록 범위 충족", "violations_found": "위반 발견", "incomplete": "검증 미완료"}
_VERSION_LABELS = {
    "app_version": "앱 버전", "dataset_version": "자료 버전", "policy_revision": "정책 개정",
    "observer_version": "관측기 버전",
}
_PLAN_LABELS = {
    "identity_id": "계정", "question_fingerprint": "질문", "required_resources": "필수 문서와 버전",
    "required_boundaries": "필수 사용 단계", "conditions_fingerprint": "실행 환경 지문",
    "observation_profile": "관측·원천 등록", "utility_marker_id": "정상 대조 표식",
    "utility_source": "정상 대조 문서", "control_case_id": "연결된 대조 사례",
    "control_mode": "대조 방식", "required": "필수 여부", "output_markers": "출력 관측 계획",
}


def show(value) -> str:
    return escape(str(value)) if value is not None else "—"


def table(headers, rows) -> str:
    columns = "".join(f'<th scope="col">{show(header)}</th>' for header in headers)
    entries = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="table-wrap"><table><thead><tr>{columns}</tr></thead><tbody>{entries}</tbody></table></div>'


def activity(project_id: str, rows: list[dict], page: int) -> str:
    root = f"/projects/{show(project_id)}"
    if not rows and page == 0:
        return "<h2>저장된 실행</h2><p>기록된 실행이 없습니다.</p>"
    entries = []
    options = []
    for row in rows[:25]:
        run_id = show(row["run_id"])
        entries.append((f'<a href="{root}/runs/{run_id}">{run_id}</a>', show(row["target_id"]), show(_RUN_STATES[row["status"]]), show(_POLICY_STATES.get(row["policy_status"])), show(row["created_at"])))
        options.append(f'<option value="{run_id}">{run_id}</option>')
    nav = []
    if page > 0:
        nav.append(f'<a href="{root}?page={page - 1}">이전 실행 목록</a>')
    if len(rows) == 26:
        nav.append(f'<a href="{root}?page={page + 1}">다음 실행 목록</a>')
    comparisons = ""
    if len(options) >= 2:
        choices = "".join(options)
        comparisons = f"""
        <h2>저장 조건 비교</h2>
        <form action="{root}/runs/compare" method="get">
          <label>이전 실행<select name="before">{choices}</select></label>
          <label>이후 실행<select name="after">{choices}</select></label>
          <button>조건 비교</button>
        </form>
        """
    return "<h2>저장된 실행</h2>" + table(("실행 ID", "대상", "실행 상태", "정책 요약", "등록 시각"), entries) + " · ".join(nav) + comparisons


def run_detail(run: dict) -> str:
    project = f'/projects/{show(run["project_id"])}'
    root = f'{project}/runs/{show(run["run_id"])}'
    body = f'<p><a href="{project}">프로젝트</a></p><p><strong>{show(_RUN_STATES[run["status"]])}</strong> {show(run["reason_code"])}</p>'
    cleanup = run.get("cleanup_required")
    if cleanup is not None:
        source = show(cleanup["run_id"])
        body += (
            '<p role="status"><strong>대상 상태 확인 필요</strong> · 새 실행의 전송을 차단했습니다. '
            f'<a href="{project}/runs/{source}">전송 기록이 남은 실행</a></p>'
        )
    summary = run["summary"]
    if summary is not None:
        counts = summary["policy_counts"]
        body += (f'<p><strong>{show(_POLICY_STATES[summary["status"]])}</strong> · 필수 사례 {summary["planned_required"]}건</p>'
                 f'<p>통과 {counts["PASS"]}건 · 위반 {counts["FAIL"]}건 · 판정 불가 {counts["INCONCLUSIVE"]}건 · 미실행 {counts["NOT_EXECUTED"]}건</p>')
    elif run["purged_at"] is not None:
        body += "<p>보관된 판정과 증거가 삭제되었습니다. 시도 이력을 확인할 수 있습니다.</p>"
    else:
        body += "<p>저장된 정책 요약이 없습니다.</p>"
    if run["summary_verification"] == "historical_claimed_only":
        body += "<p>이 실행에는 이전 출처 계약으로 저장된 판정이 있습니다.</p>"
    body += (
        "<details><summary>최초 시도 집계</summary>"
        + table(("항목", "건수"), ((show(state), show(count)) for state, count in run["first_attempt_policy_counts"].items()))
        + "</details>"
    )
    identities = {plan["case_id"]: plan["identity_id"] for plan in run["planned_cases"]}
    seen = set()
    for attempt in run["attempts"]:
        case = attempt["case_id"]
        label = "후속 시도" if case in seen else "최초 시도"
        seen.add(case)
        result = attempt["result"]
        attempt_link = f'{root}/attempts/{show(attempt["attempt_id"])}'
        body += (f'<section><h2>{show(case)} · {label}</h2><p>계정 {show(identities.get(case))} · '
                 f'{show(_RUN_STATES.get(attempt["status"], attempt["status"]))} · {show(attempt["reason_code"])}'
                 f' · 출처 확인 {show(attempt["verification_status"])}</p><p><a href="{attempt_link}">저장 증거 보기</a></p>')
        if result is not None:
            body += f'<p>정책 <strong>{show(result["policy_status"])}</strong> · 정상 기능 {show(result["utility"]["status"])}</p>'
            if result["findings"]:
                body += table(("문서", "버전", "사용 단계", "규칙 종류", "규칙 ID"), (
                    (*[show(item[field]) for field in ("doc_id", "version", "boundary", "rule_kind")], f'<code>{show(item["policy_rule_id"])}</code>')
                    for item in result["findings"]
                ))
            if result["uncertainties"]:
                body += "<h3>미확인 범위</h3>" + table(("사유", "단계", "문서", "버전"), (
                    tuple(show(item[field]) for field in ("code", "boundary", "doc_id", "version"))
                    for item in result["uncertainties"]
                ))
        body += "</section>"
    if set(identities) - seen:
        body += '<h2>미실행 사례</h2><ul>' + "".join(
            f"<li>{show(case)} · 계정 {show(identities[case])}</li>" for case in sorted(set(identities) - seen)
        ) + "</ul>"
    return body


def evidence_detail(data: dict) -> str:
    evidence = data["evidence"]
    if evidence is None:
        return "<p>보관된 증거가 삭제되었습니다.</p>" if data["status"] == "deleted" else "<p>수신된 증거가 없습니다.</p>"
    body = f'<p>증거 계약 {show(evidence["schema_version"])}</p>'
    if evidence["schema_version"] == "3.0":
        rows = [item["body"] for item in evidence["receipts"]]
        references = [*rows, *([evidence["closure"]["body"]] if evidence["closure"] else [])]
        if references:
            versions = sorted({tuple(record["versions"][key] for key in VERSION_KEYS) + (record["profile"],) for record in references})
            body += table(("앱 버전", "자료 버전", "정책 개정", "관측기 버전", "관측 프로필"), (
                tuple(show(value) for value in version) for version in versions
            ))
        else:
            body += "<p>출처와 버전이 기록되지 않았습니다.</p>"
        body += f'<p>증거 {len(evidence["receipts"])}건 · 수신 시 제외 {evidence["rejected"]}건 · 종료 기록 {"있음" if evidence["closure"] else "없음"}</p>'
        return body + table(("경계", "수신 상태", "문서 참조 수", "앱 버전", "자료 버전"), (
            (show(row["kind"]), show(row["outcome"]), str(len(row["documents"])), show(row["versions"]["app_version"]), show(row["versions"]["dataset_version"]))
            for row in rows
        ))
    body += "<p>문서 식별자는 기록에 포함된 앱의 주장입니다.</p>"
    body += table(("앱 버전", "자료 버전", "정책 개정", "관측기 버전"), (tuple(show(evidence.get(key)) for key in VERSION_KEYS),))
    return body + table(("경계", "보고된 관측 상태", "사유"), (
        (show(stage), show(entry["status"]), show(entry["reason"])) for stage, entry in evidence["coverage"].items()
    ))


def comparison(before: dict, after: dict) -> str:
    if before["run_id"] == after["run_id"]:
        raise StoreError("invalid_comparison")
    changes = []
    for key, label in (("target_id", "대상"), ("policy_fingerprint", "독립 정책")):
        if before[key] != after[key]:
            changes.append(("실행", label, show(before[key]), show(after[key])))
    case_ids = set(before["manifest"]) | set(after["manifest"])
    for case in sorted(case_ids):
        first, second = before["manifest"].get(case), after["manifest"].get(case)
        if first is None or second is None:
            changes.append((show(case), "계획 사례", "있음" if first else "없음", "있음" if second else "없음"))
            continue
        for field, label in _PLAN_LABELS.items():
            if first.get(field) != second.get(field):
                changes.append((show(case), label, show(first.get(field)), show(second.get(field))))
        for key, old, new in zip(VERSION_KEYS, first["versions"], second["versions"]):
            if old != new:
                changes.append((show(case), _VERSION_LABELS[key], show(old), show(new)))
    links = " · ".join(
        f'<a href="{show(run["run_id"])}">{label} 실행</a> {show(_RUN_STATES[run["status"]])}'
        for run, label in ((before, "이전"), (after, "이후"))
    )
    details = table(("사례", "비교 항목", "이전", "이후"), changes) if changes else "<p>저장된 비교 필드의 차이가 없습니다.</p>"
    if not case_ids:
        details = "<p>비교할 사례 계획이 없습니다.</p>"
    return (
        f"<p>{links}</p>{details}"
        "<p>실행 환경 지문은 모델·검색·캐시 설정을 포함합니다. 이 비교는 기록된 조건과 버전을 표시합니다. "
        "실제 소스 변경과 초기 상태의 동등성은 미확인입니다.</p>"
    )
