"""Browse aliases in the active inventory. Never render source text or fragment tokens."""

from urllib.parse import urlencode

from redrag.service.web_runs import show, table

KINDS = {"added": "추가", "group": "그룹 이동", "parts": "조각 변경", "both": "그룹과 조각 변경"}


def _options(choices, selected):
    return "".join(
        f'<option value="{show(value)}"{" selected" if value == selected else ""}>{show(label)}</option>'
        for value, label in choices.items()
    )


def _href(base, **values):
    query = urlencode({k: v for k, v in values.items() if v != ""})
    return show(base + "/sources" + ("?" + query if query else ""))


def changes_note(base, summary):
    delta = summary.get("changes")
    if not delta:
        return ""
    n = sum(delta[k] for k in KINDS)
    moved = delta["group"] + delta["both"]
    link = _href(base, change="any" if n else "")
    return (
        '<p class="source-note">'
        f'<a href="{link}">최근 변경 확인</a> · 추가·변경 {n:,}개 · 목록에서 제외 {delta["removed"]:,}개'
        + (f" · 그룹 이동 {moved:,}개 포함" if moved else "")
        + "</p>"
    )


def _summary(base, summary):
    delta = summary.get("changes")
    title = f"<h2>문서·버전 {summary.get('documents', 0):,}개</h2>"
    if not delta:
        return title + "<p>다음 동기화에서 목록이 바뀌면 이전 등록본과의 차이를 확인할 수 있습니다.</p>"
    cards = "".join(
        f'<a href="{_href(base, change=key)}">{label}<strong>{delta[key]:,}개</strong></a>'
        for key, label in KINDS.items()
    )
    return (
        f'<div class="section-heading">{title}<a href="{_href(base, change="any")}">추가·변경만 보기</a></div>'
        "<p>직전 등록본과 비교한 문서·버전 수입니다. 항목을 누르면 해당 자료를 확인할 수 있습니다.</p>"
        f'<div class="source-metrics">{cards}'
        f"<div>목록에서 제외<strong>{delta['removed']:,}개</strong></div></div>"
        '<p class="source-detail">버전을 교체하면 이전 버전은 제외되고 새 버전은 추가됩니다. '
        "조각 변경은 조각의 추가·삭제 또는 내용 변경을 뜻합니다. 제외된 자료의 별칭은 이 목록에 남지 않습니다.</p>"
    )


def sources(base, summary, rows, total, *, offset, doc, version, category, change, snapshot, refreshed):
    groups = {"": "모든 그룹", **{k: f"{k} ({n:,})" for k, n in sorted(summary.get("groups", {}).items())}}
    if category and category not in groups:
        groups[category] = f"{category} (0)"
    choices = {"": "전체 자료", "any": "추가·변경 전체", **KINDS}
    form = f"""<form class="source-filters" method="get">
      <label>문서 ID<input name="doc" maxlength="64" placeholder="정확한 ID" value="{show(doc)}"></label>
      <label>버전<input name="version" maxlength="64" placeholder="모든 버전" value="{show(version)}"></label>
      <label>그룹<select name="category">{_options(groups, category)}</select></label>
      <label>최근 변경<select name="change">{_options(choices, change)}</select></label>
      <button class="button-primary" type="submit">조회</button><a href="{_href(base)}">초기화</a></form>"""
    if refreshed:
        form += '<p class="source-note" role="status">자료가 갱신되어 최신 목록의 첫 페이지를 표시합니다.</p>'
    filters = {"doc": doc, "category": category, "version": version, "change": change, "snapshot": snapshot}
    links = []
    if offset:
        links.append(f'<a href="{_href(base, **filters, offset=max(0, offset - 50))}">이전</a>')
    if total > offset + len(rows):
        links.append(f'<a href="{_href(base, **filters, offset=offset + 50)}">다음</a>')
    count = f"{offset + 1:,}–{offset + len(rows):,} / {total:,}개" if rows else f"검색 결과 {total:,}개"
    nav = f'<div class="source-pager"><strong>{count}</strong>' + " ".join(links) + "</div>"
    if rows:
        data = []
        for r in rows:
            kind = r["change_kind"]
            label = "—" if kind == "same" else f'<span class="source-change">{KINDS[kind]}</span>'
            data.append([show(r[k]) for k in ("doc", "version", "category", "fragments")] + [label])
        items = table(["문서", "버전", "그룹", "조각 수", "최근 변경"], data)
    elif offset:
        items = f'<p>이 페이지에 자료가 없습니다. <a href="{_href(base, **filters)}">처음으로 이동</a></p>'
    elif summary.get("documents", 0):
        items = '<p class="empty-state">조건에 맞는 자료가 없습니다. 문서 ID와 버전, 필터를 확인하세요.</p>'
    else:
        items = '<p class="empty-state">앱에서 문서 목록을 동기화하면 여기에 표시됩니다.</p>'
    return (
        f'<section class="panel source-summary">{_summary(base, summary)}</section>'
        f'<section class="panel source-browser"><h2>자료 찾기</h2>{form}{nav}{items}'
        + (nav if rows and len(rows) > 12 else "")
        + f'<p><a href="{show(base)}">검사로 돌아가기</a></p></section>'
    )
