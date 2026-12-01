"""One escaped report view for all persisted policy families."""

import json
import re
from urllib.parse import quote
from redrag.service.web_layout import policy_badge
from redrag.service.web_runs import show,table
from redrag.service.web_guidance import finding_guidance,reason_guidance,RECHECK_GUIDANCE
from redrag.service.store import _id,StoreError


_EXECUTION = {
    "queued": "대기", "running": "실행 중", "cancelling": "취소 중", "completed": "완료",
    "failed": "실패", "cancelled": "취소", "interrupted": "중단", "not_executed": "미실행",
}
_CLEANUP = {"confirmed": "복구 확인", "not_applicable": "해당 없음", "required": "복구 필요"}
_CI = {0: "등록 범위 충족", 1: "위반 발견", 2: "검증 미완료"}
_RECHECK = {
    "reproduced": "같은 위반 관측",
    "not_reproduced_in_these_conditions": "이 조건에서 재현되지 않음",
    "not_comparable": "비교 불가",
}


def _record_href(report,record=None,attempt=None):
    """Build only known local routes; historical identifiers are never URLs."""
    try:
        source=report['source']
        project,target,record=(_id(v) for v in (source['project_id'],source['target_id'],record or source['record_id']))
        base=f'/projects/{project}'
        if source['kind']=='run':
            return base+f'/runs/{record}'+(f'/attempts/{_id(attempt)}' if attempt else '')
        base+=f'/connections/{target}'
        if source['kind']=='sequence':return base+f'/state-sequences/{record}'
        if source['kind']=='publication':return base+f'/publication/{record}'
        profile=report['frozen'].get('profile')
        if source['kind']=='source' and type(profile) is str and re.fullmatch('[0-9a-f]{64}',profile):
            return base+f'/observations/{profile}/reviews/{record}'
    except (StoreError,KeyError,TypeError):
        pass
    return None


def _record_link(report,label,record=None,attempt=None):
    href=_record_href(report,record,attempt)
    return f'<a href="{show(href)}">{show(label)}</a>' if href else '<span>과거 기록의 원본 경로를 확인할 수 없습니다.</span>'


def _case_evidence(report,current):
    source=report['source'];kind=source['kind']
    if not current['request_id']:return '저장된 요청 식별자가 없어 원본 증거를 연결할 수 없습니다.'
    expected={'run':'attempt','source':'source_review','publication':'publication_review','sequence':'state_sequence_request'}.get(kind)
    refs=[r for r in current['evidence_refs'] if r['kind']==expected and r['request_id']==current['request_id']
          and r['record_id']==(current['request_scope'].get('run_id') if kind=='source' else source['record_id'])]
    if not refs:return '이 사례에 대응하는 원본 증거 경로를 확인할 수 없습니다.'
    if kind=='run':
        return _record_link(report,'이 시도의 저장 증거',attempt=current['attempt_id']) if current['attempt_id'] else '저장된 시도 식별자가 없습니다.'
    return ' · '.join(_record_link(report,'이 요청의 원본 증거·재검사',r['record_id']) for r in refs)


def _navigation(report):
    try:
        source=report['source'];project,target,record=(_id(source[k]) for k in ('project_id','target_id','record_id'))
        kind=source['kind']
        if kind not in {'sequence','source','publication','run'}:raise ValueError
        base=f'/projects/{project}/reports/{kind}/{record}'
        original=_record_link(report,'원본 실행·시도 보기' if kind=='run' else '원본 검사·증거·재검사')
        return (
            f'<div class="actions">{original}<div class="action-group">'
            f'<a class="button" href="{base}/export.json">JSON 보고서</a>'
            f'<a class="button" href="{base}/junit.xml">JUnit 보고서</a></div></div>'
        )
    except (StoreError,KeyError,TypeError,ValueError):
        return '<p>과거 기록의 원본·다운로드 경로를 확인할 수 없습니다.</p>'


def _case_detail(report, case):
    case_id = show(case["case_id"])
    policy = case["policy_status"]
    violation = ' data-violation="true"' if case["findings"] or policy == "FAIL" else ""
    findings = []
    for finding in case["findings"]:
        boundary = finding.get("boundary")
        rule_id = finding.get("rule_id", finding.get("policy_rule_id"))
        findings.append(
            '<div class="notice finding">'
            f'<p>문서 <code>{show(finding.get("doc_id"))}</code> / 버전 {show(finding.get("version"))}</p>'
            f'<p>사용 단계 <code>{show(boundary)}</code> · 규칙 <code>{show(rule_id)}</code></p>'
            f'<p><strong>수정 방향</strong> {show(finding_guidance(boundary))}</p></div>'
        )
    advice = ""
    if findings:
        advice = '<h3>위반 근거</h3>' + "".join(findings)
        advice += '<p class="muted">수정 방향은 관측된 경계를 기준으로 제시합니다. 대상 앱에서 실제 원인을 확인하세요.</p>'

    gaps = []
    for gap in case["uncertainties"]:
        code = gap.get("code", "unknown")
        label, action = reason_guidance(code)
        gaps.append(f'<li><strong>{show(label)}</strong> <code>{show(code)}</code><p>{show(action)}</p></li>')
    if gaps:
        advice += '<h3>미확인 근거</h3><ul>' + "".join(gaps) + '</ul>'

    facts = {key: case[key] for key in (
        "request_id", "attempt_id", "request_scope", "resources", "expectations", "required_boundaries",
        "coverage", "observations", "normal_required", "normal_function", "cleanup", "assurance", "evidence_refs",
    )}
    return (
        f'<section class="case-panel" id="case-{case_id}" tabindex="-1"{violation}>'
        f'<div class="section-heading"><h2>{show(case["family"])} · {case_id}</h2>{policy_badge(policy)}</div>'
        f'<p>{_case_evidence(report, case)}</p>{advice}'
        '<details><summary>정책·시도·경계·증거 참조</summary>'
        f'<pre>{show(json.dumps(facts, ensure_ascii=False, indent=2))}</pre></details></section>'
    )


def _comparison_view(comparison):
    if comparison is None:
        return ""
    rows = []
    for row in comparison["findings"]:
        finding = row["finding"]
        rows.append((
            show(row["case_id"]), show(finding.get("doc_id")), show(finding.get("version")),
            show(_RECHECK.get(row["status"], row["status"])), show(row["new_execution_count"]),
        ))
    result = table(("사례", "문서", "버전", "비교 결과", "새 실행 수"), rows) if rows else "<p>표시할 사례별 위반 비교가 없습니다.</p>"
    return (
        '<section class="panel"><h2>수정 전후 비교</h2>' + result
        + '<details><summary>비교 조건과 사유 코드</summary>'
        + f'<pre>{show(json.dumps(comparison, ensure_ascii=False, indent=2))}</pre></details></section>'
    )


def report_view(report):
    rows = []
    for case in report["cases"]:
        case_id = show(case["case_id"])
        case_fragment = quote(case["case_id"], safe="")
        execution, cleanup = case["execution"], case["cleanup"]
        normal = {True: "확인", False: "충족 미확인", None: "—"}[case["normal_function"]]
        rows.append((
            f'<a href="#case-{case_fragment}">{show(case["family"])} · {case_id}</a>', show(case["identity_id"]),
            policy_badge(case["policy_status"]), show(_EXECUTION.get(execution, execution)), normal,
            show(_CLEANUP.get(cleanup, cleanup)),
        ))

    gate = report["gate"]
    code = gate["exit_code"]
    execution, cleanup = report["execution"], report["cleanup"]
    highlight = ' data-violation="true"' if code == 1 else ""
    metrics = f"""
      <dl class="metric-strip">
        <div><dt>필수 사례</dt><dd class="metric-value">{len(report["planned_required"])}건</dd></div>
        <div><dt>미완료 필수 사례</dt><dd class="metric-value">{len(gate["incomplete"])}건</dd></div>
        <div><dt>실행 상태</dt><dd class="metric-value">{show(_EXECUTION.get(execution, execution))}</dd></div>
        <div><dt>복구</dt><dd class="metric-value">{show(_CLEANUP.get(cleanup, cleanup))}</dd></div>
        <div><dt>CI 종료 코드</dt><dd class="metric-value"{highlight}>{show(code)} <small>{show(_CI.get(code))}</small></dd></div>
      </dl>"""
    audit = {key: report[key] for key in ("frozen", "attempt_history", "recorded_summary", "conversion_limits", "gate")}
    return (
        _navigation(report) + metrics + '<h2>검사 사례</h2>'
        + table(("사례", "요청자", "정책", "실행", "정상 기능", "복구"), rows)
        + _comparison_view(report["comparison"])
        + "".join(_case_detail(report, case) for case in report["cases"])
        + f'<p>{show(RECHECK_GUIDANCE)}</p><details><summary>고정 조건·첫/후속 시도·변환 한계</summary>'
        + f'<pre>{show(json.dumps(audit, ensure_ascii=False, indent=2))}</pre></details>'
    )
