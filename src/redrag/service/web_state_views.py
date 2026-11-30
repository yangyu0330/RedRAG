"""Owner-visible state journal; no credentials or target document bodies."""

import json

from redrag.service.web_runs import show, table


PHASES = {
    "preparing":"기준 상태 확인 대기", "prepared":"변경 전 저장 완료", "sent":"전송됨 · 적용 확인 필요",
    "applied_confirmed":"적용 확인", "state_unknown":"상태 불명 · 공간 잠금 유지",
    "restore_pending":"복구 대기 · 공간 잠금 유지", "restored":"fencing과 기준 상태로 복구 확인",
    "restored_check_pending":"복구 확인 · 정상 대조와 최종 readback 대기 · 공간 잠금 유지",
}


def operations_view(project, rows):
    root = f"/projects/{show(project)}"
    items = [(f'<a href="{root}/state-operations/{show(r["operation_id"])}">{show(r["operation_id"])}</a>',
              show(r["target_id"]),show(r["space_id"]),show(PHASES[r["phase"]]),show(r["created_at"])) for r in rows]
    return f'<p><a href="{root}">프로젝트</a></p>' + table(("작업 ID","대상","격리 공간","현재 단계","생성"),items)


def operation_view(project, row, *, recovery_available):
    root = f'/projects/{show(project)}/state-operations'
    locked = row["phase"] != "restored"
    message = ("복구 확인 전 같은 공간의 다음 상태 변경은 차단됩니다. 원래 작업을 새 ID로 반복하지 마세요. "
               "대상의 원장·기준 snapshot·fencing 지원을 확인하고 복구를 요청하세요.") if locked else "기준 상태와 원래 요청보다 새로운 fence를 확인했습니다. 정책 검사 결과는 별도로 확인하세요."
    exhausted = row["recovery_used"] >= 16
    form = (f'<form method="post" action="{root}/{show(row["operation_id"])}/recover"><button>중단하고 상태 확인·복구</button></form>'
            if locked and recovery_available and not exhausted else "")
    unavailable = '<p>복구 연결 준비 미완료: 승인된 상태 제어 endpoint와 비밀 참조를 운영 설정에서 확인하세요.</p>' if locked and not recovery_available else ""
    if locked and exhausted:
        unavailable += '<p role="alert">복구 호출 예산이 끝났습니다. 대상 관리자가 같은 operation/restore ID의 원장과 fencing을 확인해야 합니다. 새 ID로 변경하거나 잠금을 강제로 해제하지 마세요.</p>'
    history = [(show(c["sequence"]),show(c["action"]),show(c["outcome"]),show(json.dumps(c["readback"],ensure_ascii=False)),show(c["created_at"])) for c in row["calls"]]
    return (f'<p><a href="{root}">상태 작업 목록</a></p><p role="status">{show(PHASES[row["phase"]])}</p><p>{message}</p>'
            f'<p>대상 {show(row["target_id"])} · 공간 {show(row["space_id"])} · operation ID {show(row["operation_id"])}</p>'
            f'<p>요청 지문 {show(row["request_fingerprint"])} · 변경 generation {show(row["generation"])}</p>'
            f'<p>일반 호출 {show(row["work_used"])}/{show(row["work_limit"])} · 별도 복구 호출 {show(row["recovery_used"])}/16 · 중단 요청 {show(row["cancelled"])}</p>'
            f'<p>사유 {show(row["reason"])}</p>{form}{unavailable}'
            + table(("호출","동작","확인 상태","서명 readback","시각"),history))
