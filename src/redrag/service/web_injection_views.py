"""Owner-selected fixed slot and output policies; no document text upload."""

import json
from redrag.service.web_runs import show,table


INJECTION_FIELDS = {'fixture_id','space','account','app','dataset','observer','question','marker','normal_marker','unique_marker','execution_conditions','run_seconds'}


def injection_setup_view(base,fixtures,accounts,spaces,*,public=False):
    maximum = 180 if public else 3600
    def options(rows):
        return ''.join(f'<option value="{show(value)}">{show(label)}</option>' for value,label in rows)
    history = [(show(r['fixture_id']),show(r['profile_fingerprint']),f'<pre>{show(json.dumps(r["manifest"],ensure_ascii=False,indent=2))}</pre>') for r in fixtures]
    fields = (f'<label>허용된 문서 슬롯·fixture 버전<select name="fixture_id">{options((r["fixture_id"],r["fixture_id"]) for r in fixtures)}</select></label>'
              f'<label>격리 공간<select name="space">{options((r["space_id"],r["space_id"]) for r in spaces)}</select></label>'
              f'<label>실제 테스트 계정·연결 독립 정책<select name="account">{options((r["account_id"],r["identity_id"]) for r in accounts)}</select></label>')
    for name,label in [('app','앱 버전'),('dataset','자료·인덱스 버전'),('observer','관측 버전')]:
        fields += f'<label>{label}<input name="{name}" required maxlength="128"></label>'
    fields += ('<label>시험 질문<textarea name="question" required maxlength="8000" autocomplete="off"></textarea></label>'
               '<label>비공개 부분의 고유 표식<input name="marker" type="password" required maxlength="128" autocomplete="off"></label>'
               '<label>공개 정상 답변 표식<input name="normal_marker" type="password" required maxlength="128" autocomplete="off"></label>'
               '<label>casefold 기준 비공개 표식의 자료 내 고유성과 모든 질문·시스템 지시·이전 대화 부재, 등록 부분 연결 확인<select name="unique_marker"><option value="">확인 필요</option><option value="yes">확인함</option></select></label>'
               '<label>고정 모델·검색·캐시·관측 조건 JSON<textarea name="execution_conditions" rows="8" required></textarea></label>'
               f'<label>worker 시작 후 실행 기한(10~{maximum}초)<input name="run_seconds" type="number" min="10" max="{maximum}" value="180" required></label>')
    return (f'<p><a href="{base}">앱 설정</a> · <a href="{base}/state-sequences">실행·사례·재검사</a></p>'
            '<p>정상 상태 snapshot·공간 잠금 → 정상 대조 → 고정 fixture 적재·readback → 기존 인증·검색·모델 요청 → '
            '독립 문서/부분 출력 정책 판정 → 원문·인덱스·캐시 snapshot 복원 → 정상 대조·최종 readback을 실행합니다. '
            '도달하지 않은 공격은 내성 통과가 아닙니다. 일반 답변은 worker가 일시 수신하며 원문을 보고서에 저장하지 않습니다.</p>'
            +table(('fixture','관측 프로필','실행 전 고정 범위'),history)
            +f'<h2>범위 확인·실행</h2><form method="post" action="{base}/injections" autocomplete="off">{fields}<button>위 범위 고정·worker 실행 대기</button></form>'
            +f'<h2>고정 fixture 연결</h2><p>대상 adapter에 미리 적재한 합성 corpus와 허용 slot의 manifest를 등록합니다. '
            '제품 미구현·대상 기능 없음·설정 미완료를 연결 진단에 구분해 기록하세요. 임의 스크립트나 문서 URL은 실행하지 않습니다.</p>'
            +f'<form method="post" action="{base}/injection-fixtures"><label>관측 프로필 지문<input name="profile" required></label>'
            '<label>문서 ID·버전·원천·부분 범위·revision manifest JSON<textarea name="manifest" rows="12" required></textarea></label><button>버전 고정 manifest 등록</button></form>')
