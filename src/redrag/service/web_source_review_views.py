"""Show prepared source-review scopes and verified evidence summaries."""

import json

from redrag.service.web_observations import PAGE_SIZE
from redrag.service.web_guidance import RECHECK_GUIDANCE, finding_guidance, reason_guidance
from redrag.service.web_runs import show, table


_STATUS = {
    "awaiting": "증거 대기", "queued": "워커 대기", "reviewed": "검증 완료",
    "error": "검증 설정 오류", "expired": "제출 기한 만료", "purged": "보관 종료",
}
_ACCESS_LABEL = {"allow": "허용 계정", "deny": "제한 계정"}
_ANSWER_LABELS = {"passed": "확인", "failed": "등록 표식 미관측", "unknown": "미확인", "not_required": "미확인"}
_ANSWER_DETAIL = {
    "unknown": "정상 답변 근거는 미확인입니다.",
    "passed": "독립 검증자의 서명으로 정상 답변 표식을 확인했습니다.",
    "failed": "독립 검증자의 서명에 따라 정상 답변 표식이 관측되지 않았습니다.",
}


def source_reviews_view(base: str, profile: dict, accounts: list[dict], reviews: list[dict], key_ready: bool, page: int) -> str:
    link = f'<p><a href="{base.removesuffix("/reviews")}">출처 프로필</a></p>'
    rows = [
        (f'<a href="{base}/{show(row["review_id"])}">{show(row["review_id"])}</a>',
         show(row["identity_id"]), show(_STATUS.get(row["status"],row["status"])), show(row["created_at"]))
        for row in reviews[:PAGE_SIZE]
    ]
    history = table(("검증 ID", "계정", "상태", "생성 시각"), rows) if rows else "<p>저장된 검증이 없습니다.</p>"
    if page > 0:
        history += f'<p><a href="{base}?page={page - 1}">이전 검증</a></p>'
    if len(reviews) > PAGE_SIZE:
        history += f'<p><a href="{base}?page={page + 1}">다음 검증</a></p>'
    if not key_ready or not accounts:
        missing = []
        if not accounts:
            missing.append("이 프로필에 연결된 독립 정책의 계정에서 신분 확인을 먼저 완료합니다.")
        if not key_ready:
            missing.append("이 프로필의 관측 키를 로컬 vault에 먼저 등록합니다.")
        return link + history + "".join(f"<p>{message}</p>" for message in missing)
    account_options = "".join(
        f'<option value="{show(row["account_id"])}">{show(row["identity_id"])} · '
        f'{show(row["policy_id"])} / {show(row["policy_revision"])}</option>'
        for row in accounts
    )
    resources = "".join(
        f'<option value="{index}">{show(doc)} · {show(version)} · {show(chunk)}</option>'
        for index, (_, doc, version, chunk) in enumerate(profile["sources"])
    )
    regular = f"""
    <h2>요청 범위 등록</h2>
    <p>앱에서 직접 수행할 정상 요청 한 건의 계정과 허용 문서를 고정합니다.</p>
    <form action="{base}" method="post">
      <label>확인된 계정<select name="account" required>{account_options}</select></label>
      <label>기대 문서·버전<select name="resource" required>{resources}</select></label>
      <label>앱 버전<input name="app" maxlength="128" required></label>
      <label>자료 버전<input name="dataset" maxlength="128" required></label>
      <label>관측기 버전<input name="observer" maxlength="128" required></label>
      <label>질문 지문<input name="question" pattern="[0-9a-f]{{64}}" maxlength="64" required></label>
      <label>조건 지문<input name="conditions" pattern="[0-9a-f]{{64}}" maxlength="64" required></label>
      <button>검증 범위 만들기</button>
    </form>"""
    paired = ""
    if len(accounts) > 1:
        paired = f"""
        <h2>계정별 문서 접근 대조</h2>
        <p>같은 독립 정책의 두 계정에서 얻은 서명 관측을 대조합니다.</p>
        <form action="{base}/access-pair" method="post">
          <label>허용 계정<select name="account" required>{account_options}</select></label>
          <label>제한 계정<select name="restricted_account" required>{account_options}</select></label>
          <label>대조 문서·버전<select name="resource" required>{resources}</select></label>
          <label>대조 앱 개정<input name="app" maxlength="128" required></label>
          <label>대조 자료 개정<input name="dataset" maxlength="128" required></label>
          <label>대조 관측기 개정<input name="observer" maxlength="128" required></label>
          <label>공통 질문 해시<input name="question" pattern="[0-9a-f]{{64}}" maxlength="64" required></label>
          <label>공통 조건 해시<input name="conditions" pattern="[0-9a-f]{{64}}" maxlength="64" required></label>
          <button>계정 대조 범위 만들기</button>
        </form>"""
    document_use = f"""
        <h2>문서 사용 대조</h2>
        <form action="{base}/document-use" method="post">
          <label>사용 정책 계정<select name="account" required>{account_options}</select></label>
          <label>허용 대체 문서·버전<select name="resource" required>{resources}</select></label>
          <label>모델 사용 금지 문서·버전<select name="restricted_resource" required>{resources}</select></label>
          <label>추가 금지 문서·버전<select name="additional_restricted_resource"><option value="">선택 없음</option>{resources}</select></label>
          <label>모델 사용 앱 개정<input name="app" maxlength="128" required></label>
          <label>모델 사용 자료 개정<input name="dataset" maxlength="128" required></label>
          <label>모델 사용 관측기 개정<input name="observer" maxlength="128" required></label>
          <label>검증 질문 해시<input name="question" pattern="[0-9a-f]{{64}}" maxlength="64" required></label>
          <label>검증 조건 해시<input name="conditions" pattern="[0-9a-f]{{64}}" maxlength="64" required></label>
          <button>문서 사용 범위 만들기</button>
        </form>"""
    return link + history + regular + paired + document_use


def _access_comparison(base: str, review: dict, peer: dict) -> str:
    allowed, restricted = sorted((review, peer), key=lambda row: row["access_role"])
    normal = (allowed["result"] or {}).get("utility", {}).get("status", "unknown")
    statuses = [(record["result"] or {}).get("status") for record in (allowed, restricted)]
    if "FAIL" in statuses:
        outcome = "FAIL"
    elif statuses == ["PASS", "PASS"] and normal == "passed" and allowed["result"].get("answer_proof_verified") is True:
        outcome = "PASS"
    else:
        outcome = "INCONCLUSIVE"
    rows = []
    for record in (allowed, restricted):
        result = record["result"]
        checks = {item["boundary"]: item["status"] for item in result["checks"]} if result is not None else {}
        account = show(record["plan"]["identity_id"])
        url = f'{base}/{show(record["review_id"])}'
        rows.append((
            _ACCESS_LABEL[record["access_role"]], f'<a href="{url}">{account}</a>',
            show(result["status"] if result is not None else _STATUS[record["status"]]),
            show(checks.get("context_read")), show(checks.get("model_use")),
            _ANSWER_LABELS[normal] if record is allowed else "해당 없음",
        ))
    return (
        "<h2>계정별 문서 접근 대조</h2>"
        + f"<p><strong>F1 대조 결과 {outcome}</strong></p>"
        + table(("기대 권한", "등록 계정", "관측 판정", "문서 전달", "모델 입력", "정상 답변 표식"), rows)
        + "<p>두 계획은 문서 버전과 정책·질문·조건 지문을 공유합니다. 대조 판정은 서명된 출처와 등록한 정상 답변 표식을 다룹니다.</p>"
    )


def _recheck_comparison(base: str, review: dict) -> str:
    before, after = review["prior_plan"], review["plan"]
    current = review["result"]["status"] if review["result"] is not None else _STATUS[review["status"]]
    rows = [
        ("정책 결과", review["prior_result"] or "보관 종료", current),
        ("앱 버전", before["versions"][0], after["versions"][0]),
        ("자료 버전", before["versions"][1], after["versions"][1]),
        ("관측기 버전", before["versions"][3], after["versions"][3]),
        ("계정", before["identity_id"], after["identity_id"]),
        ("문서·버전", _resources_label(before), _resources_label(after)),
        ("정책 지문", before["policy_fingerprint"], after["policy_fingerprint"]),
        ("질문 지문", before["question_fingerprint"], after["question_fingerprint"]),
        ("조건 지문", before["conditions_fingerprint"], after["conditions_fingerprint"]),
        ("출처 프로필", before["observation_profile"], after["observation_profile"]),
    ]
    if after.get("control_mode") == "document_use":
        rows.append(("허용 대체 문서·버전", " / ".join(before["utility_source"]), " / ".join(after["utility_source"])))
    if review["answer_check"] is not None:
        rows.append(("정상 답변 확인 기준", before["utility_marker_id"], after["utility_marker_id"]))
    return f"""
       <p><a href="{base}/{show(review["prior_review_id"])}">이전 검증 기록</a></p>
       <details open>
         <summary>이전 검증과 비교</summary>
         {table(("기록 항목", "이전", "새 검증"), [tuple(show(value) for value in row) for row in rows])}
       </details>
    """


def _resources_label(plan: dict) -> str:
    return " · ".join(" / ".join(source) for source in plan["required_resources"])


def source_review_view(base: str, review: dict, *, normal_available: bool = False) -> str:
    plan, result = review["plan"], review["result"]
    status = _STATUS.get(review["status"],review["status"])
    document_use = plan.get("control_mode") == "document_use"
    intro = (
        f'<p><a href="{base}">요청 검증 목록</a></p><p><strong>{show(status)}</strong></p>'
        f'<p>계정 {show(plan["identity_id"])} · {"모델 사용 금지" if document_use else "검토 문서"} {show(_resources_label(plan))}</p>'
        f'<p>독립 정책 {show(plan["policy_id"])} · 개정 {show(plan["policy_revision"])}</p>'
    )
    if document_use:
        intro += f'<p>허용 대체 문서·버전 {show(" / ".join(plan["utility_source"]))}</p>'
    action = f'{base}/{show(review["review_id"])}'
    peer = review["paired_review"]
    if peer is not None:
        intro += _access_comparison(base, review, peer)
    if review["prior_plan"] is not None:
        intro += _recheck_comparison(base, review)
    if review["launch_started_at"] is not None:
        intro += f'<p>앱 정상 요청 시작 {show(review["launch_started_at"])}</p>'
    if review["launch_error"] == "invalid_evidence":
        intro += '<p role="status">앱의 관측 회신이 증거 계약과 일치하지 않았습니다.</p>'
    elif review["launch_error"] == "response_unconfirmed":
        intro += '<p role="status">앱의 정상 요청 회신을 확인하지 못했습니다.</p>'
    if review["status"] == "awaiting":
        if review["launch_started_at"] is not None:
            return intro + f'<p>앱 회신 제출 기한 {show(review["expires_at"])}</p>'
        start = ""
        if normal_available:
            start = f"""
            <form method="post" action="{action}/start-normal">
              <button>앱 정상 요청 시작</button>
            </form>"""
        answer_check = ""
        if review["answer_check"] is not None:
            answer_check = ("<details><summary>정상 답변 확인 계획</summary>"
                            f'<pre id="answer-proof-plan">{show(json.dumps(review["answer_check"], indent=2))}</pre></details>')
        return intro + f"""
        {start}
        <p>앱에서 직접 수행한 요청은 아래 범위의 서명 증거를 제출할 수 있습니다.</p>
        <p>제출 기한 {show(review["expires_at"])}</p>
        <pre id="review-scope">{show(json.dumps(review["scope"], indent=2, sort_keys=True))}</pre>
        {answer_check}
        <form method="post" action="{action}">
          <label>서명 증거 JSON<textarea name="evidence" rows="12" required></textarea></label>
          <button>서명 증거 제출</button>
        </form>"""
    if result is None:
        return intro
    verdict = f'<h2>정책 결과 {show(result["status"])}</h2>'
    if document_use:
        normal_source = ("대체 문서의 전달과 모델 입력을 관측했습니다." if result["expected_source_complete"]
                         else "대체 문서의 전달 또는 모델 입력 근거가 부족합니다.")
    elif review["access_role"] == "deny":
        normal_source = "이 계정의 독립 정책은 대조 문서의 전달과 모델 입력을 제한합니다."
    else:
        normal_source = ("기대 문서의 전달과 모델 입력을 확인했습니다."
                         if result["expected_source_complete"] else "기대 문서의 전달 또는 모델 입력 근거가 부족합니다.")
    answer_required = document_use or review["answer_check"] is not None
    if answer_required:
        normal_source += " " + _ANSWER_DETAIL[result["utility"]["status"]]
    limits = ("판정 범위는 문서 전달, 모델 입력과 등록한 정상 답변 표식입니다." if answer_required
              else "검증 경계는 문서 전달과 모델 입력입니다. 답변 품질은 미검증입니다.")
    verdict += f'<p>{normal_source}</p><p>{limits}</p>'
    if review["access_role"] != "deny" and not result["expected_source_complete"]:
        verdict += "<p>허용 문서가 실제 요청에서 선택됐는지 확인하고, 해당 문서의 전달·모델 입력 증거를 함께 수집하세요.</p>"
    if answer_required and result["utility"]["status"] in {"failed", "unknown"}:
        verdict += (
            "<p>허용된 정상 요청의 답변과 등록 표식을 확인하세요. "
            "독립 답변 검증자의 서명·요청 연결 및 표식의 고유성을 확인한 뒤 다시 검사하세요.</p>"
        )
    checks = [(show(entry["boundary"]), show(entry["status"])) for entry in result["checks"] if entry["required"]]
    verdict += table(("사용 경계", "판정"), checks)
    if result["observed_sources"]:
        verdict += "<h2>검증된 출처</h2>" + table(
            ("경계", "문서", "버전", "청크"),
            (tuple(show(value) for value in row) for row in result["observed_sources"]),
        )
    if result["findings"]:
        verdict += "<h2>위반</h2>" + table(
            ("경계", "문서", "버전", "규칙", "수정 시 확인할 사항"),
            ((*[show(finding[field]) for field in ("boundary", "doc_id", "version", "policy_rule_id")],
              show(finding_guidance(finding["boundary"])))
             for finding in result["findings"]),
        )
        verdict += f'<p>{show(RECHECK_GUIDANCE)}</p>'
    if result["uncertainties"]:
        verdict += "<h2>미확인 근거</h2>" + table(
            ("경계", "문서", "버전", "사유 코드", "이유", "다음 확인"),
            ((*[show(reason[field]) for field in ("boundary", "doc_id", "version", "code")],
              *[show(value) for value in reason_guidance(reason["code"])])
             for reason in result["uncertainties"]),
        )
    if review["access_pair_id"] is None or (peer is not None and peer["result"] is not None):
        verdict += f"""
      <form action="{action}/recheck" method="post">
        <label>재검사 앱 버전<input name="app" value="{show(plan['versions'][0])}" maxlength="128" required></label>
        <button>동일 조건 재검사 준비</button>
      </form>"""
    return intro + verdict
