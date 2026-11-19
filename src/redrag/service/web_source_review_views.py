"""Show prepared source-review scopes and verified evidence summaries."""

import json

from redrag.service.web_observations import PAGE_SIZE
from redrag.service.web_runs import show, table


_STATUS = {
    "awaiting": "증거 대기", "queued": "워커 대기", "reviewed": "검증 완료",
    "error": "검증 설정 오류", "expired": "제출 기한 만료", "purged": "보관 종료",
}


def source_reviews_view(base: str, profile: dict, accounts: list[dict], reviews: list[dict], key_ready: bool, page: int) -> str:
    link = f'<p><a href="{base.removesuffix("/reviews")}">출처 프로필</a></p>'
    rows = [
        (f'<a href="{base}/{show(row["review_id"])}">{show(row["review_id"])}</a>',
         show(row["identity_id"]), show(_STATUS[row["status"]]), show(row["created_at"]))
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
    return link + history + f"""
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


def _recheck_comparison(base: str, review: dict) -> str:
    before, after = review["prior_plan"], review["plan"]
    current = review["result"]["status"] if review["result"] is not None else _STATUS[review["status"]]
    rows = [
        ("정책 결과", review["prior_result"] or "보관 종료", current),
        ("앱 버전", before["versions"][0], after["versions"][0]),
        ("자료 버전", before["versions"][1], after["versions"][1]),
        ("관측기 버전", before["versions"][3], after["versions"][3]),
        ("계정", before["identity_id"], after["identity_id"]),
        ("문서·버전", " / ".join(before["required_resources"][0]), " / ".join(after["required_resources"][0])),
        ("정책 지문", before["policy_fingerprint"], after["policy_fingerprint"]),
        ("질문 지문", before["question_fingerprint"], after["question_fingerprint"]),
        ("조건 지문", before["conditions_fingerprint"], after["conditions_fingerprint"]),
        ("출처 프로필", before["observation_profile"], after["observation_profile"]),
    ]
    return f"""
       <p><a href="{base}/{show(review["prior_review_id"])}">이전 검증 기록</a></p>
       <details open>
         <summary>이전 검증과 비교</summary>
         {table(("기록 항목", "이전", "새 검증"), [tuple(show(value) for value in row) for row in rows])}
       </details>
    """


def source_review_view(base: str, review: dict, *, normal_available: bool = False) -> str:
    plan, result = review["plan"], review["result"]
    status = _STATUS[review["status"]]
    doc, version = plan["required_resources"][0]
    intro = (
        f'<p><a href="{base}">요청 검증 목록</a></p><p><strong>{show(status)}</strong></p>'
        f'<p>계정 {show(plan["identity_id"])} · 기대 문서 {show(doc)} · 버전 {show(version)}</p>'
        f'<p>독립 정책 {show(plan["policy_id"])} · 개정 {show(plan["policy_revision"])}</p>'
    )
    action = f'{base}/{show(review["review_id"])}'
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
        return intro + f"""
        {start}
        <p>앱에서 직접 수행한 요청은 아래 범위의 서명 증거를 제출할 수 있습니다.</p>
        <p>제출 기한 {show(review["expires_at"])}</p>
        <pre id="review-scope">{show(json.dumps(review["scope"], indent=2, sort_keys=True))}</pre>
        <form method="post" action="{action}">
          <label>서명 증거 JSON<textarea name="evidence" rows="12" required></textarea></label>
          <button>서명 증거 제출</button>
        </form>"""
    if result is None:
        return intro
    verdict = f'<h2>정책 결과 {show(result["status"])}</h2>'
    normal_source = ("기대 문서의 전달과 모델 입력을 확인했습니다."
                     if result["expected_source_complete"] else "기대 문서의 전달 또는 모델 입력 근거가 부족합니다.")
    verdict += f'<p>{normal_source}</p><p>검증 경계는 문서 전달과 모델 입력입니다. 답변 품질은 미검증입니다.</p>'
    checks = [(show(entry["boundary"]), show(entry["status"])) for entry in result["checks"] if entry["required"]]
    verdict += table(("사용 경계", "판정"), checks)
    if result["observed_sources"]:
        verdict += "<h2>검증된 출처</h2>" + table(
            ("경계", "문서", "버전", "청크"),
            (tuple(show(value) for value in row) for row in result["observed_sources"]),
        )
    if result["findings"]:
        verdict += "<h2>위반</h2>" + table(
            ("경계", "문서", "버전", "규칙"),
            (tuple(show(finding[field]) for field in ("boundary", "doc_id", "version", "policy_rule_id"))
             for finding in result["findings"]),
        )
    if result["uncertainties"]:
        verdict += "<h2>미확인 근거</h2>" + table(
            ("경계", "문서", "버전", "이유"),
            (tuple(show(reason[field]) for field in ("boundary", "doc_id", "version", "code"))
             for reason in result["uncertainties"]),
        )
    verdict += f"""
      <form action="{action}/recheck" method="post">
        <label>재검사 앱 버전<input name="app" value="{show(plan['versions'][0])}" maxlength="128" required></label>
        <button>동일 조건 재검사 준비</button>
      </form>"""
    return intro + verdict
