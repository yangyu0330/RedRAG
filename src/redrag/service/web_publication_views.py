"""Owner views for a prior source and citation capture."""

import json

from redrag.service.web_observations import PAGE_SIZE
from redrag.service.web_publication_reviews import CONTROL_FIELDS
from redrag.service.web_runs import show, table


_BOUNDARY = {"source_fetch": "원문", "cite": "인용"}
_STATUS = {
    "awaiting": "증거 제출 대기", "expired": "제출 기한 만료", "scope_satisfied": "계획 범위 통과",
    "incomplete": "판정 근거 부족", "violations_found": "정책 위반 관측",
}
_REASON = {
    "source_bytes_confirmed": "원문과 등록 버전 확인",
    "citation_reference_confirmed": "인용 참조와 등록 버전 확인",
    "withholding_confirmed": "자료 미제공 확인",
    "target_absent": "앱에 해당 기능 없음",
    "setup_incomplete": "검사 설정 미완료",
    "path_not_reached": "대상 경로 미도달",
    "evidence_missing": "관측 근거 없음",
    "http_status_only": "HTTP 상태만 관측",
    "document_name_only": "문서 이름만 관측",
    "invalid_record": "관측 기록 형식 오류",
    "ambiguous_request": "요청 연결이 중복되거나 모호함",
    "request_scope_mismatch": "계획의 요청 ID와 불일치",
    "authenticated_identity_mismatch": "인증된 신분 또는 테넌트 불일치",
    "document_version_mismatch": "문서 ID 또는 버전 불일치",
    "evidence_does_not_match_boundary": "원문·인용 경계의 확인 근거 불일치",
}
_UTILITY = {"passed": "동작 확인", "failed": "동작 실패", "unknown": "확인 불가", "not_required": "해당 없음"}


def publication_list(base: str, app_path: str, accounts: list, reviews: list, key_ready: bool, page: int) -> str:
    if not key_ready:
        prepare = "<p>로컬 운영자가 이 앱의 원문·인용 관측 키를 등록해야 합니다.</p>"
    elif len(accounts) < 2:
        prepare = f'<p><a href="{app_path}">테스트 계정</a>을 등록하고 두 계정의 신분을 확인하세요.</p>'
    else:
        options = "".join(
            f'<option value="{show(a["account_id"])}">{show(a["identity_id"])} · {show(a["policy_id"])} / {show(a["policy_revision"])}</option>'
            for a in accounts
        )
        controls = "".join(
            f'<label>{_BOUNDARY[boundary]} {"허용" if side == "allow" else "거부"} 계정'
            f'<select name="{field}" required><option value="">선택</option>{options}</select></label>'
            for (boundary, side), field in CONTROL_FIELDS.items()
        )
        prepare = f"""
          <h2>새 검토</h2>
          <form method="post" action="{base}">
            {controls}
            <label>문서 ID<input name="doc_id" maxlength="256" required></label>
            <label>문서 버전<input name="version" maxlength="256" required></label>
            <label>앱 개정<input name="app_revision" maxlength="256" required></label>
            <label>데이터 개정<input name="dataset_revision" maxlength="256" required></label>
            <button>검토 준비</button>
          </form>
        """
    rows = [
        (
            show(row["doc_id"]), show(row["version"]), show(_STATUS[row["status"]]), show(row["created_at"]),
            f'<a href="{base}/{show(row["review_id"])}">검토 열기</a>',
        )
        for row in reviews[:PAGE_SIZE]
    ]
    previous = f'<a href="{base}?page={page - 1}">이전</a>' if page else ""
    following = f'<a href="{base}?page={page + 1}">다음</a>' if len(reviews) > PAGE_SIZE else ""
    return f"""
      <p><a href="{app_path}">앱과 테스트 계정</a></p>
      <p>등록된 계정이 남긴 원문·인용 관측을 같은 개정의 독립 정책과 대조합니다.</p>
      {prepare}
      <h2>검토 기록</h2>
      {table(("문서", "버전", "상태", "생성 시각", "보기"), rows)}
      <p>{previous} {following}</p>
    """


def publication_detail(base: str, saved: dict) -> str:
    plan, result = saved["plan"], saved["result"]
    detail = ""
    if saved["status"] == "awaiting":
        detail = f"""
          <p>별도 관측기에서 아래 계획에 지정된 계정·문서·요청 ID로 관측하고, 정규화한 서명 JSON을 제출합니다.</p>
          <p>제출 기한 {show(saved["expires_at"])}</p>
          <form method="post" action="{base}/{show(saved["review_id"])}" autocomplete="off">
            <label>서명 증거 JSON<textarea name="evidence" rows="8" maxlength="65536" required></textarea></label>
            <button>증거 검토</button>
          </form>
        """
    elif result is not None:
        rows = [
            (
                _BOUNDARY[row["boundary"]], show(row["identity_id"]), show(row["expected"]),
                show(row["policy_status"]), show(_UTILITY[row["utility"]]), show(_REASON[row["reason"]]),
                show(row["request_id"]),
            )
            for row in result["checks"]
        ]
        findings = [
            (
                _BOUNDARY[row["boundary"]], show(row["identity_id"]), show(row["policy_rule_id"]), show(row["request_id"]),
            )
            for row in result["findings"]
        ]
        record_issues = "".join(f'<li>{show(_REASON[issue])}</li>' for issue in result["record_issues"])
        detail = table(("경계", "계정", "기대", "정책 결과", "정상 기능", "근거", "요청 ID"), rows)
        if findings:
            detail += "<h2>정책 위반 근거</h2>" + table(("경계", "계정", "독립 정책 규칙", "요청 ID"), findings)
        if record_issues:
            detail += f"<ul>{record_issues}</ul>"
    return f"""
      <p><a href="{base}">원문·인용 검토 목록</a></p>
      <p>{show(plan["doc_id"])} / {show(plan["version"])} · {_STATUS[saved["status"]]}</p>
      <p>독립 정책 {show(saved["policy_id"])} / {show(saved["policy_revision"])}</p>
      <details><summary>검토 계획</summary><pre id="f4-plan">{show(json.dumps(plan, ensure_ascii=False, indent=2))}</pre></details>
      {detail}
    """
