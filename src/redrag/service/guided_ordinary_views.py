"""Web controls are one-shot selections of local normal tests."""

from redrag.service.guided_ordinary import BUSY, PENDING
from redrag.service.web_runs import show


_STATE = {
    "idle": "개발 환경에서 승인한 테스트만 실행할 수 있습니다.",
    "queued": "앱이 실행 요청을 가져가기를 기다립니다.",
    "offered": "앱에서 실행 직전 조건을 확인하고 있습니다.",
    "started": "앱에서 실행 중입니다. 이미 시작한 호출과 과금은 웹에서 중단할 수 없습니다.",
    "finished": "앱에서 기록을 받았습니다. 준비 상태 또는 검사 결과를 확인하세요.",
    "cancelled": "실행 전에 요청을 취소했습니다.",
    "interrupted": "호출이나 기록이 중단됐습니다. 자동으로 다시 실행하지 않습니다. 앱의 실행 상태를 확인하세요.",
    "expired": "연결 대기 시간이 끝났습니다. 이미 시작한 호출이 있는지 앱에서 먼저 확인하세요.",
}


def can_queue(data, run_id=None):
    return bool(data and any(a["run"] == run_id and a["key"] for a in data["actions"]))


def runner_panel(base, data, run_id=None):
    if not data:
        return """<details class="panel"><summary>웹에서 정상 질문 실행하기 · 실행기 연결 전</summary>
            <p>앱에서 watch를 실행하고 선택한 질문과 정상 답변을 확인하세요. 직접 연동할 때는 OrdinaryRunner를 사용하세요.
            실행기가 대기 중일 때 이곳에 실행 버튼이 나타납니다. 앱에서 직접 실행해도 됩니다.</p></details>"""
    actions = ""
    busy = data["phase"] in BUSY
    state = _STATE[data["phase"]]
    ready = can_queue(data, run_id)
    if ready and (data["phase"] == "idle" or data["phase"] == "finished" and data["run"] != run_id):
        state = ""
    if data["phase"] in PENDING and data["run"] == run_id:
        actions = f"""<form method="post" action="{base}/ordinary/cancel">
            <input type="hidden" name="revision" value="{data["revision"]}">
            <button>실행 요청만 취소</button></form>"""
    if not busy and data["online"]:
        for action in data["actions"]:
            item = action["item"]
            if run_id and action["run"] != run_id:
                continue
            name = show(item["case"])
            if action["run"] and not run_id:
                actions += f'<a href="{base}/runs/{action["run"]}">{name} · 진행 중인 검사 열기</a>'
            elif action["key"]:
                button = "정상 질문 1건 실행" if run_id else "준비 질문 1건 실행"
                actions += f"""<form method="post" action="{base}/ordinary/queue" class="linked-choice">
                    <input type="hidden" name="key" value="{action["key"]}">
                    <div><strong>{name}</strong> · {show(item["account"])} · 앱 {show(item["app"])}
                    <p>정상 답변 문서 · {" ".join(map(show, item["resource"]))}</p></div>
                    <button class="button-primary">{button}</button></form>"""
            else:
                actions += f'<p>{name} · 이미 시작했거나 현재 대기 조건과 달라 실행할 수 없습니다.</p>'
        if run_id and not actions:
            actions = "<p>이 검사와 일치하는 정상 테스트를 앱에 등록하세요.</p>"
    if busy:
        chosen = next((a["item"] for a in data["actions"] if a["item"]["ref"] == data["chosen"]), None)
        if chosen:
            state = f'{show(chosen["case"])} · {state}'
        if data["run"] and not run_id:
            actions += f'<a href="{base}/runs/{data["run"]}">진행 중인 검사 열기</a>'
    if not busy and not data["online"]:
        state += " 다시 실행하려면 앱에서 실행기를 시작하세요."
    label = "처리 중" if busy else "연결됨" if data["online"] else "연결 안 됨"
    remaining = f' · 남은 요청 {data["remaining"]}건' if data["online"] else ""
    heading = "앱에서 승인한 정상 질문" if run_id else "앱에서 승인한 준비 질문"
    status = f'<p role="status">{state}</p>' if state else ""
    cost = '<p>한 번에 한 건을 실행하며 모델 비용이 발생할 수 있습니다.</p>' if ready else ""
    return f"""<section class="panel stack sdk-runner">
        <div><p class="sdk-overline">앱 실행기 · {label}{remaining}</p><h2>{heading}</h2>
        {status}{cost}</div>{actions}
        <p class="muted">질문과 로그인 신분은 앱에서 확인하세요. 비교 계정의 요청은 앱에서 직접 실행합니다.</p></section>"""
