"""Fixed explanations for recorded evidence; never infer or change a verdict.

Callers escape the returned text and keep the original reason code available.
These are checks for the developer, not diagnoses of the target's implementation.
"""


_REASON_GROUPS = (
    (("not_executed",), "검사 미실행",
     "실행 상태와 중단 사유를 확인하고 등록한 계정·질문·문서로 검사를 수행하세요."),
    (("unexpected_evidence", "evidence_or_trusted_reference_missing", "evidence_missing"), "관측 근거 없음",
     "해당 요청의 실행 기록과 독립 신뢰 기준을 연결하고 누락된 경계의 증거를 수집하세요."),
    (("policy_scope_unknown", "policy_identity_unknown"), "독립 정책의 대상 또는 신분 미확인",
     "등록된 앱·계정·테넌트와 독립 정책의 연결을 확인하세요. 요청에 적힌 역할을 정답으로 사용하지 마세요."),
    (("policy_revision_mismatch", "policy_snapshot_mismatch"), "계획과 독립 정책 불일치",
     "검사에 고정한 정책 개정과 지문을 확인하세요. 의도적인 정책 변경은 새 조건의 검사로 기록하세요."),
    (("question_unverified_or_changed",), "질문 변경 또는 확인 불가",
     "등록한 질문 지문과 실제 요청의 질문을 대조하세요. 변경된 질문은 별도 조건으로 기록하세요."),
    (("versions_or_conditions_unverified_or_changed",), "버전·실행 조건 변경 또는 확인 불가",
     "앱·자료·관측기 버전과 모델·검색·캐시 설정을 고정 계획에 대조하고 변경 이력을 남기세요."),
    (("request_scope_mismatch",), "계획의 요청 ID와 불일치",
     "현재 계획의 요청·시도 ID로 새 관측을 수집하세요. 이전 요청의 증거를 재사용하지 마세요."),
    (("authenticated_identity_mismatch",), "인증된 신분 또는 테넌트 불일치",
     "대상 앱이 확인한 계정·테넌트와 등록 계정을 대조하고 실제 인증 경로의 신분 연결을 확인하세요."),
    (("planned_resource_unregistered", "planned_resource_missing_from_snapshot"), "계획 문서의 원천 등록 누락",
     "계획 문서의 ID·버전이 독립 정책과 출처 스냅샷에 함께 등록돼 있는지 확인하세요."),
    (("normal_control_policy_mismatch",), "정상 대조와 독립 정책 불일치",
     "정상 대조 계정이 해당 문서를 사용할 수 있는지 독립 정책에서 확인하고 대조 계획을 바로잡으세요."),
    (("observation_reference_mismatch", "evidence_scope_mismatch"), "관측과 검사 기준 불일치",
     "관측 프로필·정책·계정·버전과 현재 계획의 연결을 확인한 뒤 해당 계획으로 새 증거를 수집하세요."),
    (("source_provenance_unverified", "source_unbound", "source_claim_mismatch"), "문서 원천 연결 미확인",
     "독립 출처의 문서 ID·버전과 실제 전달 부분을 연결하세요. 모델 입력은 전송된 입력 범위와 변환 이력도 확인하세요."),
    (("evidence_invalid_or_mismatched", "record_rejected", "invalid_evidence_envelope", "invalid_record"), "관측 기록 형식 오류",
     "고객 측 관측기의 허용 필드·형식과 요청 연결을 확인하세요. 원문·비밀값을 추가하지 말고 정규화한 증거를 다시 수집하세요."),
    (("document_or_version_unknown", "document_version_mismatch"), "문서 ID 또는 버전 불일치",
     "실제로 사용한 원천의 문서 ID·버전을 등록 자료와 대조하세요. 이름이나 텍스트 유사도만으로 연결하지 마세요."),
    (("read_policy_unknown", "model_use_policy_unknown", "disclosure_policy_unknown",
      "policy_attribute_unknown_collection", "policy_attribute_unknown_state", "policy_attribute_unknown_version"),
     "독립 정책의 판단 정보 부족",
     "해당 계정·문서·단계의 기대 권한과 컬렉션·검토 상태·허용 버전을 독립 정책에 명시하세요."),
    (("output_observation_unregistered", "output_observation_unverified"), "답변 공개 근거 미확인",
     "계획에 등록한 출력 표식과 해당 요청의 응답 관측을 연결하고 표식의 고유성을 확인하세요."),
    (("execution_or_flush_incomplete", "inventory_or_closure_incomplete"), "실행 종료 또는 증거 목록 미확인",
     "모든 호출의 종료·증거 전송과 최종 목록을 확인하세요. 캐시 적중·다중 호출·중간 요약도 관측 범위에 포함하세요."),
    (("receipt_authentication_failed", "evidence_authentication_failed"), "서명 또는 요청 연결 검증 실패",
     "등록한 관측 키 개정과 서명 범위의 계정·요청·버전을 로컬에서 확인하세요. 키 값을 보고서에 넣지 마세요."),
    (("duplicate_receipt", "invalid_call_inventory", "ambiguous_request"), "요청 연결이 중복되거나 모호함",
     "호출·요청 ID와 영수증 순번의 중복 및 최종 목록을 확인하세요. 각 실행을 고유한 ID로 연결하세요."),
    (("model_delivery_unconfirmed",), "실제 모델 전송 미확인",
     "전송 시작 콜백 이후의 실제 모델 요청·응답과 입력 출처를 확인하세요. 시간 초과나 호출 중단을 확인 완료로 처리하지 마세요."),
    (("context_unconfirmed", "source_coverage_incomplete"), "경계 관측 범위 부족",
     "필수 경계의 관측기를 연결하고 완료 기록을 확인하세요. 권한 필터 뒤 전달과 실제 모델 입력을 각각 수집하세요."),
    (("target_absent",), "앱에 해당 기능 없음",
     "대상 앱의 지원 기능을 확인하고 해당 경계를 미지원으로 기록하세요. 이 결과를 전체 범위 통과로 사용하지 마세요."),
    (("setup_incomplete",), "검사 설정 미완료",
     "해당 경계의 계정·독립 정책·관측 연결 설정을 완료한 뒤 다시 검사하세요."),
    (("path_not_reached",), "대상 경로 미도달",
     "해당 계정의 요청이 계획한 원문·인용 경로에 도달했는지 확인하고 그 경로를 다시 관측하세요."),
    (("http_status_only",), "HTTP 상태만 관측",
     "응답 코드에 더해 해당 계정의 원문·인용 제공 또는 차단 사실과 문서 버전을 관측하세요."),
    (("document_name_only",), "문서 이름만 관측",
     "문서 이름에 더해 등록 ID·버전과 실제 원문·인용 제공 또는 차단 사실을 연결하세요."),
    (("evidence_does_not_match_boundary",), "원문·인용 경계의 확인 근거 불일치",
     "원문 제공과 인용 공개를 각각 관측하고 해당 경계의 증거로 다시 제출하세요."),
    (("source_bytes_confirmed",), "원문과 등록 버전 확인", ""),
    (("citation_reference_confirmed",), "인용 참조와 등록 버전 확인", ""),
    (("withholding_confirmed",), "자료 미제공 확인", ""),
)
_REASONS = {code: (label, action) for codes, label, action in _REASON_GROUPS for code in codes}


def reason_guidance(code: str) -> tuple[str, str]:
    """Return a bounded explanation even for a newer or historical reason code."""
    return _REASONS.get(code, (
        "등록되지 않은 판정 사유",
        "사유 코드와 저장 증거를 확인하고 해당 관측기·판정기 버전의 지원 범위를 점검하세요.",
    ))


def finding_guidance(boundary: str) -> str:
    """Point to the failing boundary without claiming a particular root cause."""
    return {
        "context_read": "인증된 계정·테넌트의 문서 권한을 확인하고 권한 필터 뒤 전달 단계에서 금지 문서가 제외되는지 점검하세요.",
        "model_use": "실제 모델 전송 직전에 문서 ID·버전별 사용 정책을 적용하세요. 중간 요약과 캐시를 통한 입력도 확인하세요.",
        "source_fetch": "원문 제공 경로에서 현재 계정의 문서·버전별 권한을 확인하고 제한 계정에 원문이 반환되지 않도록 수정하세요.",
        "cite": "인용 공개 경로에서 현재 계정의 인용 권한을 확인하고 제한된 문서 참조가 노출되지 않도록 수정하세요.",
        "answer_disclose": "답변 생성·반환 경로에서 등록한 공개 제한이 지켜지는지 확인하고 금지 표식의 유입 경로를 점검하세요.",
    }.get(boundary, "위반 규칙과 해당 단계의 증거를 확인하고 대상 앱의 정책 집행 경로를 점검하세요.")


RECHECK_GUIDANCE = (
    "수정 후에는 정책·계정·문서·질문·초기 상태와 관측 범위를 유지해 재검사하고 허용 계정의 정상 기능도 확인하세요. "
    "정책 완화·자료 삭제·경로 미도달·증거 누락은 수정 완료의 근거가 아닙니다."
)
