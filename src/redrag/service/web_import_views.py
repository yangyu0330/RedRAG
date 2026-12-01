"""HTML for metadata-only archive and policy imports."""

from redrag.service.web_runs import evidence_detail, show, table


UPLOAD_JS = """
const file = document.querySelector('#json-file');
const input = document.querySelector('#json-text');
const error = document.querySelector('#file-error');
let selection = 0;
file.addEventListener('change', async () => {
    const current = ++selection;
    const selected = file.files[0];
    input.value = '';
    error.textContent = '';
    if (!selected) return;
    if (selected.size > 65536) {
        error.textContent = '64 KiB 이하의 JSON 파일을 선택하세요.';
        return;
    }
    try {
        const text = await selected.text();
        if (current === selection) input.value = text;
    } catch {
        if (current === selection) error.textContent = '파일을 읽지 못했습니다.';
    }
});
"""


def upload_form(action: str, button: str) -> str:
    return f"""
       <form action="{action}" method="post">
         <label>JSON 파일<input id="json-file" type="file" accept=".json,application/json"></label>
         <p id="file-error" class="error" role="alert" aria-live="polite"></p>
         <label>정규화 JSON<textarea id="json-text" name="record" rows="8" required></textarea></label>
         <button class="button-primary" type="submit">{show(button)}</button>
       </form>
       <script src="/archive-upload.js" defer></script>
    """


def history_page(project_id: str, records: list[dict], page: int) -> str:
    root = f"/projects/{show(project_id)}"
    history = f"{root}/history"
    rows = []
    for record in records[:25]:
        record_id = show(record["archive_id"])
        rows.append((f'<a href="{history}/{record_id}">{record_id}</a>', show(record["target_id"]), show(record["source_run_id"]), show(record["schema_version"]), show(record["created_at"])))
    nav = []
    if page:
        nav.append(f'<a href="{history}?page={page - 1}">이전 기록</a>')
    if len(records) == 26:
        nav.append(f'<a href="{history}?page={page + 1}">다음 기록</a>')
    records = (
        table(("기록 ID", "대상", "원래 실행", "증거 계약", "등록 시각"), rows) if rows else
        '<div class="empty-state"><p>가져온 기록이 없습니다.</p></div>'
    )
    return f"""
      <div class="stack">
        <section class="panel" aria-labelledby="stored-archive-title">
          <h2 id="stored-archive-title">가져온 기록</h2>
          {records}{' · '.join(nav)}
        </section>
        <section class="panel" aria-labelledby="import-archive-title">
          <h2 id="import-archive-title">과거 기록 가져오기</h2>
          <p>프로젝트에 속하고 원문·자격증명을 제거한 v2 또는 v3 JSON을 선택하세요. 최대 64 KiB입니다.</p>
          {upload_form(history, "기록 가져오기")}
        </section>
      </div>"""


def archive_detail(project_id: str, record: dict) -> str:
    root = f"/projects/{show(project_id)}/history"
    expired = record["payload"] is None
    return (
        f'<p><a href="{root}">가져온 기록 목록</a></p>'
        f'<p>가져온 기록 · 원래 실행 <code>{show(record["source_run_id"])}</code> · 시도 <code>{show(record["source_attempt_id"])}</code></p>'
        f'<p>대상 {show(record["target_id"])} · 증거 계약 {show(record["schema_version"])} · 등록 {show(record["created_at"])}</p>'
        "<p>정책 판정 불가 · 파일만으로 실제 신분과 원천 출처를 검증할 수 없습니다.</p>"
        + evidence_detail(dict(status="deleted" if expired else "available", evidence=record["payload"]))
    )


def policy_page(project_id: str, policies: list[dict]) -> str:
    root = f"/projects/{show(project_id)}"
    records = (
        table(("대상", "정책 ID", "개정", "계정", "문서 버전"), (
            tuple(show(row[key]) for key in ("target_id", "policy_id", "revision", "identities", "documents"))
            for row in policies
        )) if policies else
        '<div class="empty-state"><p>아직 등록한 정책이 없습니다.</p></div>'
    )
    return f"""
      <div class="stack">
        <section class="panel" aria-labelledby="registered-policies-title">
          <h2 id="registered-policies-title">등록한 정책</h2>
          {records}
        </section>
        <section class="panel" aria-labelledby="register-policy-title">
          <h2 id="register-policy-title">독립 정책 등록</h2>
          <p>프로젝트 ID와 대상 레이블을 포함한 v2 정책 JSON을 등록하세요.</p>
          {upload_form(f"{root}/review-policies", "정책 등록")}
        </section>
      </div>"""
