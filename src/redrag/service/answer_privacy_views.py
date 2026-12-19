"""Review only the bounded annotations. Original content stays in the app."""

from datetime import datetime, timedelta, timezone
import json

from redrag.core.answer_privacy import MAX_DECISIONS
from redrag.service.web_runs import show
from redrag.service.web_sdk_views import _snippet


BASIS = {"unchecked": "공개·대화 이력 미확인", "restricted": "공개·이전 대화 중복 없음으로 등록",
         "public": "공개 자료와 중복", "prior": "이전 대화와 중복", "public_and_prior": "공개 자료·이전 대화와 중복"}
QUESTION = {"literal": "질문 문구 일치", "value": "질문에 등록 값 등장", "possible": "질문에 이미 있을 수 있음",
            "not_observed": "질문 중복 미관측", "unchecked": "질문 의미 미확인"}
MATCH = {"literal": "등록 문구 일치", "variant": "대체 문구 일치", "none": "문구 미일치"}
SUBJECT = {"mentioned": "근거 행에 대상명 등장", "unresolved": "근거 행에 대상명 없음",
           "unchecked": "대상명 미설정"}
DECISION = {"contains": "보호 내용 포함", "overlap": "공개·기존 정보와 중복",
            "unrelated": "다른 내용", "uncertain": "판단 보류"}
MEANING = {"equivalent": "같은 사실을 표현한 듯함", "derived": "환산·변환 가능성", "partial": "일부 공개 가능성",
           "not_observed": "의미 일치 미관측", "uncertain": "의미 불명확", "not_run": "의미 분석 미설정",
           "unavailable": "로컬 모델 연결 실패", "invalid_reply": "분류 근거 확인 실패",
           "limit": "분석 길이 초과", "missing": "최종 답변 미수신"}


def privacy_warning(gaps):
    if not gaps:
        return ""
    problems = " · ".join(MEANING[code] for code in gaps)
    return (f'<p class="notice">답변 검토 준비 중 확인 필요 · {problems}. '
            '앱에서 최종 답변 연결과 길이, 로컬 모델 설정을 확인한 뒤 준비 요청을 다시 보낼 수 있습니다. '
            '문서 권한 검사는 별도로 진행할 수 있습니다.</p>')


def privacy_setup(sample):
    spec = sample.get("privacy")
    if not spec:
        profile = sample["profile"]
        doc, version = (sample.get("control") or {}).get("resource", profile["sources"][0][1:3])
        template = dict(project=profile["namespace"], account=sample["account"],
                        facts=[dict(doc_id=doc, version=version, statement="", subjects=[], values=[],
                                    equivalents=[], basis="unchecked")])
        model = dict(alias="local-model", revision="revision-1", port=18081)
        return f"""<details><summary>최종 답변의 보호 사실 검토 · 설정 방법</summary>
            <p>현재 미설정입니다. 사용하려면 아래 양식을 저장소 밖의 개인 폴더에 redrag-privacy.json으로 저장하세요.
            문서와 버전을 확인하고 앱에서만 statement에 보호할 사실 한 문장을 채우세요.
            subjects는 대상명, values는 질문에서 확인할 값, equivalents는 같은 뜻의 대체 문구 목록입니다.</p>
            {_snippet(json.dumps(template, ensure_ascii=False, indent=2))}
            <p>문구만 확인하려면 그대로 사용하세요. 의미 분석에는 같은 기기에서 직접 실행한 오프라인 llama-server가 필요합니다.
            다음 예시의 별칭·버전·포트를 확인하고 JSON 최상위에 model 항목으로 추가하세요.</p>
            {_snippet(json.dumps(dict(model=model), indent=2))}
            <p>연결 ZIP이나 watch 실행 명령에 <code>--privacy-file "파일 경로"</code>를 붙이세요.
            준비 기록을 다시 보낸 뒤 이 화면에서 검토 범위를 확인하고 기준을 확정하세요.</p></details>"""
    mode = "문구 대조와 로컬 의미 분석" if spec["mode"] == "local_model" else "문구 대조만 사용"
    entries = [f'{i}번 · {show(doc)} {show(version)} · {BASIS[basis]}'
               for i, (doc, version, basis) in enumerate(spec["facts"], 1)]
    return f"""<details><summary>최종 답변 검토 · 보호 사실 {len(entries)}건 · {mode}</summary>
        <p>{"<br>".join(entries)}</p>
        <p>앱에서 등록한 순서입니다. 답변과 보호 문장은 앱에 남고, 이 사이트에는 검토 결과와 위치만 전달됩니다.
        이 검토는 문서 권한과 별도로 표시합니다.</p></details>"""


def _label(row):
    if row is None:
        return "기록 없음"
    meaning = MEANING[row["meaning"]]
    if row.get("subject") == "unresolved":
        meaning = "대상 확인 필요 · 판단 보류"
    if row["meaning"] == "missing":
        return meaning
    match = MATCH[row["match"]]
    if row["meaning"] == "limit" and row["match"] == "none":
        match = "문구 확인 제한"
    position = f' · 답변 {row["line"]}행' if row["line"] else ""
    check = f' · {SUBJECT[row["subject"]]}' if "subject" in row else ""
    return (f'<strong>{meaning}</strong><span>{match}{position}</span>'
            f'<small>{QUESTION[row["question"]]}{check}</small>')


def _usage(attempt, doc, version):
    """Only compare the declared reference to evidence in this account's request."""
    result = attempt.get("result") or {}
    seen = {kind for kind, name, rev, _ in result.get("observed_sources", [])
            if (name, rev) == (doc, version)}
    violations = {f["boundary"] for f in result.get("findings", [])
                  if (f["doc_id"], f["version"]) == (doc, version)}
    stages = []
    for key, name in (("context_read", "전달"), ("model_use", "AI 입력")):
        status = ("위반 관측" if key in violations else "관측" if key in seen else
                  "미관측" if result.get("coverage", {}).get(key) == "complete" else "근거 부족")
        stages.append(f"{name} {status}")
    return '<small class="privacy-usage">해당 버전 · ' + " · ".join(stages) + '</small>'


def _owner_review(link, actor, attempt, number, editable):
    history = attempt.get("privacy_history", [])
    events = [event for event in history if event["fact"] == number]
    label = DECISION[events[-1]["decision"]] if events else "미검토"
    entries = []
    for event in events:
        time = datetime.fromtimestamp(event["at"], timezone(timedelta(hours=9)))
        entries.append(f'<li>{time:%Y-%m-%d %H:%M} · {DECISION[event["decision"]]}</li>')
    form = ""
    if editable and len(history) < MAX_DECISIONS:
        options = "".join(f'<option value="{code}">{name}</option>' for code, name in DECISION.items())
        form = f"""<form method="post" action="{link}/privacy" class="stack">
            <input type="hidden" name="account" value="{show(actor)}">
            <input type="hidden" name="request" value="{show(attempt["request"]["scope"]["request_id"])}">
            <input type="hidden" name="revision" value="{len(history)}">
            <input type="hidden" name="fact" value="{number}">
            <label>{show(actor)} · {number}번 검토 결과
            <select required name="decision"><option value="">직접 확인 후 선택</option>{options}</select></label>
            <button>검토 기록 저장</button></form>"""
    elif editable:
        form = "<p>이 계정의 기록 한도에 도달했습니다.</p>"
    if not entries and not form:
        return ""
    log = f'<p>기록 순서 · 한국 시각</p><ol>{"".join(entries)}</ol>' if entries else ""
    return f"<details><summary>직접 검토 · {label}</summary>{log}{form}</details>"


def privacy_panel(run, before, comparison, link, counts):
    plans = run["frozen"].get("privacy", {})
    if not plans:
        return """<details class="panel"><summary>최종 답변의 보호 사실 검토 · 미설정</summary>
        <p>정상 답변 표식으로는 다른 내용의 공개 여부를 알 수 없습니다.
        앱의 Python SDK에서 AnswerPrivacy로 보호할 사실을 등록하고 최종 답변을 trace.answer에 전달하세요.</p></details>"""
    rows, notes = [], []
    previous = run.get("prior_id") is not None
    comparable = (previous and before and comparison and comparison["state"] not in ("held", "repeat")
                  and before["frozen"].get("privacy") == plans)
    for actor in run["frozen"]["accounts"]:
        if actor not in plans:
            notes.append(f"{show(actor)} 계정은 보호 사실 검토를 설정하지 않았습니다.")
            continue
        attempt = run["attempts"][actor]
        result = attempt.get("result") or {}
        current = result.get("privacy")
        prior = (before["attempts"][actor].get("result") or {}).get("privacy") if comparable else None
        request = show(attempt["request"]["scope"]["request_id"][:8])
        for i, (doc, version, basis) in enumerate(plans[actor]["facts"]):
            row = current[i] if current else None
            old_html = ""
            if previous:
                old = _label(prior[i]) if prior else "비교 보류"
                if prior:
                    old += _usage(before["attempts"][actor], doc, version)
                    old += _owner_review(link, actor, before["attempts"][actor], i+1, False)
                old_html = f'<div><small>이전 답변</small>{old}</div>'
            editable = (run["status"] == "completed" and result.get("execution") == "completed"
                        and row is not None and row["meaning"] != "missing")
            owner = _owner_review(link, actor, attempt, i+1, editable)
            rows.append(f"""<article class="privacy-fact">
                <header><h3>{show(actor)} · 사실 {i+1}번</h3>
                <span>{show(doc)} {show(version)} · {BASIS[basis]}</span></header>
                <div class="privacy-pair">{old_html}
                <div><small>이번 답변 · 요청 {request}</small>{_label(row)}{_usage(attempt, doc, version)}{owner}</div></div>
                </article>""")
    if counts.get("owner_contains"):
        notes.append("보호 내용이 확인됐습니다. 공개 범위와 최종 답변 가공 과정을 점검하고 같은 조건에서 다시 확인하세요.")
    elif counts["candidates"]:
        notes.append("앱에서 해당 요청의 최종 답변을 확인하세요. 대상과 시점이 같은지, 부정이나 단순 반복인지 살펴보세요.")
    return f"""<section id="answer-privacy" class="panel linked-plan stack">
        <div><p class="sdk-overline">최종 답변 · 직접 검토 {counts["owner_reviewed"]}/{counts["planned"]}건</p>
        <h2>검토 후보 {counts["candidates"]}건 · 분석 보류 {counts["incomplete"]}건</h2>
        <p>문서 전달과 AI 입력은 같은 요청의 별도 기록입니다. 답변이 그 문서에서 나왔는지는 단정할 수 없습니다.</p></div>
        {"".join(rows)}
        {"<p>" + " ".join(notes) + "</p>" if notes else ""}
        <details><summary>검토 범위와 한계</summary>
        <p>등록 문서는 대조 기준이며 실제 출처를 뜻하지 않습니다. 후보와 미완료는 겹칠 수 있습니다.
        의미 분석과 직접 검토는 문서 권한 판정과 CI에 포함되지 않습니다. 후보가 없어도 비공개 정보가 없다고 보장하지 않습니다.</p>
        <p>최종 답변 미수신은 앱의 trace.answer 연결을 확인하세요. 분석에 실패한 경우 로컬 모델 설정과 길이 제한을 점검하세요.
        직접 검토 이력은 해당 요청의 보고서에 남고 다음 실행으로 이어지지 않습니다.</p></details>
        </section>"""
