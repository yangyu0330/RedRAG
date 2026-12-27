"""Korean unit diagnostics. Never render the model text, values or field names."""

_REASONS = {
    "scope_missing": "계정, 상품, 적용일과 실행 설정을 요청 기록에 연결하세요.",
    "not_linked": "이번 요청에서 직접 확인한 모델 입력과 응답이 필요합니다. 캐시와 호출 기록을 확인하세요.",
    "model_unclear": "모델 원답에서 하나의 수치를 확인할 수 없습니다.",
    "input_unclear": "모델에 보낸 한 항목의 원문과 단위를 확인하세요. 여러 자료나 환산이 필요한 값은 대조하지 않습니다.",
    "reference_unclear": "상품과 적용일에 맞는 기준 자료를 하나로 확정할 수 없습니다.",
    "source_binding": "같은 문서·버전·조각의 수치가 서로 다릅니다. 원본 연결을 먼저 점검하세요.",
    "unit_mismatch": "기준과 다른 단위가 있습니다. 구분이 필요한 단위를 임의로 환산하지 않습니다.",
}
_RELATIONS = {"equal": "같음", "different": "다름"}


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
    return " · ".join(pieces)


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
        message = "모델 원답" + ("에 단위가 없습니다." if u["model"] == "missing" else "의 단위가 다릅니다.")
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
