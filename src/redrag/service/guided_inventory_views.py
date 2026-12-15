"""Reviewable SDK display metadata. These fields never enter the policy or the evidence."""

from redrag.sdk.inventory import APP_FIELDS, DOC_FIELDS
from redrag.service.guided_questions import question_link
from redrag.service.web_runs import show


_LABEL = {"name": "챗봇 이름", "description": "설명", "framework": "프레임워크", "model": "모델",
          "retriever": "검색기", "title": "제목", "group": "그룹"}


def _session_aliases(display):
    aliases = display.get("accounts")
    if not aliases:
        return ""
    return (f'<p><strong>앱에서 확인한 별칭</strong> · {" · ".join(map(show, aliases))}<br>'
            '<small>준비 요청에서 실제 로그인 상태를 다시 확인합니다. 별칭만으로 권한이 설정되지는 않습니다.</small></p>')


def inventory_summary(base, data):
    row = data["catalog"]
    if not row:
        return ""
    app, docs = row["display"]["app"], row["display"]["documents"]
    title = show(app["name"] or "연결된 앱")
    count = len({doc["doc_id"] for doc in docs})
    missing = sum(not d["title"] for d in docs)
    state = "확인 완료" if row["confirmed"] else "확인 전"
    stack = " · ".join(f'{_LABEL[k]} {show(app[k])}' for k in ("framework", "model", "retriever") if app[k])
    labels = "".join(f'<li>{show(doc["title"] or doc["doc_id"])} <small>{show(doc["version"])}</small></li>'
                     for doc in docs[:4])
    aliases = " · ".join(map(show, data["accounts"])) or "준비 요청을 기다리는 중"
    if len(docs) > 4:
        labels += f'<li>외 {len(docs)-4}개 버전</li>'
    extra = f'<p class="muted">제목이 없는 {missing}개 버전은 문서 ID로 표시합니다.</p>' if missing else ""
    if data["stale_catalog"]:
        extra += ('<p class="notice">가장 최근 준비 요청의 자료가 이 목록과 다릅니다. '
                  '해당 요청에는 이 제목과 그룹을 적용하지 않습니다. 앱에서 새 목록을 확인하고 공유하세요.</p>')
    return f"""<section class="panel stack sdk-inventory">
        <div><p class="sdk-overline">SDK로 가져온 정보 · {state}</p><h2>{title}</h2>
        <p>{show(app["description"])}</p><p class="muted">{stack}</p></div>
        <div><strong>문서 {count}개 · 버전 {len(docs)}개</strong>
        <ul class="sdk-notes">{labels}</ul>{extra}</div>
        {_session_aliases(row["display"])}
        <p><strong>준비 기록의 테스트 계정 {len(data["accounts"])}개</strong> · {aliases}</p>
        <div class="action-group"><a class="button" href="{base}/catalog">가져온 정보 확인·수정</a>
        {question_link(base, row)}</div></section>"""


def _fields(data, prefix, limits):
    return "".join(
        f'<label>{_LABEL[field]}<input type="text" name="{prefix}_{field}" maxlength="{limit}" '
        f'value="{show(data[field])}" autocomplete="off"></label>' for field, limit in limits.items()
    )


def catalog_page(base, row, *, error=False):
    display = row["display"]
    form = _fields(display["app"], "app", APP_FIELDS)
    docs = "".join(f"""<fieldset class="sdk-meta"><legend>{show(item["doc_id"])} · {show(item["version"])}</legend>
                       {_fields(item, "d" + str(i), DOC_FIELDS)}</fieldset>"""
                   for i, item in enumerate(display["documents"]))
    warning = ('<p class="error" role="alert">표시할 정보만 입력하세요. 주소, 파일 경로, 꺾쇠, '
               '이메일과 비밀값은 사용할 수 없습니다. 마지막으로 저장한 내용을 표시합니다.</p>' if error else "")
    return f"""<form class="stack sdk-inventory" method="post" action="{base}/catalog">
        <input type="hidden" name="stamp" value="{row["stamp"]}">
        <a href="{base}">← 프로젝트로 돌아가기</a>{warning}
        <section class="panel stack"><h2>앱에서 가져온 정보</h2>
        <p>사이트에 보여 줄 이름과 설명만 남기세요. 선택 항목은 비워도 됩니다.
        문서 ID나 버전은 앱에서 바꾸세요. 변경하면 문서 목록을 다시 확인합니다.</p>
        <div class="sdk-meta">{form}</div>{_session_aliases(display)}</section>
        <section class="panel stack"><h2>문서와 버전</h2>
        <p>같은 그룹의 문서는 사용 기준을 한 번에 채울 수 있습니다. 그룹만으로 사용 권한이 정해지지 않습니다.</p>
        {docs}</section>
        <section class="panel stack"><p>표시 정보를 변경하면 추천 질문을 다시 선택해야 합니다.
        검사에 쓸 권한표는 테스트별로 따로 확인합니다.
        제공한 표시 정보는 마지막 갱신 후 30일간 보관합니다.</p>
        <div class="action-group"><button type="submit" class="button-primary">정보 확인하고 저장</button>
        <a href="{base}">취소</a></div></section></form>"""
