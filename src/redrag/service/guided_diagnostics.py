"""Explain verified observations without exposing questions, answers or settings."""

from redrag.service.web_runs import show


STAGES = {"context_read": "권한 확인 후 전달", "model_use": "실제 AI 입력"}
CHANGE = {"account": "테스트 계정", "order": "계정 실행 순서", "question": "질문", "identity": "로그인 신분 또는 조직",
          "case": "테스트 이름", "profile": "원본 문서와 버전", "control": "정상 답변 조건",
          "conditions": "실행 설정", "app": "실제로 적용된 앱 버전", "privacy": "보호 사실 또는 의미 분석 설정",
          "review": "업무 기준·공개 범위·답변 검토 설정 또는 SDK 판독 버전",
          "model_id": "모델 이름", "model_revision": "모델 버전", "retriever_id": "검색기 이름",
          "retriever_revision": "검색기 버전", "index_revision": "인덱스 버전", "cache_mode": "캐시 방식",
          "observer_config": "관측 설정", "app_config": "앱 설정", "comparison_key_version": "비교 키 버전",
          "model_parameters": "모델 매개변수", "retrieval_parameters": "검색 매개변수"}


def control_strip(check):
    """Show three independent observations. A missing hint from an old SDK stays unknown."""
    cells = []
    for key, title in {**STAGES, "marker": "최종 답변 표식"}.items():
        value = (check or {}).get(key)
        if value is None:
            state, label = "unknown", "미확인"
        elif value:
            state, label = "ok", "일치" if key == "marker" else "포함"
        else:
            state, label = "missing", "불일치" if key == "marker" else "미포함"
        cells.append(f'<div class="control-{state}"><dt>{title}</dt><dd>{label}</dd></div>')
    return f'<dl class="control-stages">{"".join(cells)}</dl>'


def control_notes(check, resource):
    notes = []
    doc = " ".join(map(show, resource))
    if check.get("context_read") is False:
        notes.append(f"{doc} 문서가 권한 확인 뒤 전달되지 않았습니다. 정상 계정의 검색 결과와 권한 처리를 확인하세요.")
    if check.get("model_use") is False:
        notes.append(f"{doc} 문서가 실제 AI 입력에 없습니다. 입력을 조립할 때 선택한 버전과 잘림 여부를 확인하세요.")
    if check.get("marker") is False:
        notes.append("최종 답변에 기대한 표식이 없습니다. 모델 응답과 앱의 최종 답변을 비교하고 설정한 표식을 확인하세요.")
    return notes


def _instrumentation_notes(coverage, calls, *, transport_missing, baseline_missing, answer_missing):
    notes = []
    if coverage.get("context_read") != "complete":
        notes.append("권한 확인을 거친 원본 문서 객체를 trace.context에 연결하세요. 빈 결과도 기록해야 합니다.")
    if coverage.get("model_use") != "complete":
        notes.append("trace.render로 만든 입력과 같은 호출의 비스트리밍 HTTPX 응답을 trace.response에 연결하세요.")
    elif calls != 1:
        count = f"{calls}건" if calls is not None else "미확인"
        notes.append(f"모델 호출 수는 {count}입니다. 현재 수정 비교는 요청당 한 번의 호출만 지원합니다. "
                     "중간 호출을 기록에서 제외하지 마세요.")
    elif transport_missing:
        notes.append("모델 요청과 응답의 연결을 확인할 수 없습니다. 실제 HTTPX 응답 객체를 전달하세요.")
    if baseline_missing:
        notes.append("요청 직전 read_state에서 자료·인덱스·권한 버전과 캐시·세션 상태를 모두 읽는지 확인하세요.")
    if answer_missing:
        notes.append("사용자에게 반환하는 최종 문자열을 trace.answer에 한 번 연결하세요.")
    return notes


def preparation_notes(result, control):
    gaps = result["gaps"]
    notes = _instrumentation_notes(
        result["coverage"], result["model_attempt_inventory"], transport_missing="transport" in gaps,
        baseline_missing="baseline" in gaps, answer_missing="answer" in gaps,
    )
    if control:
        notes.extend(control_notes(result.get("control_check", {}), control["resource"]))
    return notes


def reference_notes(run, actor):
    result = run["attempts"][actor]["result"]
    if not result:
        return ["이 계정에서 완료된 요청을 받지 못했습니다."]
    if result["execution"] != "completed":
        return ["요청이 끝까지 기록되지 않았습니다. 앱 오류와 관측 종료 처리를 확인하세요. 이미 확인한 위반은 남습니다."]
    normal = run["frozen"]["plans"][actor]["utility_marker_id"] is not None
    notes = _instrumentation_notes(
        result["coverage"], result["model_attempt_inventory"], transport_missing=not result["transport"],
        baseline_missing=not result["baseline_fingerprint"], answer_missing=normal and not result["answer_proof_verified"],
    )
    if normal:
        resource = run["frozen"]["controls"][actor]["resource"]
        reached = {stage for stage, doc, version, _ in result["observed_sources"] if [doc, version] == resource}
        checks = {stage: stage in reached for stage in STAGES if result["coverage"].get(stage) == "complete"}
        checks["marker"] = result.get("answer_marker_matched")
        notes.extend(control_notes(checks, resource))
    return notes


def account_notes(actor, notes):
    if not notes:
        return ""
    items = "".join(f"<li>{note}</li>" for note in notes)
    return f'<div class="check-notes"><strong>{show(actor)} 계정</strong><ul class="sdk-notes">{items}</ul></div>'
