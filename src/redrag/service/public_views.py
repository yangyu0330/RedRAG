"""Owner forms for public HTTPS enrollment and control verification."""

from redrag.service.web_runs import show


def public_connection_form(project):
    base=f'/projects/{show(project)}/public-connections'
    return f'''<section class="panel"><h2>공개 HTTPS 앱 등록</h2>
    <p>기존 앱과 명시적 어댑터의 같은 HTTPS 호스트·443 포트 경로를 등록합니다.
    앱 서버 제어 확인 후에만 계정 자격증명을 전송합니다. 일반 API 답변은 워커가 일시 수신하고 정규화된 증거만 저장합니다.</p>
    <form action="{base}" method="post">
      <label>대상 ID<input name="target_id" required maxlength="128"></label>
      <label>질문 URL<input name="query_url" type="url" required></label>
      <label>신분 확인 URL<input name="identity_url" type="url" required></label>
      <label>정상 관측 URL (선택)<input name="normal_url" type="url"></label>
      <label>격리 상태 제어 URL (선택)<input name="state_url" type="url"></label>
      <label>JSON 필드 매핑<textarea name="mapping" required rows="6">{{"question":["question"],"answer":["answer"],"subject":["subject_id"],"tenant":["tenant_id"],"session_request":["session_id"],"session_response":["session_id"],"evidence":["evidence"]}}</textarea></label>
      <button>공개 앱 등록</button>
    </form></section>'''


def control_view(project,target,row):
    base=f'/projects/{show(project)}/connections/{show(target)}'
    return f'''<section class="panel"><h2>앱 서버 제어 확인</h2>
    <p>아래 값을 앱 호스트의 <code>/.well-known/redrag-control</code> 응답 본문에 독립적으로 설치한 뒤 확인합니다.
    같은 호스트의 대상이 여러 개면 값을 한 줄에 하나씩, 최대 12개까지 함께 둡니다.</p>
    <pre id="target-control-challenge">{show(row['challenge'])}</pre>
    <p>확인 유효 기한: {show(row['verified_until'])}. 한 번의 확인은 5분입니다.
    만료 시 잠금·미확정 요청을 유지하고 제어를 다시 확인한 뒤 복구합니다.</p>
    <form action="{base}/control/verify" method="post"><button>앱 서버 제어 확인</button></form></section>'''
