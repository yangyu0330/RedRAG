"""Owner-facing application and account enrollment pages."""

import json

from redrag.service.web_runs import show, table


_STATUS = {
    None: "미확인",
    "verified": "등록 신분과 일치",
    "identity_mismatch": "등록 신분과 불일치",
    "authentication_failed": "앱 인증 실패",
    "authentication_unverified": "앱의 인증 요구 확인 불가",
    "identity_unavailable": "신분 응답 확인 불가",
    "control_unverified": "앱 제어 확인 실패",
    "connection_profile_changed": "승인된 앱 설정이 변경됨",
    "credential_unavailable": "자격증명 읽기 실패",
}
_DEFAULT_MAPPING = '{"question":["question"],"answer":["answer"],"subject":["subject_id"],"tenant":["tenant_id"]}'


def identity_targets(project_id: str, endpoint: str, targets: list[dict]) -> str:
    root = f"/projects/{show(project_id)}"
    base = f"{root}/connections"
    targets_list = "".join(
        f'<li><a class="record-link" href="{base}/{show(entry["target_id"])}">{show(entry["target_id"])}</a></li>'
        for entry in targets
    )
    records = (
        f'<ul class="record-list">{targets_list}</ul>' if targets else
        '<div class="empty-state"><p>등록한 앱이 없습니다.</p><p>검사할 앱의 질문 URL을 등록하세요.</p></div>'
    )
    return f"""
      <div class="split-layout">
        <section class="panel" aria-labelledby="registered-apps">
          <div class="section-heading"><h2 id="registered-apps">등록한 앱</h2><span class="record-count">{len(targets)}개</span></div>
          {records}
        </section>
        <section class="panel" aria-labelledby="register-app">
          <h2 id="register-app">새 앱 등록</h2>
          <p>검사 중 RedRAG가 앱의 API를 호출하고 답변을 일시 수신합니다.</p>
          <form method="post" action="{base}">
            <label>대상 ID<input name="target_id" required maxlength="128"></label>
            <label>질문 URL<input name="query_url" type="url" required></label>
            <label>승인된 신분 확인 URL<input name="identity_url" value="{show(endpoint)}" readonly></label>
            <label>JSON 필드 매핑<textarea name="mapping" rows="5" required>{show(_DEFAULT_MAPPING)}</textarea></label>
            <button class="button-primary" type="submit">앱 등록</button>
          </form>
        </section>
      </div>"""


def identity_target(project_id: str, target_id: str, target: dict) -> str:
    root = f"/projects/{show(project_id)}"
    base = f"{root}/connections/{show(target_id)}"
    settings = target["settings"]
    mapping = settings["mapping"]
    normal_url = settings.get("normal_observation_url")
    normal = f'<div><dt>등록한 정상 관측 URL</dt><dd><code>{show(normal_url)}</code></dd></div>' if normal_url else ""
    session = "요청·응답 매핑 등록" if mapping["session_request"] is not None else "독립 요청"
    rows = [
        (
            show(account["identity_id"]), show(account["policy_id"]), show(account["policy_revision"]),
            show(_STATUS[account["check_status"]]), show(account["checked_at"]),
            f'<form method="post" action="{base}/accounts/{show(account["account_id"])}/check"><button>신분 확인</button></form>',
        )
        for account in target["accounts"]
    ]
    account_list = (
        table(("계정 ID", "정책 ID", "개정", "최근 신분 확인", "확인 시각", "동작"), rows) if rows else
        '<div class="empty-state"><p>등록한 테스트 계정이 없습니다.</p></div>'
    )
    return f"""
      <p class="muted">대상 ID <code>{show(target_id)}</code></p>
      <div class="stack">
        <div class="split-layout">
          <section class="panel" aria-labelledby="connection-info">
            <h2 id="connection-info">연결 정보</h2>
            <dl class="facts">
              <div><dt>질문 URL</dt><dd><code>{show(settings['query_url'])}</code></dd></div>
              <div><dt>신분 확인 URL</dt><dd><code>{show(settings['identity_url'])}</code></dd></div>
              {normal}
              <div><dt>대화 세션 설정</dt><dd>{session}</dd></div>
            </dl>
            <details><summary>필드 매핑</summary><pre>{show(json.dumps(mapping, ensure_ascii=False, indent=2))}</pre></details>
          </section>
          <section class="panel" aria-labelledby="app-checks">
            <h2 id="app-checks">관측과 검사</h2>
            <ul class="route-list check-routes">
              <li><a class="route-link" href="{base}/observations" aria-label="출처 관측 설정"><span>출처 관측 설정<small>계정의 문서 접근과 모델 입력 확인</small></span></a></li>
              <li><a class="route-link" href="{base}/publication" aria-label="원문·인용 검토"><span>원문·인용 검토<small>원문 조회와 출처 인용 권한 확인</small></span></a></li>
              <li><a class="route-link" href="{base}/state-sequences" aria-label="캐시·문서 권한 검사"><span>캐시·문서 권한 검사<small>계정 전환과 문서 권한 변경 결과 확인</small></span></a></li>
              <li><a class="route-link" href="{base}/injections" aria-label="문서 인젝션 검사"><span>문서 인젝션 검사<small>문서 내용이 정책 집행에 미치는 영향 확인</small></span></a></li>
            </ul>
          </section>
        </div>
        <section class="panel" aria-labelledby="test-accounts">
          <h2 id="test-accounts">테스트 계정</h2>
          {account_list}
          <h3>새 테스트 계정</h3>
          <p>계정의 기대 권한을 <a href="{root}/review-policies">정책 등록 화면</a>에서 먼저 저장하세요.</p>
          <form method="post" action="{base}/accounts" autocomplete="off">
            <label>정책 ID<input name="policy_id" required maxlength="128"></label>
            <label>정책 개정<input name="policy_revision" required maxlength="128"></label>
            <label>계정 ID<input name="identity_id" required maxlength="128"></label>
            <label>Bearer 토큰<input name="credential" type="password" required maxlength="4096" autocomplete="off"></label>
            <label>기존 토큰 파일 (선택)<input type="file" accept=".txt,text/plain" data-credential-file></label>
            <p class="muted">토큰을 직접 입력하거나 텍스트 파일에서 불러오세요. 파일은 브라우저에서만 읽고, 계정 등록을 누르면 토큰이 서버로 전송됩니다.</p>
            <p role="status" aria-live="polite" data-credential-file-status></p>
            <button class="button-primary" type="submit">계정 등록</button>
          </form>
        </section>
      </div><script src="/credential-file.js" defer></script>"""


CREDENTIAL_FILE_JS = r'''
"use strict";
document.querySelectorAll("[data-credential-file]").forEach((picker) => {
  const form = picker.closest("form");
  const credential = form.elements.namedItem("credential");
  const submit = form.querySelector('button[type="submit"]');
  const status = form.querySelector("[data-credential-file-status]");
  let generation = 0;
  let pending = false;
  const cancel = () => {
    generation += 1;
    pending = false;
    picker.value = "";
    submit.disabled = false;
    credential.setCustomValidity("");
    status.textContent = "";
  };
  credential.addEventListener("input", cancel);
  form.addEventListener("reset", cancel);
  form.addEventListener("submit", (event) => {
    if (pending) event.preventDefault();
  });
  picker.addEventListener("change", async () => {
    const file = picker.files[0];
    if (!file) return;
    const attempt = ++generation;
    pending = true;
    submit.disabled = true;
    credential.value = "";
    credential.setCustomValidity("토큰 파일을 읽고 있습니다.");
    status.textContent = "파일을 읽고 있습니다.";
    try {
      if (file.size < 1 || file.size > 8192) throw new Error("invalid credential file");
      const raw = await file.text();
      if (attempt !== generation) return;
      if (!/^[\x00-\x7f]*$/.test(raw)) throw new Error("invalid credential file");
      const value = raw.replace(/^[ \t\r\n]+|[ \t\r\n]+$/g, "");
      if (!/^[!-~]{1,4096}$/.test(value)) throw new Error("invalid credential file");
      credential.value = value;
      credential.setCustomValidity("");
      status.textContent = "토큰을 불러왔습니다. 계정 등록을 눌러 저장하세요.";
    } catch (_) {
      if (attempt !== generation) return;
      credential.value = "";
      credential.setCustomValidity("유효한 ASCII 토큰 텍스트 파일을 선택하거나 직접 입력하세요.");
      status.textContent = "파일을 읽지 못했습니다. 8KiB 이하의 ASCII 텍스트와 공백 없는 1~4096자 토큰을 사용하세요.";
    } finally {
      if (attempt === generation) {
        pending = false;
        submit.disabled = false;
        picker.value = "";
      }
    }
  });
});
'''
