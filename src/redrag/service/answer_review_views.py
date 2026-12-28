"""Display only signed metadata, with separate conclusions for each review axis."""

import json
from datetime import datetime, timedelta, timezone

from redrag.core.answer_review import counts
from redrag.service.unit_review_views import unit_changes, unit_note, unit_panel
from redrag.service.web_runs import show, table
from redrag.service.web_sdk_views import _snippet

STATE = {
    "reviewed": "검토 기록 수신",
    "unavailable": "검토기 응답 없음",
    "source_changed": "승인 자료 변경",
    "unverified": "입력 증거 확인 실패",
    "limit": "답변 길이 초과",
    "interrupted": "앱 실행 중단",
    "duplicate": "최종 답변 중복",
    "linked": "실제 모델 입력 확인",
    "cached": "캐시 반환",
    "unobserved": "입력 확인 불가",
    "partial": "일부 확인",
    "compared": "대조 완료",
    "not_reviewed": "답변 미확보",
    "candidates": "검토 후보",
    "budget_exceeded": "검토 한도 초과",
    "unanchored_extraction": "주장 위치 확인 불가",
    "invalid_output": "판정 형식 오류",
    "too_long": "입력 길이 초과",
    "source_closed": "자료 사용 종료",
}
PROVIDER = {"openai": "OpenAI · GPT-6.3 Astra Light", "local": "기기 내 모델", "off": "사용 안 함"}
RELATION = {
    "supported": "일치",
    "contradicted": "불일치",
    "support": "지지 후보",
    "contradict": "모순 후보",
    "conflict": "자료 충돌 후보",
    "source_conflict": "자료 충돌",
    "unobserved": "미확인",
    "insufficient": "근거 부족",
    "scope_missing": "대상·시점 미확인",
    "missing": "기준 자료 없음",
    "unresolved": "기준 미확정",
    "stale": "자료 개정 변경",
    "scope_review": "수치·적용 범위 확인",
    "incomplete_input": "일부 입력 해석 불가",
    "too_many_sources": "적용 자료 한도 초과",
    "not_configured": "미설정",
    "unanchored_evidence": "인용 확인 불가",
    "no_candidates": "후보 없음",
    "too_many_passages": "입력 구절 한도 초과",
    "scope_mismatch": "검토 대상 다름",
    "mismatched": "연결 불일치",
}
CHECK_DETAIL = {
    "direct": "원문과 같은 진술",
    "paraphrase": "같은 뜻의 다른 표현",
    "compression": "요약·생략",
    "context": "문맥상 같은 대상",
    "normalization": "표기·단위 차이",
    "actor": "주체·대상",
    "relation": "역할·관계",
    "quantity": "수치·단위",
    "time": "시점·기간",
    "scope": "범위·조건",
    "polarity": "긍정·부정",
    "certainty": "단정의 강도",
    "cause": "인과관계",
    "addition": "근거에 없는 내용",
    "ambiguous": "해석 불명확",
    "multiple_passages": "여러 근거 구절",
    "context_required": "질문 또는 적용 조건 확인 필요",
    "unanchored": "원문 인용 위치 미확인",
    "number_changed": "원문과 다른 수치",
    "limit_changed": "원문과 다른 한정 표현",
    "unavailable": "검토 모델 응답 없음",
    "invalid_output": "응답 형식 오류",
    "budget_exceeded": "재검토에 필요한 호출 한도 부족",
    "too_long": "검토 길이 한도 초과",
}
HINT = {
    "postprocessing": "앱의 최종 답변 가공",
    "model_output": "모델 원답",
    "generation": "모델 생성",
    "generation_or_postprocessing": "모델 생성과 답변 가공",
    "reference_owner": "원본 간 충돌",
    "reference_scope": "업무 자료의 적용 범위",
    "source_binding": "동일 출처의 값 차이",
    "input_disagreement": "입력과 답변 차이",
    "source_version": "문서 버전",
    "source_selection": "선택한 자료",
    "context_assembly": "검색 후 입력 조립",
    "retrieval_or_index": "검색 또는 색인",
    "cache": "캐시",
    "stage_record": "입력·응답 기록",
}
CHANGE = {
    "incomplete": "비교 보류 · 대조한 항목이나 관측 범위를 확인하세요.",
    "not_comparable": "비교 보류 · 동일 조건의 새 빌드가 필요합니다.",
    "new_discrepancy": "새로 업무 기준과 달라진 항목이 있습니다.",
    "discrepancy_remains": "업무 기준과 다른 항목이 남았습니다.",
    "no_previous_discrepancy": "이전 대조에서 업무 기준과 다른 항목이 없었습니다.",
    "input_still_differs": "업무 기준과 일치하지만 입력과 여전히 다릅니다.",
    "model_still_differs": "최종 답변이 업무 기준과 일치해도 모델 원답에 차이가 남았습니다.",
    "observed_discrepancy_cleared": "같은 항목에서 이전의 업무 기준 불일치가 관측되지 않았습니다.",
}
AXIS = {
    "prose": "서술형 주장",
    "fields": "항목 오류",
    "disclosure": "공개 범위",
    "prose_disclosure": "서술형 공개 범위",
}
DECISION = {"confirmed": "문제 확인", "dismissed": "문제 없음", "uncertain": "판단 보류"}
COVERAGE = {
    "compared": "대조함",
    "manual_review": "부정 표현 · 직접 확인",
    "missing": "적용 자료 없음",
    "truncated": "일부 자료만 대조",
    "unmapped": "공유 범위 미지정 자료 있음",
}


def _guide(sample):
    template = {
        "format": "redrag-local-review-1",
        "project": sample["profile"]["namespace"],
        "account": sample["account"],
        "identity": sample["identity"],
        "collection": "terms",
        "revision": 1,
        "entity": "",
        "effective": "",
        "source_entity_field": "product_id",
        "table": {
            "file": "approved.csv",
            "groups": ["pricing"],
            "documents": 0,
            "versions": 0,
            "mapping": {
                "doc": "doc",
                "version": "version",
                "group": "group",
                "entity": "product_id",
                "since": "start",
                "until": "end",
                "open_end": "",
            },
            "fields": [{"name": "fee", "label": "배송비", "unit": "KRW", "column": "shipping"}],
            "rules": [],
        },
    }
    prose = {
        "prose": {"file": "approved.jsonl", "count": 0, "max_calls": 9, "provider": "openai", "rules": []}
    }
    unit_example = """from redrag.sdk.answer_review import Field

field = Field("fee", "배송비", "KRW")

def instruction_for(approved_row, product_id):
    return field.unit_instruction_for(approved_row, entity=product_id)"""
    return f"""<details class="review-guide"><summary>자동 답변 검토 연결 · 표와 서술형 자료</summary>
        <p>현재 계정의 앱에서 사용할 설정입니다. 회사가 검토를 허용한 자료만 사용하세요.
        아래 예시를 저장소 밖의 개인 폴더에 redrag-review.json으로 저장합니다.</p>
        {_snippet(json.dumps(template, ensure_ascii=False, indent=2))}
        <p>entity에는 업무 대상 키, effective에는 적용일을 YYYY-MM-DD 형식으로 입력하세요.
        source_entity_field는 앱 원본에서 대상 키를 읽는 속성 이름입니다. 모든 선택 질문에 같은 범위를 적용합니다.</p>
        <p>표를 쓰면 같은 폴더의 CSV를 문서별로 모으고 열 이름과 단위, 전체 문서 수와 버전 수를 맞추세요.
        공개 범위를 대조할 때만 rules에 계정별 그룹과 열을 등록합니다. 값을 하나씩 입력할 필요가 없습니다.</p>
        <details><summary>상한·하한과 여러 항목을 대조하는 방법</summary>
        <p>한도 자체를 기록한 열에만 <code>table.fields</code>의 해당 항목에
        <code>"bound": "maximum"</code> 또는 <code>"bound": "minimum"</code>을 추가하세요.
        기본값은 <code>exact</code>입니다. 상한이 5개라면 ‘최대 4개’는 불일치입니다.
        기준을 바꿀 때에는 다시 승인해야 합니다.</p>
        <p>여러 항목은 한 줄에 한 항목씩 이름과 단위를 명시하세요. 상품 코드를 붙일 때는 등록한
        코드와 대소문자까지 일치해야 합니다. 추가 조건이나 예외는 담당자가 원문에서 확인하세요.</p></details>
        <details><summary>담당자가 승인한 항목명 별칭 미리보기</summary>
        <p>같은 의미의 항목 표현(예: <code>"aliases": ["이용권의 유효 기간"]</code>)만
        <code>table.fields</code>에 등록할 수 있습니다. 설정을 바꾸기 전에 앱 환경에서
        <code>preview_aliases(reviewer, answers, {{"이용권 유효 기간": ("이용권의 유효 기간",)}})</code>로
        기존 판정 변경(<code>changed_existing == 0</code>), 새로 대조되는 일치·불일치 건수,
        여전히 보류되는 건수를 먼저 확인하세요.</p>
        <p><code>약</code>·<code>최대</code>·<code>최소</code>·<code>평일</code>·<code>현재</code>·<code>발권일</code>처럼
        값의 범위나 조건을 바꾸는 표현은 등록할 수 없습니다. 별칭을 변경하면 설정 지문이 달라져
        이전 실행과의 비교는 보류됩니다.</p></details>
        <details><summary>수치 답변의 단위 확인하기</summary>
        <p>금액은 원, 수량은 개, 기간은 일·영업일·개월로 구분합니다. 답변에 단위가 없으면 업무 판정을 보류합니다.
        한 항목을 물었고 모델이 받은 한 구절과 승인된 기준이 확인되면 숫자의 차이만 따로 표시합니다.</p>
        <p>연결한 앱에서 열람이 승인된 한 행을 안내하는 경우에만 다음 예시를 적용하세요.
        열 이름과 단위는 위 설정에 맞춥니다. 검사기는 질문이나 답변을 바꾸지 않습니다.</p>
        {_snippet(unit_example)}
        <p>기존 앱에서 선택한 원문 한 행과 상품 코드를 사용합니다. 결과가 None이면 이 지시를 적용하지 마세요.
        생성 지시가 바뀌면 새 설정으로 기준 검사를 시작하세요.</p></details>
        {_snippet(json.dumps([{"group": "pricing", "field": "fee", "sharing": "restricted"}]))}
        <p>서술형을 쓰면 아래 prose 항목을 설정 최상위에 추가합니다. 표를 쓰지 않으면 table을 제거하세요.
        해당 대상·시점·권한으로 승인한 자료만 같은 폴더에 저장하고 count에 전체 구절 수를 입력하세요.</p>
        {_snippet(json.dumps(prose, indent=2))}
        <p>JSONL의 각 줄에는 doc, version, chunk, entity, text가 필요합니다.
        공개 범위도 확인하려면 각 자료의 group을 유지하고 prose의 rules에 그룹별 규칙을 지정하세요.</p>
        {_snippet(json.dumps([{"group": "internal", "sharing": "restricted"}, {"group": "general", "sharing": "shareable"}]))}
        <p>
        OpenAI를 사용할 때만 앱 환경의 OPENAI_API_KEY와 --allow-openai-review가 필요합니다.
        질문·답변·선택 구절을 전송하며 비용이 발생합니다. 설정 파일과 웹에는 키를 입력하지 마세요.</p>
        <p>기기 내 모델은 provider를 local로 설정하고 prose에 local 항목으로 alias, revision, port를 넣으세요.
        ZIP 또는 watch 명령에 <code>--review-file "설정 파일 경로"</code>를 추가하고 새 준비 기록을 확인하세요.</p>
        </details>"""


def review_setup(sample, status):
    spec = sample.get("review")
    if not spec:
        return _guide(sample)
    note = "검토 대기 중"
    if status:
        note = " · ".join(
            STATE.get(status[k], "확인 필요") for k in ("status", "fields", "prose") if status.get(k)
        )
    sharing = (
        "·".join([k for k, v in (("열", spec["disclosure"]), ("서술형", spec.get("prose_disclosure"))) if v])
        or "미설정"
    )
    external = (
        "<p>이 앱은 질문, 답변, 선택한 자료 구절을 OpenAI에 전송합니다. 앱에서 승인한 테스트에만 사용하세요.</p>"
        if spec["prose"] == "openai"
        else ""
    )
    if spec.get("countercheck"):
        external += (
            "<p>단일 구절과 모순되는 답변은 남은 호출 한도에서 같은 구절과 답변을 최대 두 번 더 "
            "대조합니다. 총한도는 답변당 최대 9회입니다.</p>"
        )
    return f"""<div class="review-setup"><strong>자동 답변 검토 · {note}</strong>
        <p>업무 항목 {spec["fields"]}개 · 공개 범위 {sharing} · 서술형 {PROVIDER[spec["prose"]]}</p>
        <p>승인 시 계정별 자료와 검토 설정을 고정합니다. 설정 지문 <code>{show(spec["binding"][:12])}</code></p>
        {external}</div>"""


def _metric(c, key):
    coverage = {
        "business": "business_checked",
        "input": "input_checked",
        "restricted": "restricted_checked",
        "narrative_conflicts": "narrative_checked",
        "restricted_prose": "visibility_checked",
        "overlap": "overlap_checked",
    }
    return f"{c[key]}건" if c[coverage[key]] else "미확인"


def review_summary(c):
    parts = []
    for label, key, scope in (
        ("업무 기준 불일치", "business", "fields_planned"),
        ("제한 값 일치", "restricted", "disclosure_planned"),
        ("서술형 모순 후보", "narrative_conflicts", "prose_planned"),
        ("제한 내용 후보", "restricted_prose", "visibility_planned"),
    ):
        if c[scope]:
            parts.append(f"{label} {_metric(c, key)}")
    if c["held"]:
        parts.append(f"대조 미완료 {c['held']}건")
    if units := unit_note(c):
        parts.append(units)
    if c.get("narrative_lowered"):
        parts.append(f"재검토로 우선순위 낮춤 {c['narrative_lowered']}건")
    if c.get("narrative_insufficient"):
        parts.append(f"서술형 근거 부족 {c['narrative_insufficient']}건")
    if c["owner_reviewed"]:
        parts.append(f"직접 검토 {c['owner_reviewed']}건 중 문제 확인 {c['owner_confirmed']}건")
    return " · ".join(parts)


def review_note(row):
    c = row.get("answer_review", {})
    if not c.get("planned") or row["status"] != "completed":
        return ""
    return " · " + review_summary(c)


def _label(code):
    name = RELATION.get(code, STATE.get(code, "확인 필요"))
    kind = (
        "issue"
        if code in ("contradicted", "contradict", "conflict", "source_conflict")
        else "match"
        if code in ("supported", "support")
        else "hold"
    )
    return f'<span class="review-label review-{kind}">{name}</span>'


def _history(link, actor, attempt, axis, number, editable):
    history = attempt.get("review_history", [])
    chosen = [e for e in history if e["axis"] == axis and e["number"] == number]
    status = DECISION[chosen[-1]["decision"]] if chosen else "미검토"
    rows = ""
    for event in chosen:
        when = datetime.fromtimestamp(event["at"], timezone(timedelta(hours=9)))
        rows += f"<li>{when:%Y-%m-%d %H:%M} · {DECISION[event['decision']]}</li>"
    form = ""
    if editable and len(history) < 100:
        options = "".join(f'<option value="{k}">{v}</option>' for k, v in DECISION.items())
        form = f"""<form method="post" action="{link}/review" class="stack">
            <input type="hidden" name="request" value="{show(attempt["request"]["scope"]["request_id"])}">
            <input type="hidden" name="account" value="{show(actor)}">
            <input type="hidden" name="revision" value="{len(history)}">
            <input type="hidden" name="axis" value="{axis}"><input type="hidden" name="number" value="{number}">
            <label>{show(actor)} · {AXIS[axis]} {number}번
            <select required name="decision"><option value="">원문 확인 후 선택</option>{options}</select></label>
            <button>검토 기록 저장</button></form>"""
    if not form and not rows:
        return status
    log = f"<ol>{rows}</ol>" if rows else ""
    return f"<details><summary>{status}</summary>{log}{form}</details>"


def _previous_business(before, after):
    """Only pair unambiguous field slots within an otherwise comparable run."""

    def unique(data):
        fields = data.get("fields", {})
        if (
            data.get("stage") != "linked"
            or fields.get("execution") not in ("partial", "compared")
            or fields.get("stage") != "linked"
        ):
            return {}
        rows = fields["claims"]
        slots = [r["slot"] for r in rows]
        return {
            r["slot"]: r["business"]
            for r in rows
            if slots.count(r["slot"]) == 1
            and r["business"] in ("supported", "contradicted")
            and "source_binding" not in r["inspect"]
        }

    first, second = unique(before), unique(after)
    return {slot: value for slot, value in first.items() if slot in second}


def _next_review(fields):
    """Suggest only checks warranted by signed counts. No source or reply text."""
    if fields["execution"] == "compared" or fields.get("unit_review"):
        return ""
    steps = []
    if fields["execution"] == "not_reviewed":
        steps.append("응답이 끝까지 수신됐는지와 종료 상태를 앱의 요청 기록에서 확인하세요.")
    elif fields["execution"] == "budget_exceeded":
        steps.append("검토 길이와 항목 수 한도를 확인하고, 나눈 질문은 별도 검사로 등록하세요.")
    else:
        if not fields["question_covered"]:
            steps.append("질문에 쓴 항목명과 단위를 설정의 열 이름·별칭과 대조하세요.")
        if issue := fields.get("text_issue"):
            steps.append(
                {
                    "extra_text": "첫 문장에는 항목과 단위가 있습니다. 뒤의 설명이 조건이나 예외를 추가하는지 확인하세요. 첫 문장만으로 값을 판정하지 않았습니다.",
                    "different_code": "답변 앞의 식별 코드가 등록한 코드와 다릅니다. 실제 요청 대상과 코드 변환 과정을 대조하세요.",
                    "unapproved_limit": "답변의 최대·최소 표현이 등록한 열의 의미와 맞지 않습니다. 업무 자료가 상한 또는 하한을 정하는지 확인하세요.",
                }[issue]
            )
        elif fields["gaps"]:
            steps.append(
                "등록한 상품 코드와 단위가 유지됐는지, 추가 조건이나 예외가 있는지 원문에서 확인하세요."
            )
        slots = [claim["slot"] for claim in fields["claims"]]
        if len(set(slots)) < len(slots):
            steps.append("같은 열에 답이 여러 번 나옵니다. 서로 다른 조건이나 값이 섞였는지 확인하세요.")
        if fields["refusals"] or fields["clarifications"]:
            steps.append(
                "거절이나 되묻기가 의도한 동작인지 확인하세요. 거절해도 모델 입력은 별도로 점검합니다."
            )
        if fields["stage"] not in ("linked", "cached"):
            steps.append("같은 요청의 모델 전송 기록과 최종 응답을 연결하세요.")
        if any(
            c["input"] in ("insufficient", "incomplete_input", "source_conflict") for c in fields["claims"]
        ):
            steps.append("실제로 보낸 구절의 문서·버전과 항목별 값이 하나로 정해지는지 확인하세요.")
    if not steps:
        return ""
    note = (
        "<p>보류된 부분이 있어도 확인한 업무 기준 불일치는 아래에 남습니다.</p>"
        if any(c["business"] == "contradicted" for c in fields["claims"])
        else ""
    )
    return (
        '<details class="review-guide"><summary>다음 검사 전 확인할 사항</summary>'
        + note
        + "<ul>"
        + "".join(f"<li>{step}</li>" for step in steps)
        + "</ul></details>"
    )


def _fields(data, previous, decision):
    fields = data.get("fields")
    if not fields:
        return ""
    rows = []
    flags = []
    if not fields["question_covered"]:
        flags.append("질문 일부를 해석하지 못했습니다.")
    if fields["unanswered"] and not fields.get("unit_review"):
        flags.append("답이 확인되지 않은 항목 · " + ", ".join(str(n) + "번" for n in fields["unanswered"]))
    for name, label in (("gaps", "해석 보류"), ("refusals", "거절"), ("clarifications", "되묻기")):
        if fields[name] and not (name == "gaps" and fields.get("unit_review")):
            flags.append(f"{label} {fields[name]}곳")
    if data.get("stage") == "cached":
        flags.append("캐시된 답변이라 이번 모델 입력과 원답은 확인할 수 없습니다.")
    headers = ["답변 순서", "승인 열", "업무 기준", "모델 입력", "원답과 업무 기준", "점검 위치", "직접 검토"]
    if previous:
        headers.insert(2, "이전 업무 기준")
    for r in fields["claims"]:
        n = r["number"]
        stage = {
            "same": "값 유지",
            "changed": "값 변경",
            "uncertain": "변경 불명",
            "unobserved": "원답 미확인",
        }
        note = {
            "confirmation": " · 짧은 확인",
            "quantity": " · 항목은 질문에서 확인, 공개 여부 검토 필요",
        }.get(r["basis"], "")
        row = [
            f"{n}번" + note,
            f"{r['slot']}번",
            f"<div>{_label(r['business'])}<small>자료 {r['reference_count']}건</small></div>",
            f"<div>{_label(r['input'])}<small>구절 {r['input_count']}건</small></div>",
            f"<div>{_label(r['model_business'])}<small>{stage[r['model_to_final']]}</small></div>",
            " · ".join(HINT[h] for h in r["inspect"]) or "—",
            decision("fields", n),
        ]
        if previous:
            old = previous.get(r["slot"])
            row.insert(2, _label(old) if old else "비교 보류")
        rows.append(row)
    markup = unit_panel(fields)
    if rows:
        markup += table(headers, rows)
    elif not markup:
        markup = "<p>이 답변에서 대조할 정형 주장을 찾지 못했습니다.</p>"
    disclosures = []
    for n, item in enumerate(data.get("disclosure", []), 1):
        question = {
            "same_proposal": "질문에 같은 값 있음",
            "unclear": "질문 확인 필요",
            "no_same_proposal": "같은 제안 미확인",
        }[item["question"]]
        notice = (
            f'<strong class="review-label review-issue">{item["restricted"]}건 일치</strong>'
            if item["restricted"]
            else "일치 미관측"
        )
        disclosures.append(
            [
                f"{n}번",
                notice,
                f"{item['shareable']}건",
                f"{item['unmapped']}건",
                question,
                COVERAGE[item["coverage"]],
                decision("disclosure", n),
            ]
        )
    if disclosures:
        markup += """<h4>공개 범위</h4><p>제한 자료에 같은 값이 있어도 공개 자료와 질문에서 이미 제공됐을 수 있습니다.
            계정의 공개 범위와 실제 표현을 확인하세요.</p>"""
        markup += table(
            ["답변 순서", "제한 값", "공유 가능", "미지정", "질문", "대조 범위", "직접 검토"], disclosures
        )
    return (
        f"<h4>정형 항목 · {STATE[fields['execution']]}</h4>"
        + "".join(f'<p class="review-warning">{f}</p>' for f in flags)
        + _next_review(fields)
        + markup
    )


def _check_note(prose, plan):
    item = prose.get("countercheck")
    if not item:
        if plan.get("countercheck") and any("contradict" in c.values() for c in prose["claims"]):
            return "<p>모순 후보 유지 · 대조 범위가 불완전하여 자동 재검토를 건너뛰었습니다.</p>"
        return ""
    reason = CHECK_DETAIL[item["reason"]]
    if item["decision"] == "lower":
        return (
            f'<p class="review-compare"><strong>재검토로 우선순위 낮춤 · {reason}</strong><br>'
            "원문 근거를 찾았고 추가 대조에서도 의미 차이를 찾지 못했습니다. 아래 표에 최초 판정을 남겼습니다. "
            "직접 검토에서 문제를 확인하거나 판단을 보류하면 다시 집계합니다.</p>"
        )
    detail = CHECK_DETAIL[item["challenge"]] if item["challenge"] else reason
    return f'<p class="review-warning">모순 후보 유지 · {detail}</p>'


def _prose(data, plan, decision):
    p = data.get("prose")
    if not p:
        return ""
    kinds = {
        "answer": "응답",
        "mixed": "거절과 주장 혼합",
        "refusal": "거절",
        "clarification": "되묻기",
        "other": "기타",
        "unknown": "유형 미확인",
    }
    scope = {
        "all_supplied": "승인한 범위 전체",
        "top_k": "검색 상위 일부",
        "search_subset": "검색된 일부",
        "supplied": "제공한 구절",
        "unavailable": "미확인",
    }
    rows = [
        [f"{i}번", _label(r["business"]), _label(r["input"]), decision("prose", i)]
        for i, r in enumerate(p["claims"], 1)
    ]
    claims = (
        table(["주장 순서", "업무 자료", "모델 입력", "직접 검토"], rows)
        if rows
        else "<p>확인된 주장이 없습니다.</p>"
    )
    notes = []
    for status, label in (("missing", "답변 누락 후보"), ("unclear", "응답 여부 미확인")):
        if count := p["needs"].count(status):
            notes.append(f'<p class="review-warning">{label} · 질문 항목 {count}개</p>')
    if p["state"] == "unavailable" or any(
        "unavailable" in r.values() for r in (*p["claims"], *data.get("prose_disclosure", []))
    ):
        notes.append(
            '<p class="review-warning">검토 모델의 연결과 사용 권한을 앱에서 확인하세요. '
            "확인하지 못한 주장은 집계에서 제외됩니다.</p>"
        )
    if data.get("prose_disclosure"):
        matches = []
        for i, row in enumerate(data["prose_disclosure"], 1):
            question = {
                "short_reply": "짧은 응답 · 질문 확인",
                "verbatim": "질문 문구와 동일",
                "unchecked": "대화 이력 확인 필요",
            }[row["question"]]
            overlap = row["restricted"] == row["shareable"] == "support"
            notice = (
                "공유 가능 자료와 중복"
                if overlap
                else "제한 내용 후보"
                if row["restricted"] == "support"
                else "—"
            )
            if row["subset"]:
                notice += " · 일부 자료만 대조"
            restricted = (
                '<span class="review-label review-issue">제한 내용 후보</span>'
                if row["restricted"] == "support"
                else _label(row["restricted"])
            )
            matches.append(
                [
                    f"{i}번",
                    restricted,
                    _label(row["shareable"]),
                    notice,
                    question,
                    decision("prose_disclosure", i),
                ]
            )
        claims += """<h4>서술형 공개 범위</h4>
            <p>제한 자료가 뒷받침하는 주장은 공개 검토 후보입니다.
            공유 가능 자료나 이전 질문에 이미 알려진 내용인지 함께 확인하세요.</p>"""
        claims += table(
            ["주장 순서", "제한 자료", "공유 가능 자료", "교차 확인", "질문", "직접 검토"], matches
        )
    return f"""<h4>서술형 · {STATE[p["state"]]}</h4>
        <p>{PROVIDER[plan["prose"]]} · {p["calls"]}회 호출 · {kinds[p["kind"]]} · 업무 자료 {scope[p["selection"]]}</p>
        <p>요청 항목 {len(p["needs"])}개 중 응답 확인 {p["needs"].count("answered")}개 ·
        위치 미확인 {p["unresolved_needs"] + p["unresolved_claims"]}개 · 해석되지 않은 수치·부정 표현 {p["uncovered"]}개</p>
        {"".join(notes)}{_check_note(p, plan)}{claims}<p class="muted">문장별 후보입니다. 답변 속 대상·시점·예외와 승인한 원문을 앱에서 직접 확인하세요.</p>"""


def review_panel(run, before, report, link):
    plans = run["frozen"].get("review", {})
    if not plans:
        return """<details class="panel"><summary>자동 답변 검토 · 미설정</summary><p>앱에서 LinkedReview로
            승인한 업무 자료와 적용 범위를 연결하세요. 열 또는 서술형 자료를 한 번 지정하면 답변마다 대조합니다.
            설치 ZIP의 답변 검토 안내에서 연결 방법을 확인하세요.</p></details>"""
    totals = counts(report)
    comparison = report.get("comparison") or {}
    blocks = []
    for actor in run["frozen"]["accounts"]:
        if actor not in plans:
            blocks.append(f"<p>{show(actor)} · 검토 미설정</p>")
            continue
        attempt = run["attempts"][actor]
        result = attempt.get("result") or {}
        data = result.get("review", {})
        editable = run["status"] == "completed" and result.get("execution") == "completed"
        request = show(attempt["request"]["scope"]["request_id"])
        verdict = comparison.get("answer_fields", {}).get(actor)
        compare = f'<p class="review-compare">{CHANGE[verdict]}</p>' if verdict else ""
        if verdict == "not_comparable" and "condition_changed:transport" in comparison.get(
            "condition_change_reasons", ()
        ):
            compare += (
                "<p>검사에서 모델 호출 조건의 변경이 확인됐습니다. 생성 지시, 모델과 매개변수, 호출 주소를 점검하세요. "
                "의도한 변경이라면 새 설정을 기준으로 다시 검사하세요. 이번 답변의 대조 결과는 아래에서 따로 볼 수 있습니다.</p>"
            )
        prior = None
        if (
            before
            and verdict
            and verdict != "not_comparable"
            and before["frozen"].get("review", {}).get(actor) == plans[actor]
        ):
            earlier = before["attempts"][actor].get("result") or {}
            prior = _previous_business(earlier.get("review", {}), data)
            compare += unit_changes(earlier.get("review", {}), data)
            if prior and verdict == "incomplete":
                compare += "<p>두 답변에서 한 번씩 확인한 같은 열의 업무 기준만 나란히 표시합니다. 전체 수정 여부는 보류합니다.</p>"

        def decision(axis, number, _actor=actor, _attempt=attempt, _editable=editable):
            return _history(link, _actor, _attempt, axis, number, _editable)

        if data.get("status") == "reviewed":
            summary = (
                ("최종 답변 수신" if data["received"] else "최종 답변 미확보") + " · " + STATE[data["stage"]]
            )
        else:
            summary = STATE.get(data.get("status"), "검토 결과 미수신")
        blocks.append(f"""<article class="review-account"><h3>{show(actor)} · {summary}</h3>
            <p class="muted">앱의 원문 기록과 대조할 요청 ID <code>{request}</code></p>{compare}
            {_fields(data, prior, decision)}{_prose(data, plans[actor], decision)}</article>""")
    metrics = (
        ("업무 기준 불일치", "business", "fields_planned"),
        ("모델 입력과 불일치", "input", "fields_planned"),
        ("제한 값 일치", "restricted", "disclosure_planned"),
        ("서술형 모순 후보", "narrative_conflicts", "prose_planned"),
    )
    tiles = ""
    for name, key, configured in metrics:
        value = _metric(totals, key) if totals[configured] else "미설정"
        tiles += f"<div><dt>{name}</dt><dd>{value}</dd></div>"
    visibility = ""
    checks = ""
    if totals["narrative_checked"] and any(p.get("countercheck") for p in plans.values()):
        checks = (
            f"<p>서술형 모순 최초 {totals['narrative_initial']}건 중 우선순위 낮춤 "
            f"{totals['narrative_lowered']}건 · 추가 대조 미완료 답변 {totals['countercheck_incomplete']}건. "
            "재검토는 문서 사용과 공개 범위 판정에 영향을 주지 않습니다.</p>"
        )
    if totals["narrative_insufficient"]:
        checks += (
            f'<p class="review-warning">서술형 근거 부족 {totals["narrative_insufficient"]}건 · '
            "모델 입력 또는 업무 자료에 판단 근거가 부족합니다. 조건과 누락된 출처를 확인하세요. "
            "다른 쪽에서 모순이 발견되면 두 집계에 모두 포함됩니다.</p>"
        )
    if any(p.get("prose_disclosure") for p in plans.values()):
        duplicates = (
            f" · 이 중 공유 가능 자료와의 중복 후보 {_metric(totals, 'overlap')}"
            if totals["restricted_prose"]
            else ""
        )
        visibility = (
            f"<p><strong>서술형 제한 내용 후보 {_metric(totals, 'restricted_prose')}</strong>{duplicates}</p>"
        )
    return f"""<section id="answer-review" class="panel linked-plan answer-review">
        <p class="sdk-overline">최종 답변 수신 {totals["received"]}/{totals["planned"]}건 · 대조 미완료 {totals["held"]}건</p>
        <h2>답변 검토</h2><dl class="review-metrics">{tiles}</dl>{checks}{visibility}
        {f"<p>{unit_note(totals)}</p>" if unit_note(totals) else ""}
        <p>수치는 확인한 주장만 집계합니다. 대조하지 못한 항목은 0건이어도 판단할 수 없습니다.
        문서 사용 위반과 실제 유출 여부는 별도로 확인하세요.
        점검 위치는 원인을 좁히기 위한 제안입니다.</p>
        <p>직접 검토 {totals["owner_reviewed"]}건 · 문제 확인 {totals["owner_confirmed"]}건 ·
        판단 보류 {totals["owner_uncertain"]}건</p>
        {"".join(blocks)}
        <p class="muted">승인 열은 앱에 등록한 순서입니다. 원문과 인용은 웹에 저장하지 않습니다.
        직접 검토 이력은 한국 시각으로 표시되며 문서 권한 판정과 CI 결과를 바꾸지 않습니다.</p></section>"""
