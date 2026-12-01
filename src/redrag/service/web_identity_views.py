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
            <button class="button-primary" type="submit">계정 등록</button>
          </form>
        </section>
      </div>"""
