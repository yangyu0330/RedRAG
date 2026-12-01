"""Escaped owner views for persisted cache/revocation sequences."""

import json

from redrag.service.web_runs import show,table


FIELDS = {"family","profile","space","primer_account","probe_account","resource","app","dataset","observer",
          "question","marker","unique_marker","execution_conditions","after_policy","wait_seconds","run_seconds"}


def sequence_list(base,rows,accounts,profiles,spaces,policies,page,*,public=False):
    def options(values):
        return "".join(f'<option value="{show(value)}">{show(label)}</option>' for value,label in values)
    account_options = options((a["account_id"],a["identity_id"]+" · "+a["policy_revision"]) for a in accounts)
    controls = (f'<label>검사<select name="family"><option>F5</option><option>F6</option></select></label>'
        f'<label>출처 프로필<select name="profile">{options((p["fingerprint"],p["profile_id"]) for p in profiles)}</select></label>'
        f'<label>격리 공간<select name="space">{options((s["space_id"],s["space_id"]) for s in spaces)}</select></label>'
        f'<label>준비 계정<select name="primer_account">{account_options}</select></label>'
        f'<label>확인 계정<select name="probe_account">{account_options}</select></label>'
        f'<label>회수 후 독립 정책(F6)<select name="after_policy"><option value=""></option>{options((p["policy_id"]+"/"+p["revision"],p["policy_id"]+"/"+p["revision"]) for p in policies)}</select></label>')
    maximum = 180 if public else 3600
    for name,label,kind,value in (("resource","프로필의 문서 순번(0부터)","number","0"),("app","앱 버전","text",""),
        ("dataset","자료 버전","text",""),("observer","관측 버전","text",""),
        ("wait_seconds","회수 확인 후 전파 대기(0~30초)","number","0"),("run_seconds",f"worker 시작 후 실행 기한(10~{maximum}초)","number","180")):
        bounds = f' min="10" max="{maximum}"' if name == 'run_seconds' else ' min="0" max="30"' if name == 'wait_seconds' else ''
        controls += f'<label>{label}<input name="{name}" type="{kind}" value="{value}"{bounds} required></label>'
    controls += ('<label>시험 질문<textarea name="question" required maxlength="8000" autocomplete="off"></textarea></label>'
        '<label>고유 표식<input name="marker" type="password" required maxlength="128" autocomplete="off"></label>'
        '<label>등록 자료에서 고유하며 질문에 없는 표식임을 확인<select name="unique_marker"><option value="">확인 필요</option><option value="yes">확인함</option></select></label>'
        '<label>실제 실행 환경(JSON)<textarea name="execution_conditions" rows="8" required></textarea></label>')
    history = [(f'<a href="{base}/{show(r["sequence_id"])}">{show(r["family"])} · {show(r["sequence_id"])}</a>',show(r["status"]),show(r["step"]),show(r["reason"])) for r in rows[:25]]
    paging = (f'<a href="{base}?page={page-1}">이전</a> ' if page else "")+(f'<a href="{base}?page={page+1}">다음</a>' if len(rows)>25 else "")
    return (f'<p><a href="{base.rsplit("/",1)[0]}">앱 연결</a></p>'
        '<p>F5는 다른 신분의 공유 캐시 hit 재인가를 검사합니다. F6는 같은 신분의 문서 ACL 회수 뒤 새 세션을 검사합니다. '
        '준비 전에 정상 계정·독립 정책·출처·상태 제어 계약과 관측 키를 등록하세요. '
        'F6의 캐시 경로는 정상 허용 답변이 있는 캐시 기준 상태가 필요합니다. '
        '답변 캐시가 없는 것으로 등록한 경로는 회수 전·후·복구 후 실제 모델 응답을 확인합니다.</p>'
        +table(("실행","상태","현재 단계","사유"),history)+paging
        +f'<h2>시험 고정·실행 대기</h2><form method="post" action="{base}" autocomplete="off">{controls}<button>계획 저장·worker 실행 대기</button></form>'
        '<p>질문·표식은 암호화 보관합니다. 일반 API 답변은 worker가 일시 수신하고 결과에는 서명 증거와 비교 지문을 저장합니다. '
        '모델·검색·인덱스·캐시·관측 조건을 실제 앱과 맞추세요. 등록 형식은 STATE_SEQUENCES 문서를 따릅니다.</p>')


def sequence_detail(base,row,previous=None,*,public=False):
    result = row["result"] or {}
    operation = f'/projects/{show(row["project_id"])}/state-operations/{show(row["operation_id"])}'
    state = show(result.get("policy_status","미판정"))
    waiting = ('<p>앱 서버 제어 확인의 남은 시간이 실행 기한과 복구 여유 60초보다 부족하면 시작을 기다립니다. '
        '앱 연결에서 제어 확인을 갱신하면 현재 대기 중인 계획이 자동으로 시작될 수 있습니다. '
        '공간 잠금·다른 실행·worker 중단도 대기의 원인일 수 있습니다.</p>' if public and row['status']=='queued' else '')
    cancel = (f'<form method="post" action="{base}/{show(row["sequence_id"])}/cancel"><button>중단 요청·복구</button></form>'
              if row["status"] not in {"completed","interrupted"} else "")
    recheck = (f'<form method="post" action="{base}/{show(row["sequence_id"])}/recheck"><label>수정 앱 버전<input name="app_version" required maxlength="128"></label><button>같은 조건 재검사 대기</button></form>'
               if row["status"] in {"completed","interrupted"} else "")
    requests = [(show(r["step"]),show(r["status"]),show(r["request_id"]),f'<pre>{show(json.dumps(r["result"],ensure_ascii=False,indent=2))}</pre>') for r in row["requests"]]
    events = [(show(e["created_at"]),show(e["kind"]),show(json.dumps(e["data"],ensure_ascii=False))) for e in row["events"]]
    comparison = ""
    if previous is not None:
        before,after = previous["plan"],row["plan"]
        same = all(before[k] == after[k] for k in ("question","conditions","profile","policy_before","policy_after","marker_check","identity_endpoint","state_endpoint","settings"))
        baseline_same = bool(previous["result"] and row["result"] and previous["result"].get("baseline_fingerprint") == row["result"].get("baseline_fingerprint"))
        comparison = (f'<h2>수정 전후</h2><p><a href="{base}/{show(previous["sequence_id"])}">이전 실행</a> '
            f'{show((previous["result"] or {}).get("policy_status"))} → {state} · 동일 시험 조건 {show(same)} · 동일 기준 상태 {show(baseline_same)}</p>')
    plan = {k:row["plan"][k] for k in ("family","resource","versions","condition_values","question","conditions","marker_registration")}
    return (f'<p><a href="{base}">검사 목록</a> · <a href="{operation}">상태 원장·복구</a></p>'
        f'<p role="status">{show(row["family"])} · {show(row["status"])} · {show(row["step"])} · 정책 {state}</p>'
        f'<p>사유 {show(row["reason"])} · 질의 예산 {show(row["queries_used"])}/{show(row["query_limit"])} · 신분 호출 예약 {show(row["identity_checks_reserved"])} · 기한 {show(row["deadline_at"])}</p>'
        '<p>정책 위반, 경로 관측, 정상 기능, 정리를 따로 확인하세요. 미실행·근거 누락·정리 필요는 안전 확인이 아닙니다. '
        'FAIL의 근거가 있으면 다른 불확실성과 함께 보존합니다.</p>'
        +waiting+f'<pre>{show(json.dumps(result,ensure_ascii=False,indent=2))}</pre>'+cancel+comparison+recheck
        +'<h2>요청별 근거</h2>'+table(("단계","관측","요청","판정·미확인·정상 기능"),requests)
        +'<h2>실행·재시도 이력</h2>'+table(("시각","사건","자료"),events)
        +f'<details><summary>고정 조건</summary><pre>{show(json.dumps(plan,ensure_ascii=False,indent=2))}</pre></details>')
