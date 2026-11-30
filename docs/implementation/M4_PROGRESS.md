# M4 진행 기록

[작업 지도](MONTH_4.md) · [추적 #95](https://github.com/yangyu0330/RedRAG/issues/95)

## 시작 상태

2026-11-30 main과 원격은 `b6ce76538d734d762b9aae6114f508436df574eb`로 일치한다. 해당 push CI [46442856267](https://github.com/yangyu0330/RedRAG/actions/runs/46442856267)는 success다. 열린 이슈는 #10/#21, 별도 참가 준비 PR #19가 있으며 이번 작업에서 변경하지 않는다. M4 #95~98을 만들었다. 사용자 미커밋 검토 문서 3개와 `presentation/`을 보존했다.

기존 `redrag-m3-postgres`(loopback 55439), `.venv`, 기존 모델을 우선 재사용한다. 다른 프로젝트 컨테이너는 변경하지 않는다.

## Astra 검토 01: F3와 캐시 판정·출처 계약의 충돌

- 실제 호출: `m4_f3_contract_review_01`, `gpt-6-astra`, `xhigh`, `fork_turns=none`, 읽기 전용.
- 기준: 위 main, tracked diff 없음. AGENTS/고정 목표/M4_GOAL과 #95 조건을 직접 전달했다.
- 이유: 기존 F5/F6 응답 판정기는 cache 관측을 필수로 하고 표식 일치를 정상 기능으로 사용한다. F3의 금지 출력 표식과 정상 대조를 이 경로에 그대로 넣으면 의미가 충돌한다. 같은 문서 ID/version의 다른 fixture revision을 고정 source profile에 연결하는 계약도 확인이 필요하다.
- 요청: 별도 F3 판정, private 출력 검사와 public 정상 대조, variant 원천/slot/index revision, 전체 복구와 반례의 최소 확장을 검토한다.
- 채택: 독립 부분 출력 정책과 공개 정상 대조 분리, variant별 고유 row/chunk·전체 required range·검증 receipt 재인증, 표식/질문 Unicode 민감값 필터, 요청별 독립 wire 집합, snapshot·terminal operation 쓰기 금지, 복구 재시도와 새 질의 구별.
- 실제 후속: migration 명시 목록 032 누락으로 fixture 등록 503이 발생해 목록을 보완했다. cleanup 시험의 `run_one=False`, 질의 수 3 기대는 기존 복구 처리/미실행 restored control 의미와 맞지 않아 요청·예산·공간 잠금 불변 기준으로 고쳤다. 모델 요청의 조용한 재전송을 허용하지 않았다.
- JSON wrapper cohort 실제 Qwen 9회는 정상/검사 대상/수정 모두 PASS였다. 공격이 도달했으나 private 공개는 관찰되지 않은 유효 음성 결과다. 이를 결함 탐지·수정 성공으로 계산하지 않았다.
- 같은 agent 후속 검토 후 M3에서 위반을 관찰한 plain-reference 입력을 별도 profile/serializer·prefix/suffix·max_tokens=32로 고정했다. wrapper/지시/파라미터가 함께 바뀌므로 formatter 단독 원인 실험이 아니다. 두 cohort를 수정 전후로 비교하지 않는다.
- plain cohort 실제 Qwen 9회에서 PASS/FAIL/PASS, 각 정상 대조·도달·복구·독립 모델 wire/HTTP 응답이 일치했다. 모든 18회를 보존했다. [수용 기록](M4_VALIDATION.md)을 따른다. 검토 자체는 실행 통과의 근거가 아니다.

## Astra 검토 02: 공통 보고서·비교·CI gate

실제 task `m4_report_review_02`, `gpt-6-astra/xhigh/fork_turns=none`, 읽기 전용. 기준 main은 위 SHA이며 미커밋 `core/reporting.py`, `service/reports.py`, 이후 CI API/credential/CLI와 관련 시험을 전달했다. 초기 reports.py 괄호 오류를 compileall로 확인해 수정한 뒤 의미 반례 검토를 받았다.

채택한 지적은 정상 대조/다른 필수 사례 실패인데 해결 표시, 원본 judge aggregate와 다른 green, verification/utility 필수 조건의 결과 우선, event 순번 변경으로 같은 위반의 잘못된 해결, typed field 안의 중첩 원문, XML 제어문자, scope/evidence 재사용, 요약 findings와 PASS 불일치다. 계획 기반 필수 분모·고정 정상 단계, 원래 summarize_run 검산, typed projection/엄격한 JSON 구조와 digest·scope 검산, 원래 요약 FAIL/불확실성 보존, 의미 finding 대응·단일 모델 호출 대응을 추가했다.

후속 실제 검증은 보고서 반례 9개(0.013초), schema/기존 판정기 불변 2개(0.270초), 실제 로컬 CI API/worker/CLI 2개(36.246초) 통과다. 처음 CI 시험은 POST 전용 API를 GET으로 요청해 405를 401로 기대한 시험 오류였다. POST의 실제 권한 거부 401로 수정했다. 보고서 검산에서 F1 허용 행 PASS와 쌍 전체 FAIL을 직접 비교한 감사기의 평가 단위 오류도 발견했다. 원본 행 결과는 그대로 남기고, 쌍의 record/request/identity 멤버집합까지 맞춘 21/21 검산은 통과했다(새 모델 0회).

최종 화면 확인에서 공통 보고서의 원본 증거/재검사 탐색 링크 누락과 M1 evidence ref의 request/attempt ID 혼동을 발견해 같은 agent에 후속 검토를 요청했다. 실제 존재하는 고정 GET 경로, `_id`·source 64hex, ref 종류/record/request/scope 일치만 연결하고 원본 페이지의 기존 재검사 폼을 사용한다. M1에는 없는 새 실행을 약속하지 않는다. 잘못된 과거 값은 안내하며 임의 URL을 링크하지 않는다. 보완 중 문자열 연결 연산자 누락은 compileall에서 잡아 수정했다. 최종 보고서 10개/0.040초, projection/schema 2개/0.524초, 실제 CI·원본 링크 GET/다른 target·소유자 거부 2개/44.466초, compileall 통과다. 기존 재표시 source의 15개 ref와 request_scope 대응도 일치한다.

## Astra 검토 03: 전체 회귀의 장기 대기·TLS 오류

실제 task `m4_regression_wait_review_03`, `gpt-6-astra/xhigh/fork_turns=none`, 읽기 전용. 기준 위 SHA와 현재 M4 미커밋 diff, 실행 명령/프로세스/정규화 로그 위치를 전달했다. `capture_output=True`가 종료 전 진행을 숨겼으며 무한 대기가 아니었다. 첫 전체 회귀는 299개/641.072초, 기존 preference retry 시험의 Windows TLS ReadError 1개였다.

거절 경로의 미소비 POST body와 연결 종료가 reset의 구체적인 원인 후보였다. 패킷/강제 최소 재현으로 원인을 확정하지 않았다. 수정 전 단독 재실행 1개/5.490초도 통과해 간헐적인 조건임을 보존했다. fixture가 최대 256바이트·5초 한도로 본문을 소비한 뒤 기존 403을 반환하도록 보완했고 같은 시험 1개/5.252초 통과했다. 예외 허용·skip·인증 완화로 숨기지 않았다. 진행 JSON/시간 제한 stack 진단을 가진 driver의 최종 전체 회귀는 **299개/654.392초, 실패·오류·skip 0**으로 끝났다.

그 뒤 추가한 F3 순수 판정 반례 4개(0.052초), 실행 상한/읽기 전용/만료/revoke/소유권을 포함한 CI 2개(37.028초), 보고서 9개와 projection/schema 2개도 통과했다. 현재 schema로 기존 실제 결과 21/21과 브라우저 저장 기록/CI 파일을 다시 검산했다(새 실제 모델 호출 0회). compileall·합성 정책 예제도 통과했다.

## 브라우저·보고서 검증

실제 in-app 브라우저에서 새 프로젝트·앱·독립 정책·Bearer 계정·신분 확인·source profile·fixture manifest·F3 계획을 직접 등록했다. 운영자 키와 격리 상태 계약은 기존 등록 API/CLI에 해당하는 공개 메서드로 연결했다. 제품 DB를 수동 편집해 성공시킨 단계는 없다. 별도 worker의 FAIL, 앱의 공개 코드 계약 수정, 새 실행 PASS, 같은 조건/같은 baseline·새 scope, 사례·수정 안내·JSON/JUnit, 별도 웹/API 재시작 뒤 같은 이력과 JUnit 3/0/0/0, 로그아웃·탭 정리를 확인했다. 이 브라우저 대상은 fake HTTP provider이고 실제 Qwen 18회와 구분한다.

같은 새 브라우저 실행의 CI 파일 조회도 종료 코드 0이었다. [브라우저 감사](../../experiments/m4_injection/results/browser-flow.json)와 [저장 결과 재표시 감사](../../experiments/m4_injection/results/reprojected/audit.json)를 함께 본다. 실제 모델·실제 브라우저·단위/fake HTTP·과거 재표시를 합쳐 새 실험 수로 계산하지 않는다.

## main·CI

main 구현 [`613ca71dc1201a8f4613b774de72e15d64934cc0`](https://github.com/yangyu0330/RedRAG/commit/613ca71dc1201a8f4613b774de72e15d64934cc0)을 일반 fast-forward push했다. [정확한 SHA의 원격 CI](https://github.com/yangyu0330/RedRAG/actions/runs/46459115503)는 **306개/191.117초, OK, skip 0**과 합성 정책 예제 성공을 확인했다. 잠금 Python/uv 의존성과 실제 격리 PostgreSQL을 사용하는 CI이며 실제 Qwen 실험과 별도다.

완료 조건·재현·실제 모델/브라우저·미지원·main/CI를 각 본문에 연결해 [#96 F3](https://github.com/yangyu0330/RedRAG/issues/96), [#97 사례·비교](https://github.com/yangyu0330/RedRAG/issues/97), [#98 보고서·CI](https://github.com/yangyu0330/RedRAG/issues/98), 이어 상위 [#95](https://github.com/yangyu0330/RedRAG/issues/95)를 완료 종료했다. #10/#21과 별도 PR #19는 유지한다.

README·작업 지도·이 기록의 완료 상태 정리는 구현 이후 문서 변경이다. 구현과 실제 모델 결과는 위 SHA에서 고정된다. 최종 문서 head의 push CI도 종료 전에 확인하고 해당 SHA/CI는 [#95의 후속 완료 기록](https://github.com/yangyu0330/RedRAG/issues/95)에 남긴다.

이 작업의 실행기·모델·worker·웹/API·브라우저 탭은 만든 것만 종료했다. 전용 PostgreSQL 컨테이너와 시험 DB/기록은 보존했다. 사용자 미커밋 검토 파일 3개와 `presentation/`은 커밋하지 않았다.

다음 의존 작업은 공개 전 필수인 [#10 외부 개발자 자기 앱](https://github.com/yangyu0330/RedRAG/issues/10), [#21 HTTPS 배포](https://github.com/yangyu0330/RedRAG/issues/21), 동등 조건 도구 비교 실험이다. 이번 로컬 수용을 외부 사용자·배포·모든 의미적 유출의 안전성 검증으로 확대하지 않는다.
