"""Render the registered v3 metadata in the local web workspace."""

from redrag.service.web_observations import PAGE_SIZE, PROFILE_LIMIT
from redrag.service.web_runs import show, table


def profiles_view(project_id, target_id, page, policies, profiles):
    project = f"/projects/{show(project_id)}"
    target = f"{project}/connections/{show(target_id)}"
    base = f"{target}/observations"
    rows = [
        (f'<a href="{base}/{show(row["fingerprint"])}">{show(row["profile_id"])}</a>',
         show(row["epoch"]), show(row["sources"]))
        for row in profiles[:PAGE_SIZE]
    ]
    navigation = []
    if page > 0:
        navigation.append(f'<a href="{base}?page={page - 1}">이전</a>')
    if len(profiles) > PAGE_SIZE:
        navigation.append(f'<a href="{base}?page={page + 1}">다음</a>')
    body = (
        f'<p><a href="{target}">앱과 테스트 계정</a></p>'
        + (table(("프로필", "Epoch", "원천 행 수"), rows) if rows else "<p>등록된 출처 설정이 없습니다.</p>")
        + " · ".join(navigation)
    )
    if not policies:
        return body + f'<p>이 앱을 대상으로 하는 <a href="{project}/review-policies">독립 정책</a>을 먼저 등록합니다.</p>'
    choices = "".join(
        f'<option value="{show(policy["policy_id"])}/{show(policy["revision"])}">'
        f'{show(policy["policy_id"])} · {show(policy["revision"])}</option>'
        for policy in policies
    )
    return body + f"""
      <h2>출처 프로필 등록</h2>
      <p>스냅샷과 전송 지문, 원천 행의 문서 ID·버전·청크를 포함한 v3 프로필 JSON을 사용합니다.</p>
      <form method="post" action="{base}">
        <label>독립 정책 개정<select name="policy" required>{choices}</select></label>
        <label>출처 프로필 JSON<textarea name="profile" maxlength="{PROFILE_LIMIT}" rows="10" required></textarea></label>
        <button>출처 프로필 저장</button>
      </form>"""


def profile_detail(project_id, target_id, saved):
    base = f"/projects/{show(project_id)}/connections/{show(target_id)}/observations"
    profile = saved["profile"]
    metadata = (
        ("Epoch", profile["epoch"]), ("네임스페이스", profile["namespace"]),
        ("관측 키 ID", profile["key_id"]), ("스냅샷 지문", profile["snapshot_digest"]),
        ("전송 설정 지문", profile["transport_digest"]), ("프로필 지문", saved["fingerprint"]),
    )
    header = "".join(f"<dt>{label}</dt><dd><code>{show(value)}</code></dd>" for label, value in metadata)
    policy_rows = (
        (show(policy["policy_id"]), show(policy["revision"]), f'<code>{show(policy["fingerprint"])}</code>')
        for policy in saved["policies"]
    )
    return (
        f'<p><a href="{base}">출처 관측 설정</a></p>'
        f'<p><a href="{base}/{show(saved["fingerprint"])}/reviews">정상 요청 출처 검증</a></p>'
        f'<h2>{show(profile["profile_id"])}</h2>'
        f'<p>출처 설정 등록됨 · 실행 증거 미확인</p><dl>{header}</dl>'
        + table(("독립 정책 ID", "개정", "정책 지문"), policy_rows)
        + table(("원천 행", "문서 ID", "버전", "청크"), (tuple(show(value) for value in row) for row in profile["sources"]))
    )
