"""Finite template selection. Neither application callbacks nor free text are web inputs."""

from __future__ import annotations

from itertools import groupby

from psycopg.types.json import Jsonb

from redrag.sdk.questions import MAX_SELECTED, drafts, selected
from redrag.service.store import StoreError
from redrag.service.web_runs import show
from redrag.service.web_sdk_views import _snippet


def choose(db, project, device, row, fields):
    if not row or not row["confirmed"] or fields.get("stamp") != row["stamp"]:
        raise StoreError("questions_changed")
    current = drafts(row["display"])
    keys = [draft.key for draft in current if fields.get("q_" + draft.key) == "on"]
    if set(fields) != {"stamp", *("q_" + k for k in keys)}:
        raise StoreError("questions_changed")
    if len(keys) > MAX_SELECTED:
        raise StoreError("too_many_questions")
    db.execute("""
        UPDATE redrag.guided_inventory SET selected_questions=%s,revision=revision+1,
            updated_at=clock_timestamp() WHERE project_id=%s AND device_id=%s
    """, (Jsonb(keys), project, device))


def export(row):
    if not row or not row["confirmed"]:
        raise StoreError("questions_changed")
    try:
        selected(row["display"], row["selected_questions"])
    except ValueError:
        raise StoreError("questions_changed") from None
    return {"inventory": row["display"], "selected": row["selected_questions"]}


def question_link(base, row):
    if not row["confirmed"]:
        return '<p class="muted">정보를 확인하고 저장하면 문서별 일반 질문을 자동으로 만듭니다.</p>'
    count = len(row["selected_questions"])
    action = f"선택한 질문 {count}개 확인" if count else "추천 질문 고르기"
    button = f'<a href="{base}/questions" class="button button-primary">{action}</a>'
    if not count:
        return button
    try:
        choices = selected(row["display"], row["selected_questions"])
    except ValueError:
        return button + '<p class="notice">추천 양식이 바뀌었습니다. 질문을 다시 선택하세요.</p>'
    rows = "".join(f"<li>{show(q.doc_id)} · {show(q.version)} — {show(q.text)}</li>" for q in choices)
    return button + f"""<details class="wide"><summary>웹에서 선택한 질문 초안 보기</summary>
        <ul class="sdk-notes">{rows}</ul>
        <p>앱에서 수정한 문장은 여기에 표시되지 않습니다. 실제 실행 문장은 앱에서 확인하세요.</p></details>"""


def question_page(base, row, *, saved=False, error=False):
    if not row["confirmed"]:
        raise StoreError("questions_changed")
    saved_keys = row["selected_questions"]
    suggestions = drafts(row["display"])
    active = {q.key for q in suggestions if q.key in saved_keys}
    alert = ""
    if error:
        alert = f'<p class="error" role="alert">한 번에 {MAX_SELECTED}개까지 선택하세요. 직전 선택을 유지했습니다.</p>'
    elif len(active) != len(saved_keys):
        alert = '<p class="notice">질문 양식이 바뀌었습니다. 현재 목록을 확인하고 다시 저장하세요.</p>'
    elif saved:
        alert = f'<p class="notice" role="status">질문 {len(active)}개를 저장했습니다. 아래에서 앱 연결 방법을 확인하세요.</p>'
    blocks = []
    for (doc, version), items in groupby(suggestions, key=lambda q: (q.doc_id, q.version)):
        options = "".join(f"""<label><input type="checkbox" name="q_{q.key}"{" checked" if q.key in active else ""}>
                          <span>{show(q.text)}</span></label>""" for q in items)
        blocks.append(f'<fieldset class="sdk-questions"><legend>{show(doc)} · {show(version)}</legend>{options}</fieldset>')
    snippet = _snippet('''# 연결된 앱에서 선택 목록을 확인합니다. 이 호출은 모델을 실행하지 않습니다.
choices = project.selected_questions()
if choices:
    first = choices[0]
    # first.text를 검토하고 필요하면 first.edited("수정한 질문")을 사용하세요.''')
    return f"""<div class="stack"><a href="{base}">← 프로젝트로 돌아가기</a>{alert}
        <form method="post" class="stack" action="{base}/questions" data-question-form="{MAX_SELECTED}">
        <input type="hidden" name="stamp" value="{row["stamp"]}">
        <section class="panel stack"><div><p class="sdk-overline">일반 업무 질문 · {len(suggestions)}개 제안</p>
        <h2>앱에서 사용할 질문을 고르세요</h2>
        <p>제목과 설명의 주제를 바탕으로 버전마다 세 가지 질문을 만들었습니다.
        실제 문서로 답할 수 있는지 확인하세요. 선택만으로 모델 호출이나 비용이 발생하지 않습니다.</p></div>
        <div class="action-group" data-question-actions hidden>
        <button type="button" data-question-first>버전마다 첫 질문 선택 · 최대 {MAX_SELECTED}개</button>
        <button type="button" data-question-clear>선택 해제</button></div>
        <p data-question-count role="status">{len(active)}개 선택 · 최대 {MAX_SELECTED}개</p>
        {''.join(blocks)}
        <div class="action-group"><button type="submit" class="button-primary">선택 저장</button>
        <a href="{base}/catalog">제목과 설명 수정</a></div></section></form>
        <section class="panel stack"><h2>내 앱에서 확인하고 사용하기</h2>
        <p><code>watch</code>를 실행한 터미널로 돌아가 Enter를 누르세요. 선택한 버전에만 있는 정상 답변 확인값을
        입력하고 호출 한도를 승인하세요. 프로젝트에서 준비 질문을 실행한 뒤 정책을 직접 확정합니다.</p>
        <details><summary>기존 테스트에 직접 연결하기</summary>
        <p>연결한 Python 환경에서 목록을 불러오세요. 문서 ID·버전이 같은지 확인하고 질문과 정상 답변을 검토하세요.
        앱에서 수정한 문장은 웹에 저장되지 않습니다. 재검사에는 처음 사용한 문장을 그대로 사용하세요.</p>
        {snippet}</details><details><summary>OpenAI API로 질문 표현 바꾸기</summary>
        <p>앱에서 <code>openai_paraphrases</code>를 직접 실행하면 제목이 포함된 질문 한 개를 OpenAI에 보냅니다.
        비용이 발생합니다. 외부로 보내도 되는 질문만 선택하세요. 키는 앱 환경에만 설정합니다.</p>
        <p>내려받은 연동 예시의 <code>review_questions</code>를 참고하세요.
        제안은 검사에 자동으로 쓰이지 않으며 권한표도 그대로 유지됩니다.</p></details>
        <a class="button" href="{base}">프로젝트로 돌아가기</a></section></div>"""
