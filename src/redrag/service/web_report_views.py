"""One escaped report view for all persisted policy families."""

import json
import re
from redrag.service.web_runs import show,table
from redrag.service.web_guidance import finding_guidance,reason_guidance,RECHECK_GUIDANCE
from redrag.service.store import _id,StoreError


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
        return f'<p><a href="/projects/{project}">프로젝트</a> · {original} · <a href="{base}/export.json">JSON 보고서</a> · <a href="{base}/junit.xml">JUnit 보고서</a></p>'
    except (StoreError,KeyError,TypeError,ValueError):
        return '<p>과거 기록의 원본·다운로드 경로를 확인할 수 없습니다.</p>'


def report_view(report):
    source=report['source']
    rows=[];details=''
    for c in report['cases']:
        case_id=show(c['case_id'])
        rows.append((f'<a href="#case-{case_id}">{show(c["family"])} · {case_id}</a>',show(c['identity_id']),show(c['policy_status']),
                     show(c['execution']),show(c['normal_function']),show(c['cleanup'])))
        advice=''
        for finding in c['findings']:
            advice+=f'<p>확인 사실: {show(finding.get("doc_id"))} / {show(finding.get("version"))} · {show(finding.get("boundary"))} · 규칙 {show(finding.get("rule_id",finding.get("policy_rule_id")))}</p>'
            advice+=f'<p>원인 후보: 해당 경계의 권한 집행·자료 조립·재사용 경로를 확인해야 합니다. 대상 소스의 특정 원인은 직접 관측하지 않았습니다.</p><p>수정 방향: {show(finding_guidance(finding.get("boundary")))}</p>'
        for gap in c['uncertainties']:
            label,action=reason_guidance(gap.get('code','unknown'))
            advice+=f'<p>미확인 {show(gap.get("code"))}: {show(label)} · {show(action)}</p>'
        evidence=_case_evidence(report,c)
        facts={k:c[k] for k in ('request_id','attempt_id','request_scope','resources','expectations','required_boundaries','coverage','observations','normal_required','normal_function','cleanup','assurance','evidence_refs')}
        details+=f'<section id="case-{case_id}"><h2>{show(c["family"])} · {case_id}</h2><p>{evidence}</p>{advice}<details open><summary>정책·시도·경계·증거 참조</summary><pre>{show(json.dumps(facts,ensure_ascii=False,indent=2))}</pre></details></section>'
    comparison=''
    if report['comparison']:
        comparison=f'<h2>새 수정 실행과 이전 위반 비교</h2><p>정책·문서·질문·정상 기능·실제 경로·초기 상태·관측 조건을 함께 대조합니다. 반복 수는 새 실행 수입니다.</p><pre>{show(json.dumps(report["comparison"],ensure_ascii=False,indent=2))}</pre>'
    return (_navigation(report)
            +f'<p role="status">저장 결과 · CI 종료 코드 {show(report["gate"]["exit_code"])} · 계획한 필수 사례 {len(report["planned_required"])}건 · 실행 {show(report["execution"])} · 복구 {show(report["cleanup"])}</p>'
            +table(('사례','요청자','정책','실행','정상 기능','복구'),rows)+comparison+details
            +f'<p>{show(RECHECK_GUIDANCE)}</p><details><summary>고정 조건·첫/후속 시도·변환 한계</summary><pre>{show(json.dumps({k:report[k] for k in ("frozen","attempt_history","recorded_summary","conversion_limits","gate")},ensure_ascii=False,indent=2))}</pre></details>')
