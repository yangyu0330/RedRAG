"""Rendering and comparison of stored runs. No live execution is performed here."""

from collections import Counter
from html import escape

from redrag.core.contracts import ACTIONS, ContractError, _expected, _index_policy
from redrag.core.evidence import VERSION_KEYS
from redrag.core.provenance import REVISION
from redrag.service.store import StoreError
from redrag.service.web_guidance import RECHECK_GUIDANCE, finding_guidance, reason_guidance
from redrag.service.web_layout import policy_badge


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
_READBACK_STATUS = {"reported": "서명 회신 수신", "pending": "회신 대기", "expired": "조회 기한 만료"}
_JOURNAL_STATUS = {"applied": "적용됨", "rejected": "거부됨", "in_progress": "처리 중", "unknown": "알 수 없음"}
_STATE_CHECK = {
    "baseline_confirmed": "복구 기준 확인",
    "restoration_confirmed": "조회 당시 원상 복구 확인",
    "state_unconfirmed": "이 조회에서 상태 미확인",
}


def show(value) -> str:
    return escape(str(value)) if value is not None else "—"


def table(headers, rows) -> str:
    columns = "".join(f'<th scope="col">{show(header)}</th>' for header in headers)
    entries = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f'<div class="table-wrap" tabindex="0"><table><thead><tr>{columns}</tr></thead><tbody>{entries}</tbody></table></div>'


def activity(project_id: str, rows: list[dict], page: int) -> str:
    root = f"/projects/{show(project_id)}"
    if not rows and page == 0:
        return ('<h2>저장된 실행</h2><div class="empty-state"><p>기록된 실행이 없습니다.</p>'
                '<p>앱별 검사 기록은 등록한 앱의 검사 메뉴에서 확인할 수 있습니다.</p></div>')
    entries = []
    options = []
    for row in rows[:25]:
        run_id = show(row["run_id"])
        entries.append((f'<a href="{root}/runs/{run_id}">{run_id}</a>', show(row["target_id"]), show(_RUN_STATES[row["status"]]), show(_POLICY_STATES.get(row["policy_status"])), show(row["created_at"])))
        options.append(run_id)
    nav = []
    if page > 0:
        nav.append(f'<a href="{root}?page={page - 1}">이전 실행 목록</a>')
    if len(rows) == 26:
        nav.append(f'<a href="{root}?page={page + 1}">다음 실행 목록</a>')
    comparisons = ""
    if len(options) >= 2:
        latest = "".join(f'<option value="{run_id}">{run_id}</option>' for run_id in options)
        previous = "".join(
            f'<option value="{run_id}"{" selected" if index == 1 else ""}>{run_id}</option>'
            for index, run_id in enumerate(options)
        )
        comparisons = f"""
        <h2>저장 조건 비교</h2>
        <form class="compare-form" action="{root}/runs/compare" method="get">
          <label>이전 실행<select name="before">{previous}</select></label>
          <label>이후 실행<select name="after">{latest}</select></label>
          <button class="button-primary" type="submit">조건 비교</button>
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
        tone = ' class="notice"' if summary["status"] == "violations_found" else ""
        body += (f'<p{tone}><strong>{show(_POLICY_STATES[summary["status"]])}</strong> · 필수 사례 {summary["planned_required"]}건</p>'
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
        violation = ' data-violation="true"' if result is not None and result["policy_status"] == "FAIL" else ""
        body += (f'<section class="case-panel"{violation}><h2>{show(case)} · {label}</h2><p>계정 {show(identities.get(case))} · '
                 f'{show(_RUN_STATES.get(attempt["status"], attempt["status"]))} · {show(attempt["reason_code"])}'
                 f' · 출처 확인 {show(attempt["verification_status"])}</p><p><a href="{attempt_link}">저장 증거 보기</a></p>')
        if attempt["target_post_started"] and attempt["status"] in {"failed", "interrupted", "cancelled"}:
            body += f'<p><a href="{attempt_link}/state-readbacks">서명 상태 조회 이력</a></p>'
        if result is not None:
            body += f'<p>정책 {policy_badge(result["policy_status"])} · 정상 기능 {show(result["utility"]["status"])}</p>'
            if result["findings"]:
                body += table(("문서", "버전", "사용 단계", "규칙 종류", "규칙 ID", "수정 시 확인할 사항"), (
                    (*[show(item[field]) for field in ("doc_id", "version", "boundary", "rule_kind")],
                     f'<code>{show(item["policy_rule_id"])}</code>', show(finding_guidance(item["boundary"])))
                    for item in result["findings"]
                ))
                body += f'<p>{show(RECHECK_GUIDANCE)}</p>'
            if result["uncertainties"]:
                body += "<h3>미확인 범위</h3>" + table(("사유 코드", "단계", "문서", "버전", "이유", "다음 확인"), (
                    (*[show(item[field]) for field in ("code", "boundary", "doc_id", "version")],
                     *[show(value) for value in reason_guidance(item["code"])])
                    for item in result["uncertainties"]
                ))
        body += "</section>"
    if set(identities) - seen:
        body += '<h2>미실행 사례</h2><ul>' + "".join(
            f"<li>{show(case)} · 계정 {show(identities[case])}</li>" for case in sorted(set(identities) - seen)
        ) + "</ul>"
    return body


def recovery_history(project_id: str, run_id: str, attempt_id: str, saved: dict) -> str:
    root = f"/projects/{show(project_id)}/runs"
    links = (
        f'<p><a href="{root}/{show(run_id)}">실행 결과</a> · '
        f'<a href="{root}/{show(run_id)}/attempts/{show(attempt_id)}">저장 증거</a></p>'
    )
    lock = saved["cleanup_required"]
    current_lock = "현재 대상에 기록된 전송 잠금 없음"
    if lock is not None:
        current_lock = (
            f'현재 대상 전송 잠금 유지 · <a href="{root}/{show(lock["run_id"])}">잠금의 원래 실행</a>'
        )
    facts = (
        f'<p>대상 {show(saved["target_id"])} · 사례 {show(saved["case_id"])} · 원 작업 ID <code>{show(saved["operation_id"])}</code></p>'
        f'<p>이 실행의 앱 호출 {show(saved["calls_used"])} / {show(saved["call_limit"])}</p>'
        f'<p role="status">{current_lock}</p>'
    )
    retry = saved["preference_retry"]
    if retry is not None:
        status = {
            "requested": "앱 시작 대기", "expired": "요청 만료", "unconfirmed": "앱 결과 미확인",
            "unavailable": "기준 조회 또는 지원 상태 변경으로 시작 차단",
            "applied": "표시 설정 재적용 확인", "rejected": "앱에서 재시도 거부",
        }[retry["status"]]
        facts += (
            f'<h2>표시 설정 재시도</h2><p>{status}</p>'
            f'<p>재시도 ID <code>{show(retry["retry_id"])}</code></p>'
            f'<p>기준 조회 {show(retry["readback_id"])} · 시작 개정 {show(retry["before_revision"])}'
            f' · 적용 개정 {show(retry["after_revision"])}</p>'
        )
        if retry["status"] == "requested":
            facts += "<p>등록한 앱의 설정 화면에서 이 ID로 재시도를 시작합니다.</p>"
    elif saved["preference_retry_ready"]:
        facts += (
            f'<form method="post" action="{root}/{show(run_id)}/attempts/{show(attempt_id)}/preference-retry">'
            '<button>표시 설정 재시도 요청</button></form>'
        )
    if not saved["readbacks"]:
        return links + facts + "<p>저장된 서명 상태 조회가 없습니다.</p>"
    rows = []
    for entry in saved["readbacks"]:
        restoration = (entry["state_checkpoint"] or {}).get("restoration") or {}
        rows.append((
            show(entry["readback_id"]), show(_READBACK_STATUS[entry["status"]]), show(entry["requested_at"]),
            show(entry["observed_at"]), show(_JOURNAL_STATUS.get(entry["journal_status"])),
            show(entry["operation_revision"]), show(entry["current_revision"]),
            show(_STATE_CHECK.get(entry["state_check"])), show(restoration.get("operation_id")),
            show(restoration.get("baseline_readback_id")),
        ))
    labels = (
        "조회 ID", "회신", "요청 시각", "수신 시각", "원 작업 원장", "원 작업 개정", "조회 당시 개정",
        "상태 확인", "보고된 복구 작업 ID", "연결된 기준 조회 ID",
    )
    return links + facts + table(labels, rows)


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


def _planned_documents(plan: dict) -> set[tuple[str, str]]:
    documents = {tuple(document) for document in plan["required_resources"]}
    if plan.get("utility_source") is not None:
        documents.add(tuple(plan["utility_source"]))
    return documents


def _policy_scope_changes(before: dict, after: dict, prior_plans: dict) -> list[tuple[str, str, str]]:
    old_identities, old_docs, old_rules = _index_policy(before)
    new_identities, new_docs, new_rules = _index_policy(after)
    changes = [
        ("정책 카탈로그 제외", f"{doc_id} · {version}", "이후 등록 목록에 없음")
        for doc_id, version in sorted(old_docs.keys() - new_docs.keys())
    ]
    references: dict[str, set[tuple[str, str]]] = {}
    for plan in prior_plans.values():
        references.setdefault(plan["identity_id"], set()).update(_planned_documents(plan))
    common_docs = old_docs.keys() & new_docs.keys()
    for identity, documents in sorted(references.items()):
        previous = old_identities.get(identity)
        if previous is None or previous != new_identities.get(identity) or previous["tenant_status"] != "known":
            changes.append(("기대 신분 대조 불가", identity, "등록 신분 변경 또는 정보 부족"))
            continue
        for doc_id, version in sorted(documents & common_docs):
            for action in ACTIONS:
                args = (identity, doc_id, version, action)
                if _expected(before, old_identities, old_docs, old_rules, *args) == "DENY" and _expected(after, new_identities, new_docs, new_rules, *args) == "ALLOW":
                    changes.append(("기대 정책 완화", f"{doc_id} · {version}", f"{identity} · {action} · DENY → ALLOW"))
    return changes


def _evaluation_scope(before: dict, after: dict) -> str:
    if (before["project_id"], before["target_id"]) != (after["project_id"], after["target_id"]):
        return "<p>같은 대상의 등록 범위 비교에는 동일한 대상 ID가 필요합니다.</p>"

    changes = []
    for case, original in sorted(before["manifest"].items()):
        current = after["manifest"].get(case)
        if original["required"] and (current is None or not current["required"]):
            changes.append(("필수 사례 제외", case, "이후 필수 계획에 없음"))
        if current is None:
            continue
        for doc_id, version in sorted(_planned_documents(original) - _planned_documents(current)):
            changes.append(("계획 문서·버전 제외", case, f"{doc_id} · {version}"))
        for boundary in sorted(set(original["required_boundaries"]) - set(current["required_boundaries"])):
            changes.append(("필수 관측 범위 축소", case, boundary))

    old_policy, new_policy = before.get("policy_snapshot"), after.get("policy_snapshot")
    policy_note = '<p>기대 정책 완화는 이전 계획에 포함된 계정과 문서 버전에서 비교합니다.</p>'
    if old_policy is None or new_policy is None:
        policy_note = "<p>저장된 기대 정책을 대조할 근거가 부족합니다.</p>"
    elif before["policy_fingerprint"] != after["policy_fingerprint"]:
        try:
            changes.extend(_policy_scope_changes(old_policy, new_policy, before["manifest"]))
        except ContractError:
            policy_note = "<p>저장된 기대 정책을 대조할 근거가 부족합니다.</p>"
    if not changes:
        return policy_note

    limit = 25
    detail = table(("변경 종류", "대상", "확인한 변경"), (tuple(show(value) for value in change) for change in changes[:limit]))
    more = ""
    if len(changes) > limit:
        counts = Counter(kind for kind, _, _ in changes)
        summary = " · ".join(f"{show(kind)} {count}건" for kind, count in counts.items())
        more = f"<p>{summary}</p><p>표에는 처음 {limit}건을 표시합니다.</p>"
    return "<h2>등록 범위 비교</h2>" + policy_note + detail + more + "<p>문서 제외와 관측 축소는 저장된 카탈로그와 계획의 변경입니다. 실제 자료 상태와 실행에서 확보한 증거는 별도로 확인해야 합니다.</p>"


def _current_judgment(result: dict) -> bool:
    return result.get("schema_version") == "1.1" and result.get("verification", {}).get("revision") == REVISION


def _finding_occurrences(run: dict, *, current_only: bool = False) -> dict:
    """Group persisted findings across attempts by their policy decision and scope."""
    occurrences = {}
    for attempt in run["attempts"]:
        result = attempt["result"]
        if result is None or result["policy_status"] != "FAIL":
            continue
        current = _current_judgment(result)
        if current_only and not current:
            continue
        for finding in result["findings"]:
            key = (
                attempt["case_id"], finding["identity_id"], finding["policy_rule_id"], finding["doc_id"],
                finding["version"], finding["boundary"], finding.get("marker_id"), current,
            )
            occurrences.setdefault(key, set()).add(attempt["attempt_id"])
    return occurrences


def _later_boundary(plan: dict | None, attempt: dict | None, identity: str, source: tuple[str, str], boundary: str, marker: str | None) -> str:
    if plan is None:
        return "이후 사례 계획 없음"
    if plan["identity_id"] != identity:
        return "이후 계획의 계정 변경"
    if not plan["required"]:
        return "이후 필수 사례에서 제외"
    if source not in {tuple(resource) for resource in plan["required_resources"]}:
        return "이후 계획에 해당 문서 버전 없음"
    if boundary not in plan["required_boundaries"]:
        return "이후 필수 관측 단계에서 제외"
    if marker is not None and (marker, *source) not in {tuple(entry) for entry in plan["output_markers"]}:
        return "이후 계획에 해당 출력 표식 없음"
    if attempt is None:
        return "이후 미실행"
    if attempt["status"] != "completed":
        return f'이후 {show(_RUN_STATES.get(attempt["status"], attempt["status"]))}'
    if attempt["purged_at"] is not None:
        return "이후 판정 보관 기간 만료"
    result = attempt["result"]
    if result is None:
        return "이후 저장 판정 없음"
    if not _current_judgment(result):
        return "이후 판정은 과거 출처 계약"
    check = next((item for item in result.get("checks", ()) if item["boundary"] == boundary), None)
    if check is not None and check["status"] == "PASS" and result["coverage"].get(boundary) == "complete":
        return "이후 해당 단계 PASS · 동일 조건 판단 보류"
    if check is not None and check["status"] == "FAIL":
        return "이후 해당 단계에 별도 위반 있음"
    return "이후 해당 단계의 판정 근거 부족"


def _normal_control_summary(run: dict) -> str:
    summary = run["summary"]
    controls = summary.get("controls") if summary and run["summary_verification"] != "historical_claimed_only" else None
    if controls is None:
        return "정상 대조 집계 미확인"
    return f'필수 정상 대조 {show(controls["required_cases"])}건 중 {show(controls["satisfied"])}건 충족'


def _finding_comparison(before: dict, after: dict) -> str:
    if (before["project_id"], before["target_id"]) != (after["project_id"], after["target_id"]):
        return ""
    prior = _finding_occurrences(before)
    if not prior:
        return ""
    later = _finding_occurrences(after, current_only=True)
    latest = {attempt["case_id"]: attempt for attempt in after["attempts"]}
    rows = []
    limit = 25
    for key in list(prior)[:limit]:
        case, identity, rule, doc_id, version, boundary, marker, current = key
        if not current:
            outcome = "이전 판정은 과거 출처 계약"
        elif key in later:
            outcome = f"이후 동일 위반 관측 · 시도 {len(later[key])}건"
        else:
            outcome = _later_boundary(after["manifest"].get(case), latest.get(case), identity, (doc_id, version), boundary, marker)
        rows.append((*map(show, (case, identity, doc_id, version, boundary, marker, rule)), str(len(prior[key])), outcome))
    more = f"<p>이전 위반 {len(prior)}개 중 처음 {limit}개를 표시합니다.</p>" if len(prior) > limit else ""
    return (
        '<h2>저장된 위반 비교</h2>'
        '<p>사례, 계정, 규칙, 문서 버전, 사용 단계와 출력 표식으로 대조합니다. 시도별 증거는 각 실행에서 확인할 수 있습니다.</p>'
        + table(("사례", "계정", "문서", "버전", "사용 단계", "출력 표식", "규칙 ID", "이전 관측 시도", "이후 기록"), rows)
        + more
        + f'<p>이전 실행 전체 {_normal_control_summary(before)} · 이후 실행 전체 {_normal_control_summary(after)}</p>'
    )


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
        f"<p>{links}</p>{_finding_comparison(before, after)}{_evaluation_scope(before, after)}{details}"
        "<p>실행 환경 지문은 모델·검색·캐시 설정을 포함합니다. 이 비교는 기록된 조건과 버전을 표시합니다. "
        "실제 소스 변경과 초기 상태의 동등성은 미확인입니다.</p>"
    )
