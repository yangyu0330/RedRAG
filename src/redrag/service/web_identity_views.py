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
        f'<li><a href="{base}/{show(entry["target_id"])}">{show(entry["target_id"])}</a></li>' for entry in targets
    )
    return f"""
      <p><a href="{root}">프로젝트</a></p>
      <ul>{targets_list}</ul>
      <h2>새 앱 등록</h2>
      <form method="post" action="{base}">
        <label>대상 ID<input name="target_id" required maxlength="128"></label>
        <label>질문 URL<input name="query_url" type="url" required></label>
        <label>승인된 신분 확인 URL<input name="identity_url" value="{show(endpoint)}" readonly></label>
        <label>JSON 필드 매핑<textarea name="mapping" rows="5" required>{show(_DEFAULT_MAPPING)}</textarea></label>
        <button>앱 등록</button>
      </form>"""


def identity_target(project_id: str, target_id: str, target: dict) -> str:
    root = f"/projects/{show(project_id)}"
    base = f"{root}/connections/{show(target_id)}"
    settings = target["settings"]
    mapping = settings["mapping"]
    normal_url = settings.get("normal_observation_url")
    normal = f'<p>등록한 정상 관측 URL <code>{show(normal_url)}</code></p>' if normal_url else ""
    session = "요청·응답 매핑 등록" if mapping["session_request"] is not None else "독립 요청"
    rows = [
        (
            show(account["identity_id"]), show(account["policy_id"]), show(account["policy_revision"]),
            show(_STATUS[account["check_status"]]), show(account["checked_at"]),
            f'<form method="post" action="{base}/accounts/{show(account["account_id"])}/check"><button>신분 확인</button></form>',
        )
        for account in target["accounts"]
    ]
    return f"""
      <p><a href="{root}/connections">앱 연결 목록</a></p>
      <p>질문 URL <code>{show(settings['query_url'])}</code></p>
      <p>신분 확인 URL <code>{show(settings['identity_url'])}</code></p>
      {normal}
      <p>대화 세션 설정 {session}</p>
      <p><a href="{base}/observations">출처 관측 설정</a> · <a href="{base}/publication">원문·인용 검토</a> · <a href="{base}/state-sequences">캐시·문서 권한 검사</a> · <a href="{base}/injections">문서 인젝션 검사</a></p>
      <details><summary>필드 매핑</summary><pre>{show(json.dumps(mapping, ensure_ascii=False, indent=2))}</pre></details>
      <h2>테스트 계정</h2>
      {table(("계정 ID", "정책 ID", "개정", "최근 신분 확인", "확인 시각", "동작"), rows)}
      <p>계정 등록에 사용할 <a href="{root}/review-policies">독립 정책</a>을 먼저 저장합니다.</p>
      <form method="post" action="{base}/accounts" autocomplete="off">
        <label>정책 ID<input name="policy_id" required maxlength="128"></label>
        <label>정책 개정<input name="policy_revision" required maxlength="128"></label>
        <label>계정 ID<input name="identity_id" required maxlength="128"></label>
        <label>Bearer 토큰<input name="credential" type="password" required maxlength="4096" autocomplete="off"></label>
        <button>계정 등록</button>
      </form>"""
