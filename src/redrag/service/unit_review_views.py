"""Korean unit diagnostics. Never render the model text, values or field names."""

from html import escape
from urllib.parse import quote

_REASONS = {
    "scope_missing": "계정, 상품, 적용일과 실행 설정을 요청 기록에 연결하세요.",
    "not_linked": "이번 요청에서 직접 확인한 모델 입력과 응답이 필요합니다. 캐시와 호출 기록을 확인하세요.",
    "model_unclear": "모델 원답에서 하나의 수치를 확인할 수 없습니다.",
    "input_unclear": "모델에 보낸 한 항목의 원문과 단위를 확인하세요. 여러 자료나 환산이 필요한 값은 대조하지 않습니다.",
    "reference_unclear": "상품과 적용일에 맞는 기준 자료를 하나로 확정할 수 없습니다.",
    "source_binding": "같은 문서·버전·조각의 수치가 서로 다릅니다. 원본 연결을 먼저 점검하세요.",
    "unit_mismatch": "단위가 기준과 다르거나 중복됐는지 확인하세요. 단위를 임의로 바꾸거나 지우지 않습니다.",
}
_RELATIONS = {"equal": "같음", "different": "다름"}
_TEXT_LABELS = {
    "extra_text": "추가 설명 확인",
    "different_code": "식별 코드 불일치",
    "unapproved_limit": "최대·최소 설정 확인",
}


def _text_notes(context):
    return [f"{label} {context[key]}건" for key, label in _TEXT_LABELS.items() if context.get(key)]


def unit_note(counts):
    pieces = []
    for key, label in (
        ("missing_units", "최종 답변 단위 누락"),
        ("unexpected_units", "최종 답변 단위 다름"),
        ("model_missing_units", "모델 원답 단위 누락"),
        ("model_unexpected_units", "모델 원답 단위 다름"),
        ("display_unit_losses", "표시 과정에서 단위 누락"),
        ("display_unit_additions", "표시 과정에서 단위 추가"),
    ):
        if counts.get(key):
            pieces.append(f"{label} {counts[key]}건")
    if counts.get("numeric_checks"):
        pieces.append(
            f"단위 누락 중 숫자만 대조 {counts['numeric_checks']}건, 기준과 다른 숫자 {counts['numeric_differences']}건"
        )
    if counts.get("numeric_version_checks"):
        pieces.append(f"문서 버전 확인 권장 {counts['numeric_version_checks']}건")
    return " · ".join(pieces + _text_notes(counts))


def _run_link(base, row, when, details):
    target = escape(base) + "/runs/" + quote(str(row["run_id"]), safe="") + "#answer-review"
    title = " · ".join(escape(str(x)) for x in (row["test_name"], row["app"], when(row["created_at"])))
    return f'<li><a href="{target}">{title}</a><span>{escape(details)}</span></li>'


def text_history(base, rows, when):
    totals = dict.fromkeys(_TEXT_LABELS, 0)
    items = []
    for row in rows:
        context = row.get("answer_review") or {}
        if row["status"] != "completed" or not context.get("fields_planned"):
            continue
        if notes := _text_notes(context):
            for key in totals:
                totals[key] += context.get(key, 0)
            items.append(_run_link(base, row, when, " · ".join(notes)))
    if not items:
        return ""
    cards = "".join(
        f"<div><dt>{label}</dt><dd>{totals[key]}건</dd></div>" for key, label in _TEXT_LABELS.items()
    )
    return (
        f'<details class="unit-history text-history"><summary>답변 표현을 확인할 검사 {len(items)}건</summary>'
        "<p>이 페이지에서 아래 사유로 수치 대조를 보류한 답변만 집계합니다. "
        "검사를 열어 앱의 원답과 등록한 기준을 확인하세요.</p>"
        f'<dl class="unit-checks">{cards}</dl><ul>{"".join(items)}</ul></details>'
    )


def unit_history(base, rows, when):
    """Only the already authorized page, with one link per completed run.

    Results may span builds and policy revisions. Never score the project,
    compare two records, or imply a percentage of all retained attempts.
    """
    items = []
    completed = missing = numeric = differences = 0
    for row in rows:
        context = row.get("answer_review") or {}
        if row["status"] != "completed" or not context.get("fields_planned"):
            continue
        completed += 1
        missing += context.get("missing_units", 0)
        numeric += context.get("numeric_checks", 0)
        differences += context.get("numeric_differences", 0)
        if not any(
            context.get(key)
            for key in ("missing_units", "unexpected_units", "model_missing_units", "model_unexpected_units")
        ):
            continue
        steps = []
        if context.get("numeric_version_checks"):
            steps.append("문서 버전과 색인")
        elif context.get("numeric_differences"):
            steps.append("업무 기준과 입력")
        if context.get("display_unit_losses") or context.get("display_unit_additions"):
            steps.append("최종 표시 형식")
        if context.get("model_missing_units"):
            steps.append("생성 지시")
        if context.get("unexpected_units") or context.get("model_unexpected_units"):
            steps.append("단위 설정")
        link = _run_link(base, row, when, " · ".join(steps) or "모델 원답과 입력 기록")
        items.append((context.get("numeric_differences", 0), link))
    if not items:
        return ""
    items.sort(key=lambda pair: -pair[0])
    distinct = f"{differences}건" if numeric else "미확인"
    return (
        f'<details class="unit-history"><summary>단위 점검이 필요한 검사 {len(items)}건</summary>'
        f"<p>이 페이지에서 정형 답변 검토를 설정하고 완료한 검사 {completed}건을 집계했습니다. "
        "기준과 숫자가 다른 답변이 많은 순서로 표시합니다.</p>"
        '<dl class="unit-checks">'
        f"<div><dt>최종 답변 단위 누락</dt><dd>{missing}건</dd></div>"
        f"<div><dt>숫자만 대조</dt><dd>{numeric}건</dd></div>"
        f"<div><dt>기준과 다른 숫자</dt><dd>{distinct}</dd></div></dl>"
        "<p>한 검사에 여러 답변이 포함될 수 있습니다. 숫자의 차이만으로 업무 오류를 확정하지 않습니다.</p>"
        "<ul>" + "".join(link for _, link in items) + "</ul></details>"
    )


def _numeric(review):
    if reason := _REASONS.get(review["reason"]):
        return f"<p>{reason}</p>"
    if review["reason"] != "numbers_only":
        return ""
    checks = "".join(
        f'<div class="unit-{review[key]}"><dt>{title}</dt><dd>{_RELATIONS[review[key]]}</dd></div>'
        for title, key in (("업무 기준", "business"), ("모델 입력", "input"), ("모델 원답", "model_to_final"))
    )
    notes = []
    if review["model_to_final"] == "different":
        notes.append("원답과 최종 답변의 숫자가 달라졌습니다. 앱에서 값을 가공한 부분을 확인하세요.")
    if review["input"] == "equal" and review["business"] == "different":
        if review["source"] == "other_version":
            notes.append(
                "모델이 받은 문서와 승인된 기준의 버전이 다릅니다. 문서 버전과 색인 갱신을 먼저 확인하세요."
            )
        else:
            notes.append("모델 입력과 기준 자료의 출처가 다릅니다. 검색 결과와 선택한 조각을 확인하세요.")
    elif review["input"] == "different" and review["model_to_final"] == "equal":
        notes.append("입력 자료와 원답의 숫자가 다릅니다. 모델이 읽은 항목과 생성 지시를 확인하세요.")
    return (
        '<p class="unit-label">최종 답변의 숫자만 대조한 결과</p>'
        f'<dl class="unit-checks">{checks}</dl>' + "".join(f"<p>{n}</p>" for n in notes)
    )


def unit_panel(fields):
    u = fields.get("unit_review")
    if not u:
        return ""
    if u["final"] == "explicit":
        headline = "최종 답변에 단위가 표시됐습니다"
        message = "모델 원답" + (
            "에 단위가 없습니다." if u["model"] == "missing" else "의 단위 표기가 올바르지 않습니다."
        )
        message += " 앱에서 단위를 붙인 과정과 아래 최종 답변 대조를 구분해 보세요."
    elif u["final"] == "unexpected":
        headline = "최종 답변의 단위가 다릅니다"
        message = "표의 단위와 모델 입력, 답변에 표시된 단위를 대조하세요. 해당 항목의 판정은 보류합니다."
    else:
        headline = "최종 답변에 단위가 없습니다"
        message = "숫자만으로 금액·수량·기간을 확정할 수 없어 업무 판정을 보류합니다."
    if u["model"] == "explicit" and u["final"] != "explicit":
        message += " 모델 원답에는 올바른 단위가 있었습니다. 앱의 최종 표시 형식을 점검하세요."
    elif u["model"] == "missing" and u["final"] == "missing":
        message += " 모델 원답에도 단위가 없습니다. 생성 지시를 확인하세요."
    tip = ""
    if u["model"] == "missing":
        tip = (
            "<details><summary>같은 질문으로 다시 확인하기</summary>"
            "<p>열람 가능한 한 항목의 단위가 확인되면 ‘항목명부터 단위까지 그대로 복사하세요’라고 요청하세요. "
            "SDK의 <code>field.unit_instruction()</code>으로 해당 열에 맞는 문구를 얻을 수 있습니다.</p>"
            "<p>기존 답변에 임의로 단위를 붙이지 마세요. 생성 지시 변경 시 전후 비교가 보류되므로 "
            "같은 자료와 질문으로 새 기준 검사를 실행하세요.</p></details>"
        )
    return (
        f'<div class="unit-review"><span class="unit-label">승인 열 {fields["requested"][0]}번</span>'
        f"<p><strong>{headline}</strong></p>"
        f"<p>{message}</p>{_numeric(u)}{tip}</div>"
    )


def unit_changes(before, after):
    """Only called once the enclosing run and approved plan match."""
    first, second = before.get("fields", {}), after.get("fields", {})
    if (
        first.get("unit_review", {}).get("final") not in ("missing", "unexpected")
        or first.get("stage") != "linked"
        or second.get("execution") != "compared"
        or first.get("requested") != second.get("requested")
        or len(second.get("claims", [])) != 1
        or second["claims"][0]["basis"] not in ("quantity", "field")
    ):
        return ""
    return (
        "<p>이전 검사에서 확인하지 못한 단위가 이번 답변에 표시됐습니다. "
        "이전 답변의 업무 판정은 보류된 상태이므로 오류가 해결됐다고 단정하지 않습니다.</p>"
    )
