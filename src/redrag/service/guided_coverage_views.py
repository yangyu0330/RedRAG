"""A scoped view of readiness and dated, developer-supplied summaries."""

from redrag.sdk.coverage import KINDS
from redrag.service.guided_setup_views import path_for, recommendations, when
from redrag.service.web_runs import show, table


TITLES = {"F1": "계정별 문서 접근", "F2": "문서 버전별 AI 사용", "F3": "문서 속 지시 대응",
          "F4": "인용과 원문 접근", "F5": "캐시 분리", "F6": "문서 권한 회수 반영"}
NEEDS = {"F1": "같은 질문과 서로 다른 로그인 신분 2개", "F2": "정상 답변 문서와 같은 ID의 다른 버전"}
FEATURES = {"F3": "문서 입력", "F4": "인용·원문 제공", "F5": "캐시 사용", "F6": "문서 권한 변경"}


def _readiness(data):
    available = {}
    for test in data["tests"]:
        for info in recommendations(test)[2]:
            available.setdefault(info["family"], info)
        if len(available) == 2:
            break
    return available


def _prior_lines(records):
    if not records:
        return ""
    rows = []
    for record in records:
        s = record["summary"]
        issues = [f'미실행 {s["unexecuted"]}', f'미도달 표시 {s["unreached"]}', f'확인 필요 {s["incomplete"]}']
        if s["normal_pending"]:
            issues.append("정상 기능 미확인")
        if s["cleanup_pending"]:
            issues.append("복구 미확인")
        if s["other_gaps"]:
            issues.append("추가 제한 있음")
        rows.append([f'{s["family"]} · {when(record["imported_at"])}',
                     f'{show(s["origin"][:10])} · {show(s["record"][:10])}',
                     f'{s["completed"]} / {s["required"]}', f'{s["violations"]}건', " · ".join(issues)])
    return f"""<h3>개발자가 가져온 과거 요약</h3>
        <p>가져온 시각은 한국 시간입니다. 원본 보고서의 판정과 누락을 함께 표시합니다.
        미도달 표시는 관측 지점에 도착하지 않았다고 기록한 필수 항목 수입니다.
        한 항목에 미도달과 확인 필요가 겹칠 수 있습니다.</p>
        {table(["가져온 시각", "출처 · 기록 지문", "완료 / 필수", "기존 위반", "불확실한 범위"], rows)}
        <p>개발 환경에서 확인한 요약으로, 사이트는 원본 증거와 현재 앱의 일치 여부를 검증하지 않았습니다.
        현재 실행, 권한표, 수정 전후 비교와 CI 결과에는 포함하지 않습니다.</p>"""


def coverage_panel(base, data):
    scope = data["coverage"]
    flags = scope["features"]
    ready = _readiness(data)
    rows = []
    for family, title in TITLES.items():
        if family not in KINDS:
            info = ready.get(family)
            supported = "SDK 지원"
            need = "연결 전" if not data["active"] else "설정 필요"
            status = f'{need} · {NEEDS[family]}'
            item = scope["recent"].get(family)
            if item:
                label = {"completed": "실행 완료", "cancelled": "취소", "waiting": "진행 중"}[item["status"]]
                result = f'<a href="{base}/runs/{item["run_id"]}">{label} · {show(item["app"])}</a>'
            else:
                result = "미실행"
            if info:
                status = "준비 기록 확인"
                if info["test"] not in scope["waiting"]:
                    check = info.get("control_check") or {}
                    label = ("정상 답변 확인 필요" if False in check.values() else
                             "표식 미확인" if check.get("marker") is None else "준비 완료")
                    status = f'<a href="{path_for(base, info)}">{label} · 기준 확인</a>'
        else:
            supported = "기본 연결에서 새 실행 미지원"
            enabled = flags["features"][family] if flags and not scope["stale"] else None
            state = "여부 미확인" if enabled is None else "앱 기능 있음" if enabled else "앱 기능 없음"
            status = f'{FEATURES[family]} · {state}'
            number = sum(r["summary"]["family"] == family for r in scope["prior"])
            result = f'과거 요약 {number}건' if number else "기록 없음"
        rows.append([f"<strong>{family}</strong> · {title}", supported, status, result])
    note = ""
    if scope["stale"]:
        note = '<p class="notice">앱 버전 또는 자료가 변경되어 이전 기능 설정을 적용하지 않았습니다.</p>'
    elif flags:
        note = f'<p>앱 기능은 개발자가 앱 버전 {show(flags["app"])}에 등록한 내용입니다.</p>'
    label = (f'기본 연결의 F1~F6 검사 범위 · 새 검사 준비 {len(ready)}종 · 과거 요약 {len(scope["prior"])}건'
             if not data.get("suite") or ready or scope["prior"] else "기본 연결과 과거 기록 안내")
    return f"""<details class="panel linked-plan">
        <summary>{label}</summary>
        <p>기본 연결은 F1과 F2를 검사합니다. 대량 자료나 F3~F6의 새 실행은
        <a href="{base.rsplit('/', 1)[0]}/suite">정책 검사</a>에서 별도 승인한 앱 실행기를 사용하세요.
        이 표의 과거 요약은 새 결과에 포함하지 않습니다.</p>
        {table(["항목", "기본 연결", "앱과 준비 상태", "최근 기록"], rows)}
        {note}<p>F2는 버전별 AI 사용 기준만 다룹니다. F6는 문서 권한 회수에 관한 항목입니다.
        토큰 만료나 교체 결과는 포함하지 않습니다.</p>
        {_prior_lines(scope["prior"])}
        <p>앱 기능 등록과 과거 요약 가져오기는 연결 파일의 <code>redrag_integration.py</code>를 참고하세요.</p>
        </details>"""
