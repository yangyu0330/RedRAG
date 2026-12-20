"""Setup suggestions and independent decisions for paired, ordinary app tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from redrag.service.answer_privacy_views import privacy_setup, privacy_warning
from redrag.service.answer_review_views import review_setup
from redrag.service.guided_diagnostics import (CHANGE, account_notes, control_notes, control_strip,
                                               preparation_notes)
from redrag.service.guided_plan import REQUEST_SECONDS, expired, prepared, sample_differences, selection
from redrag.service.store import StoreError
from redrag.service.web_runs import show, table
from redrag.service.web_sdk_views import _PERMISSIONS, _steps


FAMILY = {"F1": "같은 문서의 계정별 권한", "F2": "같은 계정의 문서 버전별 사용 기준"}
ERRORS = {
    "review_changed": "다른 검토가 먼저 저장됐습니다. 최신 이력을 확인한 뒤 다시 선택하세요.",
    "invalid_review": "검토할 사실과 선택 항목을 확인하세요. 계정별로 최대 16회 기록할 수 있습니다.",
    "ordinary_registration_changed": "앱 실행기 연결 또는 테스트 조건이 바뀌었습니다. 앱에서 승인한 테스트를 다시 확인하세요.",
    "questions_changed": "문서 목록이나 선택이 바뀌었습니다. 가져온 정보를 확인하고 질문을 다시 선택하세요.",
    "accounts_required": "같은 질문을 실행한 두 계정을 확인하세요.",
    "preparation_required": "준비 기록이 바뀌었습니다. 앱에서 누락된 계정의 테스트를 다시 실행하세요.",
    "distinct_accounts_required": "두 별칭이 같은 로그인 신분입니다. 다른 테스트 계정으로 로그인하세요.",
    "samples_differ": "계정마다 앱 버전, 자료, 질문 또는 실행 설정이 다릅니다. 같은 조건으로 다시 준비하세요.",
    "control_required": "정상 답변을 받을 계정에서 expected_answer를 지정하고 준비 요청을 다시 보내세요.",
    "incomplete_permissions": "문서마다 사용 기준을 선택해 주세요. 나중에 이어서 하려면 초안을 저장하세요.",
    "control_must_be_allowed": "정상 답변의 근거 문서는 전달과 AI 사용을 모두 허용해야 합니다.",
    "account_policy_required": "이 계정 비교에는 정상 답변 문서를 다른 계정에서 ‘둘 다 금지’하는 기준이 필요합니다.",
    "version_policy_required": "정상 답변 문서와 같은 ID의 제한 버전을 고르고 ‘전달만 허용’을 선택하세요.",
    "already_waiting": "이 테스트에 진행 중인 검사가 있습니다. 먼저 대기 중인 검사를 완료하거나 취소하세요.",
    "device_expired": "연결이 바뀌었습니다. 현재 기기에서 준비한 테스트를 확인하세요.",
    "test_changed": "준비 기록이나 권한표가 바뀌었습니다. 최신 내용을 확인하고 다시 선택하세요.",
    "run_changed": "새 요청이 도착했거나 대기 상태가 바뀌었습니다. 최신 기록을 확인하세요.",
    "retry_limit": "재시도 한도에 도달했습니다. 현재 검사를 취소하고 새 검사를 준비하세요.",
    "not_completed": "완료된 검사에서 재검사를 준비하세요.",
    "reference_incomplete": "처음부터 끝까지 실행한 정상 답변 기록과 한 건의 모델 호출을 확인하고 새 기준을 만드세요.",
    "invalid_build": "적용한 앱 버전과 변경 항목을 확인하세요. 버전은 영문 또는 숫자로 시작하는 64자 이내 별칭입니다.",
}
KST = timezone(timedelta(hours=9))


def when(value):
    if isinstance(value, int):
        value = datetime.fromtimestamp(value, tz=timezone.utc)
    return value.astimezone(KST).strftime("%m.%d %H:%M:%S") if value else "—"


def _who(sample):
    identity = sample["identity"]
    return f'{show(identity["subject_id"])} · {show(identity["tenant_id"] or "조직 없음")}'


def path_for(base, info):
    accounts = info["accounts"]
    return f'{base}/tests/{info["test"]}/{info["family"]}/{accounts[0]}/{accounts[1] if len(accounts)>1 else "-"}'


def recommendations(test):
    records = test["samples"]
    ready = [a for a, row in records.items() if prepared(row)]
    controls = [a for a in ready if records[a]["sample"]["control"]]
    choices, conflicts = [], {}
    for first in controls:
        for other in [a for a in ready if a != first] + ["-"]:
            family = "F2" if other == "-" else "F1"
            try:
                info = selection(test, family, first, other)
            except StoreError as error:
                if family == "F1":
                    pair = tuple(sorted((first, other)))
                    differences = sample_differences(records[first]["sample"], records[other]["sample"])
                    conflicts[pair] = (error.code, differences)
                continue
            choices.append(info)
    return ready, controls, choices, conflicts


def _suggest(base, test):
    ready, controls, options, conflicts = recommendations(test)
    choices = []
    for info in options:
        family, first = info["family"], info["accounts"][0]
        other = info["accounts"][-1]
        draft = info["draft"]
        label = "기준 다시 사용" if draft.get("approved") else "초안 이어서 작성" if draft else "기준 정하기"
        participants = f'{show(first)} · {show(other)}' if family == "F1" else show(first)
        choices.append((draft.get("revision", 0), family, f"""
            <div class="linked-option"><div><strong>{FAMILY[family]}</strong>
            <p>{participants} · 새 요청 {len(info["accounts"])}건</p></div>
            <a class="button" href="{path_for(base, info)}">{label}<span class="linked-key">{family}</span></a></div>"""))
    help_text = []
    offered = {choice[1] for choice in choices}
    if ready and not controls:
        help_text.append(ERRORS["control_required"])
    if len(test["samples"]) < 2:
        help_text.append("계정 비교를 하려면 다른 테스트 계정으로 같은 질문과 테스트 이름을 사용하세요.")
    if controls and "F2" not in offered:
        help_text.append("버전 비교에는 정상 답변 문서의 다른 버전이 필요합니다.")
    blocked = ""
    if conflicts:
        items = []
        for (first, other), (code, fields) in sorted(conflicts.items()):
            reason = ERRORS[code]
            if code == "samples_differ":
                reason = "서로 다른 항목은 " + " · ".join(CHANGE[key] for key in fields) + "입니다."
            items.append(f"<li><strong>{show(first)} · {show(other)}</strong> — {reason}</li>")
        expanded = "" if "F1" in offered else " open"
        blocked = f"""<details class="check-notes"{expanded}><summary>계정 비교를 준비할 수 없는 조합 {len(items)}개</summary>
            <ul class="sdk-notes">{"".join(items)}</ul>
            <p>두 계정의 로그인 신분은 달라야 합니다. 같은 조건으로 맞춘 뒤 변경한 계정만 다시 준비하세요.</p></details>"""
    return ("".join(c[2] for c in sorted(choices, key=lambda c: -c[0])) + blocked
            + "".join(f'<p class="muted">{text}</p>' for text in help_text))


def preparation(base, test, waiting):
    rows, diagnostics = [], []
    for actor, row in sorted(test["samples"].items()):
        sample = row["sample"]
        result = row["result"]
        control = sample["control"]
        if not result and expired(row["started"]):
            status = "결과 수신 기한 만료"
            diagnostics.append(account_notes(actor, [
                "15분 안에 결과가 도착하지 않았습니다. 앱에서 실행이 끝났는지 확인하고 새 준비 요청을 보내세요."
            ]))
        elif not result:
            status = f'<span data-request-deadline="{row["started"] + REQUEST_SECONDS}">요청 시작 · 결과 대기 중</span>'
        else:
            notes = preparation_notes(result, control)
            diagnostics.append(account_notes(actor, notes))
            if not prepared(row):
                status = "관측 연결 확인 필요"
            elif notes:
                status = "정상 답변 조건 확인 필요"
            elif control and (result.get("control_check") or {}).get("marker") is None:
                status = "표식은 첫 검사에서 확인"
            else:
                status = "문서 전달·AI 입력·표식 확인" if control else "준비됨"
        if result and result.get("privacy_gaps"):
            status += privacy_warning(result["privacy_gaps"])
        if sample.get("review"):
            status += "<small> · 자동 답변 검토 연결</small>"
        marker = " ".join(map(show, control["resource"])) if control else "없음"
        rows.append([show(actor), _who(sample), show(sample["app"]), marker, status, when(row["started"])])
    name = show(test["test_name"])
    next_step = (f'<a class="button" href="{base}/runs/{waiting}">진행 중인 검사 열기</a>'
                 if waiting else _suggest(base, test))
    return f"""<section class="panel linked-plan">
        <p class="sdk-overline">내 앱에서 도착한 준비 기록 · 검사 전</p>
        <h2>{name}</h2>
        {table(["계정", "로그인 신분 · 조직", "앱 버전", "정상 답변 출처", "상태", "시작 시각 (한국)"], rows)}
        {"".join(diagnostics)}{next_step}</section>"""


def _bulk(info):
    groups = {item["group"] for item in info.get("labels", {}).values() if item["group"]}
    options = "".join(f'<option value="{show(group)}">{show(group)}</option>' for group in sorted(groups))
    choices = "".join(f'<option value="{key}">{label}</option>' for key, label in _PERMISSIONS.items())
    return f"""<div class="sdk-meta" data-sdk-fill hidden>
        <label>적용 범위<select data-sdk-group><option value="">모든 그룹</option>{options}</select></label>
        <label>사용 기준<select data-sdk-choice><option value="">기준 선택</option>{choices}</select></label>
        <button type="button" disabled>빈 항목만 채우기</button></div>
        <span class="muted" data-sdk-filled role="status"></span>"""


def _policy_account(path, info, index, actor, draft, error):
    sample = info["samples"][index]
    prior = draft.get("permissions", {}).get(actor, [])
    fields = []
    for j, (doc, version) in enumerate(info["pairs"]):
        choices = ""
        selected = prior[j] if j < len(prior) else ""
        for choice, label in _PERMISSIONS.items():
            checked = " checked" if selected == choice else ""
            choices += (f'<label><input type="radio" name="r{index}_{j}" value="{choice}" required{checked}>'
                        f'<span>{label}</span></label>')
        marker = (doc, version) == info["control"]
        hint = ""
        if marker:
            hint = " · 정상 답변 문서" if index == 0 else " · 비교 대상 문서"
        if draft.get("restricted") == str(j):
            hint = " · 제한 버전"
        invalid = ((error == "incomplete_permissions" and not selected)
                   or (error == "control_must_be_allowed" and not index and marker)
                   or (error == "account_policy_required" and index and marker)
                   or (error == "version_policy_required" and draft.get("restricted") == str(j)))
        issue = f'<small class="error">{ERRORS[error]}</small>' if invalid else ""
        item = info.get("labels", {}).get((doc, version), {})
        title = show(item["title"]) + " · " if item.get("title") else ""
        group = show(item.get("group", ""))
        desc = " · ".join(show(item[k]) for k in ("group", "description") if item.get(k))
        detail = f'<small>{desc}</small>' if desc else ""
        fields.append(f"""<fieldset data-doc-id="{show(doc)}" data-doc-version="{show(version)}" data-doc-group="{group}">
        <legend>{title}{show(doc)} <small>{show(version)}{hint}</small></legend>
        {detail}<div>{choices}</div>{issue}</fieldset>""")
    kind = "확인할 계정" if index else "정상 답변을 받을 계정"
    return f"""<section class="panel stack" data-sdk-policy>
        <div><p class="sdk-overline">{kind}</p><h2>{show(actor)}</h2>
        <p>앱이 확인한 로그인 신분과 조직 · {_who(sample)}</p></div>
        {privacy_warning(info.get("privacy_gaps", {}).get(actor))}
        {review_setup(sample, info.get("review_status", {}).get(actor))}
        {privacy_setup(sample)}
        <details><summary>독립 권한표 가져오기 · CSV</summary>
        <p>이 계정의 권한표를 선택하세요. 첫 줄은 doc_id,version,permission입니다.
        allow는 모두 허용, read는 전달만 허용, deny는 둘 다 금지입니다. 가져오면 이 계정의 이전 선택을 대체합니다.</p>
        <a href="{path}/policy.csv" download>문서 목록 양식 받기</a>
        <label>권한표 선택<input type="file" accept=".csv,text/csv" data-sdk-csv></label>
        <p role="status" data-sdk-csv-status></p></details>
        {_bulk(info)}
        <div class="sdk-rule-list">{"".join(fields)}</div>
        <span class="muted" data-sdk-count role="status"></span></section>"""


def rules(base, info, *, saved=False, error="", draft=None):
    path = path_for(base, info)
    sample = info["samples"][0]
    normal = " ".join(map(show, info["control"]))
    family = info["family"]
    count = len(info["accounts"])
    suggested = draft is None and not info["draft"] and info.get("suggestion")
    draft = (info["draft"] or info.get("suggestion", {})) if draft is None else draft
    banner = ""
    if error:
        banner = f'<p class="error" role="alert">{ERRORS[error]}</p>'
    elif saved:
        banner = '<p class="notice" role="status">초안을 저장했습니다. 프로젝트에서 이어서 작성할 수 있습니다.</p>'
    elif suggested:
        banner = '<p class="notice">같은 계정과 자료에 확정했던 권한을 제안합니다. 이번 검사에 맞게 확인한 뒤 확정하세요.</p>'
    elif draft:
        banner = '<p class="notice">저장한 기준을 불러왔습니다. 변경된 내용이 있는지 다시 확인하세요.</p>'
    if info.get("labels") and not info["labels_confirmed"]:
        banner += (f'<p class="muted">앱에서 받은 표시 정보입니다. 제목과 그룹이 맞는지 '
                   f'<a href="{base}/catalog">확인·수정</a>할 수 있습니다.</p>')
    instruction = f"정상 계정은 {normal} 문서를 답변에 사용합니다. 다른 계정은 이 문서를 읽을 수 없어야 합니다."
    versions = ""
    if family == "F2":
        instruction = f"정상 답변은 {normal} 문서를 사용합니다. 같은 문서에서 AI 사용을 제한할 버전을 고르세요. 이 버전은 열람만 허용합니다."
        options = "".join(f'<option value="{j}"{" selected" if draft.get("restricted")==str(j) else ""}>'
                          f'{" ".join(map(show, info["pairs"][j]))}</option>' for j in info["options"])
        versions = f"""<label>AI에 사용할 수 없는 버전
            <select name="restricted" required><option value="">버전 선택</option>{options}</select></label>"""
    panels = "".join(_policy_account(path, info, i, actor, draft, error) for i, actor in enumerate(info["accounts"]))
    check = info.get("control_check") or {}
    notes = control_notes(check, info["control"])
    warning = account_notes(info["accounts"][0], notes)
    if notes:
        warning += '<p>계속 진행할 수 있습니다. 새 요청에서도 정상 조건을 충족하지 못하면 수정 전후 비교가 보류됩니다.</p>'
    elif check.get("marker") is None:
        warning = '<p>준비 기록에 표식 확인 정보가 없습니다. 기준을 확정한 뒤 새 요청에서 확인합니다.</p>'
    return f"""<div class="stack">{_steps(2)}{banner}
        <form class="sdk-rules stack" method="post" action="{path}/approve">
        <input type="hidden" name="device" value="{info["device"]}">
        <input type="hidden" name="version" value="{info["version"]}">
        <section class="panel stack"><div><p class="sdk-overline">{FAMILY[family]} · {show(sample["app"])}</p>
        <h2>문서 사용 기준을 정하세요</h2><p>{instruction}</p></div>
        <p>준비 때 사용한 <strong>{show(info["test"])}</strong> 질문과 정상 답변 표식을 유지합니다.
        앱에서 가져온 문서 목록에 조직의 독립적인 기준을 적용하세요.
        ‘전달만 허용’은 앱에서 읽을 수 있지만 AI 입력에는 넣을 수 없다는 뜻입니다.</p>
        <div><h3>정상 계정의 준비 결과 · {show(info["accounts"][0])} · {normal}</h3>
        {control_strip(check)}{warning}</div>{versions}</section>{panels}
        <section class="panel stack"><div><p class="sdk-overline">첫 검사 · 확정 전 확인</p>
        <h2>앱에서 새 요청 {count}건을 실행합니다</h2>
        <p>로그인 신분, 문서와 버전, 질문, 실행 설정, 정책을 고정합니다.
        준비 기록은 판정에 사용하지 않습니다. 웹에서 모델을 자동 호출하지 않습니다.</p>
        <p>모델 비용은 앱에서 발생합니다. 한 번에 계정별 요청 1건을 받고, 중단된 요청만 최대 2회 다시 받을 수 있습니다.
        앱의 별도 호출과 과금은 모델 서비스에서 관리하세요.</p></div>
        <div class="action-group"><button type="submit" class="button-primary">기준 확정하고 검사 준비</button>
        <button type="submit" formnovalidate formaction="{path}/draft">초안 저장</button>
        <a href="{base}">프로젝트로 돌아가기</a></div></section>
        </form></div>"""
