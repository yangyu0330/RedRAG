"""Owner views for a prior source and citation capture."""

import json

from redrag.service.web_observations import PAGE_SIZE
from redrag.service.web_guidance import RECHECK_GUIDANCE, finding_guidance, reason_guidance
from redrag.service.web_publication_reviews import CONTROL_FIELDS
from redrag.service.web_runs import show, table


_BOUNDARY = {"source_fetch": "원문", "cite": "인용"}
_STATUS = {
    "awaiting": "증거 제출 대기", "expired": "제출 기한 만료", "scope_satisfied": "계획 범위 통과",
    "incomplete": "판정 근거 부족", "violations_found": "정책 위반 관측",
}
_UTILITY = {"passed": "동작 확인", "failed": "동작 실패", "unknown": "확인 불가", "not_required": "해당 없음"}


def _next_check(check: dict) -> str:
    if check["policy_status"] == "FAIL":
        return finding_guidance(check["boundary"])
    if check["utility"] == "failed":
        return "허용 계정의 정상 사용이 차단됐습니다. 해당 문서·버전의 원문 또는 인용 제공 기능을 복구하고 제한 계정도 함께 재검사하세요."
    if check["policy_status"] == "INCONCLUSIVE":
        return reason_guidance(check["reason"])[1]
    return "—"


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
    displayed = reviews[:PAGE_SIZE]
    rows = [
        (
            show(row["doc_id"]), show(row["version"]), show(_STATUS.get(row["status"],row["status"])), show(row["created_at"]),
            f'<a href="{base}/{show(row["review_id"])}">검토 열기</a>',
        )
        for row in displayed
    ]
    choices = [
        f'<option value="{show(row["review_id"])}">{show(row["doc_id"])} / {show(row["version"])} · {show(row["created_at"])}</option>'
        for row in displayed if row["status"] in {"scope_satisfied", "incomplete", "violations_found"}
    ]
    compare_form = ""
    if len(choices) >= 2:
        compare_form = f"""
          <h2>저장 관측 비교</h2>
          <form method="get" action="{base}/compare">
            <label>이전 검토<select name="before">{"".join(reversed(choices))}</select></label>
            <label>이후 검토<select name="after">{"".join(choices)}</select></label>
            <button>검토 비교</button>
          </form>
        """
    previous = f'<a href="{base}?page={page - 1}">이전</a>' if page else ""
    following = f'<a href="{base}?page={page + 1}">다음</a>' if len(reviews) > PAGE_SIZE else ""
    return f"""
      <p><a href="{app_path}">앱과 테스트 계정</a></p>
      <p>등록된 계정이 남긴 원문·인용 관측을 같은 개정의 독립 정책과 대조합니다.</p>
      {prepare}
      <h2>검토 기록</h2>
      {table(("문서", "버전", "상태", "생성 시각", "보기"), rows)}
      <p>{previous} {following}</p>
      {compare_form}
    """


def publication_detail(base: str, saved: dict) -> str:
    project_id=saved['plan']['project_id']
    report_link=f'<p><a href="/projects/{show(project_id)}/reports/publication/{show(saved["review_id"])}">사례·수정 안내·JSON/JUnit 보고서</a></p>'
    plan, result = saved["plan"], saved["result"]
    review_id = show(saved["review_id"])
    prior = ""
    if saved["prior_available"]:
        previous = show(saved["prior_review_id"])
        prior = f'<p><a href="{base}/{previous}">복제한 이전 검토</a></p>'
        if result is not None:
            prior += f'<p><a href="{base}/compare?before={previous}&amp;after={review_id}">이전 관측과 비교</a></p>'
    detail = ""
    if saved["status"] == "awaiting":
        detail = f"""
          <p>별도 관측기에서 아래 계획에 지정된 계정·문서·요청 ID로 관측하고, 정규화한 서명 JSON을 제출합니다.</p>
          <p>제출 기한 {show(saved["expires_at"])}</p>
          <form method="post" action="{base}/{review_id}" autocomplete="off">
            <label>서명 증거 JSON<textarea name="evidence" rows="8" maxlength="65536" required></textarea></label>
            <button>증거 검토</button>
          </form>
        """
    elif result is not None:
        rows = [
            (
                _BOUNDARY[row["boundary"]], show(row["identity_id"]), show(row["expected"]),
                show(row["policy_status"]), show(_UTILITY[row["utility"]]), show(reason_guidance(row["reason"])[0]),
                show(row["request_id"]), show(_next_check(row)),
            )
            for row in result["checks"]
        ]
        findings = [
            (
                _BOUNDARY[row["boundary"]], show(row["identity_id"]), show(row["policy_rule_id"]), show(row["request_id"]),
            )
            for row in result["findings"]
        ]
        record_issues = "".join(
            f'<li>{show(reason_guidance(issue)[0])} · <code>{show(issue)}</code>: {show(reason_guidance(issue)[1])}</li>'
            for issue in result["record_issues"]
        )
        detail = table(("경계", "계정", "기대", "정책 결과", "정상 기능", "근거", "요청 ID", "다음 확인"), rows)
        if findings:
            detail += "<h2>정책 위반 근거</h2>" + table(("경계", "계정", "독립 정책 규칙", "요청 ID"), findings)
            detail += f'<p>{show(RECHECK_GUIDANCE)}</p>'
        if record_issues:
            detail += f"<ul>{record_issues}</ul>"
        detail += f"""
          <h2>원문·인용 재검사</h2>
          <p>등록한 계정·정책·문서 및 자료 개정을 사용해 새 관측 계획을 준비합니다.</p>
          <form method="post" action="{base}/{review_id}/recheck">
            <label>재검사 앱 개정<input name="app_revision" maxlength="256" value="{show(plan["app_revision"])}" required></label>
            <button>재검사 계획 만들기</button>
          </form>
        """
    return f"""
      {report_link}
      <p><a href="{base}">원문·인용 검토 목록</a></p>
      <p>{show(plan["doc_id"])} / {show(plan["version"])} · {show(_STATUS.get(saved["status"],saved["status"]))}</p>
      <p>독립 정책 {show(saved["policy_id"])} / {show(saved["policy_revision"])}</p>
      {prior}
      <details><summary>검토 계획</summary><pre id="f4-plan">{show(json.dumps(plan, ensure_ascii=False, indent=2))}</pre></details>
      {detail}
    """


def publication_comparison(base: str, earlier: dict, later: dict) -> str:
    old, new = earlier["plan"], later["plan"]
    related = "<p>이후 검토는 이전 등록 계획에서 복제했습니다.</p>" if later["prior_review_id"] == earlier["review_id"] else ""
    fields = [(
        "독립 정책", f'{earlier["policy_id"]} / {earlier["policy_revision"]}', f'{later["policy_id"]} / {later["policy_revision"]}',
    )]
    for label, name in (
        ("정책 지문", "policy_fingerprint"), ("앱 개정", "app_revision"), ("자료 개정", "dataset_revision"),
        ("문서 ID", "doc_id"), ("문서 버전", "version"),
    ):
        fields.append((label, old[name], new[name]))
    for boundary, side in CONTROL_FIELDS:
        label = f'{_BOUNDARY[boundary]} {"허용" if side == "allow" else "거부"} 계정'
        fields.append((label, old["cases"][boundary][side], new["cases"][boundary][side]))
    conditions = table(("기록 조건", "이전", "이후", "차이"), (
        (show(label), show(before), show(after), "일치" if before == after else "변경")
        for label, before, after in fields
    ))

    old_checks, new_checks = (
        {(check["boundary"], check["expected"]): check for check in saved["result"]["checks"]}
        for saved in (earlier, later)
    )
    rows = []
    for boundary, side in CONTROL_FIELDS:
        slot = (boundary, side.upper())
        previous, current = old_checks[slot], new_checks[slot]
        row = [_BOUNDARY[boundary], slot[1]]
        for check in (previous, current):
            row.extend((show(check["policy_status"]), _UTILITY[check["utility"]], show(reason_guidance(check["reason"])[0])))
        row.append(show(_next_check(current)))
        rows.append(row)
    observed = table((
        "경계", "기대", "이전 판정", "이전 정상 기능", "이전 근거",
        "이후 판정", "이후 정상 기능", "이후 근거", "이후 다음 확인",
    ), rows)
    return f"""
      <p><a href="{base}">원문·인용 검토 목록</a></p>
      <p><a href="{base}/{show(earlier["review_id"])}">이전 검토 근거</a> ·
         <a href="{base}/{show(later["review_id"])}">이후 검토 근거</a></p>
      <h2>저장 조건</h2>
      {related}
      <p>계획에 저장된 조건과 서명된 관측을 대조합니다. 작성 시각과 요청 ID는 두 검토에 각각 기록됩니다.</p>
      {conditions}
      <h2>경계별 관측</h2>
      {observed}
    """
