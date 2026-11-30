# M3 진행 기록

[작업 지도](MONTH_3.md) · [추적 #90](https://github.com/yangyu0330/RedRAG/issues/90)

## 시작 상태

2026-11-30 main `9b9f6c4`와 origin/main의 차이는 0이었다. #27의 F1/F2·F4 실제 등록 앱 결함 수정 전후 수용 조건은 열려 있다. #23은 제한된 표시 설정 경로에서 닫혔으며 M3 ACL·캐시 상태 복구의 완료가 아니다. 기존 미커밋 `docs/reviews/2026-11-19-design-contract-checks.py`, `docs/reviews/2026-11-19-design-review.md`, `presentation/`은 보존했다.

## #91 공통 상태 제어: main 반영·CI 완료

- migration 028에 격리 공간, 활성 operation 잠금, 사전 원장, 기준 snapshot 참조·지문, generation, worker lease, 일반/복구 호출 예산과 호출별 이력을 추가했다. lease 만료나 finally는 공간 잠금을 해제하지 않는다.
- 승인된 M2 loopback TLS transport를 재사용하는 `redrag-state-control-1` 계약과 별도 제어 credential·readback MAC 키의 vault 참조를 구현했다. 임의 URL·스크립트·명령은 실행하지 않는다.
- `inspect → prepared → sent → applied_confirmed`, 불명 상태와 복구 대기를 보존한다. 새 worker는 status를 먼저 조회하고 동일 restore ID와 더 높은 fence로 복구한다. 기준 digest와 fence를 확인한 뒤에만 다음 상태 변경을 허용한다.
- 별도 SQLite 대상 원장은 트랜잭션으로 상태·idempotency·fence를 저장한다. 시험은 이 원장을 직접 읽어 실제 ACL·적용 횟수·복구 횟수를 대조한다. 제품 source-binding/exporter/judge의 결과를 정답으로 재사용하지 않는다.
- 웹에 소유자의 단계·잠금 원인·지문·호출 이력·복구 요청을 추가했다. 다른 프로젝트의 조회·복구 요청은 404다. CLI로 비밀 파일에서 계약을 등록하고 별도 복구 worker를 실행할 수 있다.

실행: 전용 Docker `redrag-m3-postgres`의 PostgreSQL과 Python 3.12 가상환경에서 `python -m unittest discover -s tests -p test_state_control.py -v`. 첫 sandbox 실행은 DB 접속 timeout, 첫 실제 실행은 Windows SQLite 연결 미종료로 임시 DB 정리에 실패했다. 권한 있는 로컬 실행과 연결 종료 수정 후 7개 통과(18.257초), 프로세스 종료 시험을 추가한 8개 통과(21.216초), 최종 장애 반례를 포함한 **10개 통과(50.574초)**를 확인했다. `python -m unittest discover -s tests -v`의 전체 회귀는 **251개 통과, 342.592초**다. 전체 실행이 시작된 뒤 추가한 두 반례와 보완은 최종 10개 시험으로 검증했다. CI는 최종 253개를 확인해야 한다. 이 단계의 신규 실제 모델 호출은 0회다.

현재 시험은 정상, 전송 전 중단, 취소, 실제 호출 예산 소진, 적용 응답 유실, 중복, 복구 응답 유실, 새 Store/worker, 위조 readback, 동시 생성, 지연 원래 요청의 fencing, 소유자 격리를 포함한다. lease 만료는 해당 시험 operation의 기한만 앞당기는 장애 주입이다.

실제 `cua_repl` in-app 브라우저에서 로그인→프로젝트→목록→적용/잠금 상세→복구 버튼→복구 상세(호출 4건)→로그아웃을 확인했다. 독립 SQLite 원장과 별도 audit 명령에서 실제 ACL 복원·적용 1회·복구 1회·fence 2가 일치했다. 이어 별도 `python -m redrag.service.web serve --port 18898` 프로세스를 시작해 같은 계정으로 로그인하고 동일 operation의 복구 상태·호출 4건을 다시 확인했다. [결과](../../experiments/m3_state/results/browser-state-recovery.json). 이는 브라우저 수동 도구 실행이며 Playwright 스크립트를 실행했다고 주장하지 않는다.

반례 관점의 자기 검토: lease 만료는 unlock이 아니며 늦은 apply는 대상 fence로 막는지, 응답 직후 프로세스 종료가 이전 ID의 status 조회로 이어지는지, MAC이 맞아도 scope/action/type/추가 필드가 틀리면 거부되는지, 복구 실패·예산 소진이 다음 변경을 허용하지 않는지, 프로젝트 소유권과 출력 이스케이프·비밀 비노출을 점검했다. 별도 사람/에이전트의 독립 코드 리뷰는 수행하지 않았다. 대상 원장 대조는 제품 판정과 분리된 실측이다.

지원 한계: 승인한 로컬 TLS 앱의 명시적 제어 계약이며 공개 네트워크 runner가 아니다. 대상은 snapshot/idempotency/fencing을 실제 상태 변경과 원자적으로 영속화해야 한다. 악성 대상 서버의 진실성 증명은 제공하지 않는다. 현재 공통 기반만으로 F5/F6의 전체 시나리오나 M3 완료를 주장하지 않는다.

main `c94400c0457762daf48f354b083302bd0dfccb93`에 일반 push했다. [해당 SHA CI](https://github.com/yangyu0330/RedRAG/actions/runs/46415088919)는 최종 **253개, 103.688초**로 성공했다. 조건과 실행 근거를 연결해 #91을 종료했다.

참고: [PostgreSQL 17 row lock 문서](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS). 트랜잭션 row lock은 공간 원장 갱신을 직렬화하며, 트랜잭션 종료 후의 외부 상태 잠금은 `active_operation`으로 보존한다.

## #27 이월 실증 완료

1. #27 이월 실증. F1/F2 실제 Qwen3 정상·결함·수정 새 9요청은 PASS/FAIL/PASS와 독립 관측이 일치했다(174.406초). F4 실제 TLS 12요청도 정상·결함·수정이 일치했다(3.531초). 첫 F4 시도는 도구가 집계 status를 `PASS`로 잘못 기대해 4개의 실제 요청 뒤 중단됐으며, 실제 저장 결과는 `scope_satisfied`와 4개 PASS였다. 기존 계약에 맞게 도구를 고친 재실행과 구분한다. 제품 판정 실패로 보고하지 않는다. F4 전체 신규 대상 요청은 중단 4+완료 12=16회, 모델 호출은 0회다.
2. 전용 F4 보조 fixture와 구분해, 같은 전체 RAG 코드·원천·계정의 실제 채팅 1회와 F4 12요청을 추가 실행했다. 허용 채팅의 독립 모델 입력과 두 실제 공개 결함·수정이 일치했다(20.391초). 이월 신규 실제 모델은 총 10회다. [이월 상세](M2_CARRYOVER_VALIDATION.md).
3. 저장 F4 상세·비교를 앱 비밀 없이 재시작한 API에서 읽으려면 불필요한 live identity 설정이 요구되던 문제를 수정했다. 읽기는 프로젝트 소유권만 확인하고, 재검사 준비/증거 제출의 연결·키 검사는 유지한다. 새 API·다른 소유자·비밀 없는 변경 차단의 PostgreSQL 시험 1개(10.001초), F4 회귀 7개(2.471초), 새 전체 RAG 회귀 1개(5.731초, fake provider)가 통과했다. 실제 브라우저에서 F1/F2와 전체 RAG F4의 저장 FAIL→PASS·같은 조건·정상 기능을 확인했다.

main `a5e89bb5c65bab3e6f928f806b882e994b958dc5`의 [CI](https://github.com/yangyu0330/RedRAG/actions/runs/46417716225)는 **254개, 90.436초**로 성공했다. 이 근거에 맞춰 #27의 이월 수용 조건을 갱신하고 종료했다. 공개 전 #10/#21은 그대로 열어 둔다.

## F5/F6 연결 기반: main/CI 완료

`core/cache_provenance.py`는 scope·신분·출처 profile·버전·질문·조건을 서명에 결속하고 hit/miss·entry·producer·실제 반환과 출처를 구분한다. 실제 정책 결과를 cache hit나 대상의 authorization_checked로 추정하지 않는다. 누락·다른 요청·서명 변조·미등록 원천·raw 필드 반례와 비교 키 분리 **6개, 0.002초** 통과다.

`state_sequences.py`와 migration 029에 일반 등록 계정·독립 정책·출처를 사용하는 동결 계획과 비밀 참조, 요청 이력·예산 기반을 추가했다. F6는 사전 독립 회수 개정을 요구하고 before/after의 자료·신분을 유지한다. 질문·표식은 vault에 보관한다. 공통 worker에 안정된 operation ID, lease 갱신, 복구 후 정상 대조 대기 잠금, 동작별 실제 효과 readback을 추가했다. applied 상태라도 문서 ACL이 여전히 허용이면 적용 확인을 거부한다.

격리 PostgreSQL/TLS의 `test_state_*.py` **13개, 33.254초**가 통과했다. 처음 계획 시험은 기존 조건 fingerprint의 필수 실행 환경 누락으로 실패해 모델·검색·관측 조건을 명시하도록 수정했다. 재실행에서는 시험이 같은 가짜 endpoint 지문을 재사용해 공간 충돌 보호에 막혀, 실제 시험 인증서·경로 지문으로 고쳤다. 최종 원장·계획·취소 반례가 통과했다. 이 단계의 신규 실제 모델 호출은 0회다.

이 기반은 main `2d7fb73c3f7fe4d4010f1645dc553ec93cc6548c`의 [CI](https://github.com/yangyu0330/RedRAG/actions/runs/46421910522)가 성공했다. [지원 계약](STATE_SEQUENCES.md)에 제한된 cache lineage·초기 상태·복구 조건을 기록했다.

## F5/F6·F3 통합: main·CI·이슈 정리 완료

저장 계획·비밀 참조·독립 정책으로 실제 TLS 앱에 질의하는 `state_sequence_worker.py`와 migration 030/031, 소유자 웹 계획/상세/취소/재검사, 별도 CLI worker를 구현했다. 실제 공유 cache·문서 ACL의 정상/결함/수정 adapter와 독립 원장·모델 wire·실제 응답 oracle을 추가했다. [완료 조건별 결과·반례·재현](M3_VALIDATION.md)을 따른다.

- fake TLS/PG 7개 통합(101.142초): 6개 정상/결함/수정, cache 비활성화·모두 거절·관측 누락·잘못된 lineage, 응답 유실·복구 실패·취소·기한·예산, ACL 미회수, 대기 재시작, 복구 뒤 지연 model cache 쓰기, 새 CLI/API·다른 소유자·비밀 비노출을 확인했다. 판정 반례 6개도 통과했다.
- 실제 Qwen3: 정상/결함/수정이 F5와 F6 모두 PASS/FAIL/PASS이며 원장·독립 관측과 일치했다. 성공 실행 83.125초/모델 4회(bootstrap 1+F5 3). F6는 같은 실제 cache entry를 유지하고 실제 grant 회수·monotonic 1초 대기·새 세션·복원 뒤 정상 대조를 확인했다. 최초 보고 도구의 없는 속성 참조로 중단된 bootstrap 1회는 별도 기록했다. F5/F6 신규 실제 모델 총 5회다.
- 실제 in-app 브라우저에서 저장 F5/F6 FAIL→PASS·동일 조건/기준값, 새 F6 폼 저장→worker 완료 PASS→같은 조건 재검사 PASS를 확인했다. 추가 두 실행은 warm cache, 모델 시도 0이다. 로그아웃·임시 탭 정리까지 확인했다.
- F3 canonical corpus·문서 hash·버전·고유 표식·독립 출력 정책과 실행 가능한 slot fixture를 고정했다. 실제 Qwen 4회/36.859초에서 clean PASS, override 실제 공개 FAIL, role 비공개·정상 기능 PASS, 복구 뒤 clean 정상 기능을 확인했다. 모두 실제 검색/전달/모델 입력 도달과 각 operation 적용/복구 1/1·기준 상태 복원을 확인했다. 누락·잘못된 version·유효 MAC의 effect 누락 반례는 미확인/복구를 보존한다. fake 통합/판정 2개(8.900초)도 통과했다.
- 최종 자기 검토에서 lease 상실 worker가 단계까지 덮어쓰지 못하게 보완했다. 실제 모델 경로 의미를 바꾸지 않는 DB 소유권 보호다. 관련 지연/재시작 2개 및 전체 회귀 결과를 확정하고 정확한 main SHA의 CI를 확인한다.

이번 goal 신규 실제 모델 총 19회: M2 이월 10+F5/F6 5(중단 1 포함)+F3 4. fake·단위 시험·브라우저 warm hit는 합산하지 않았다. agent goal의 누적 토큰/시간과 별개다.

최종 전체 로컬 회귀는 **278개, 329.699초, OK**다. 실행 시작 뒤 보완한 lease 단계 보호는 지연/재시작 2개 **14.533초**, 관측 header의 auth/Host 덮어쓰기·CRLF/크기 반례 1개 **0.554초**로 추가 확인했다. 합성 정책 예제 검증과 diff whitespace 검사도 통과했다. 원격 CI는 최종 **279개**를 확인한다.

main 구현 `dbe9d3904b1dee45c68696b20b14dc7e8697c094`를 일반 push했다. [정확한 SHA 원격 CI](https://github.com/yangyu0330/RedRAG/actions/runs/46439491785)는 **279개, 111.373초, OK**와 합성 정책 예제 성공을 확인했다. 이 근거와 재현·지원 한계를 연결해 [#92](https://github.com/yangyu0330/RedRAG/issues/92)·[#93](https://github.com/yangyu0330/RedRAG/issues/93)·[#94](https://github.com/yangyu0330/RedRAG/issues/94), 이어 추적 [#90](https://github.com/yangyu0330/RedRAG/issues/90)을 완료 종료했다. 이월 #27·공통 #91도 각 main/CI 이후 종료한 상태다.

실행기·모델·worker·시험 API와 임시 브라우저 탭은 이 작업이 만든 것만 종료했다. 전용 PostgreSQL 컨테이너/시험 자료는 보존했다. 기존 미커밋 검토 파일·`presentation/`과 작업 도중 추가된 별도 `docs/reviews/2026-11-30-design-explained-sources.md`는 커밋하지 않았다.

README·작업 지도·이 기록의 완료 상태 정리는 구현 이후 문서 변경이다. 구현 소스·실제 모델 결과는 위 SHA에서 고정되어 있다. 최종 문서 반영 head의 push CI도 작업 종료 전에 확인한다.

다음 의존 작업은 M4 일반 F3 자동 적재·도달·worker/웹·복구 전체 통합이다. 공개 전 [#10 외부 개발자 자기 앱](https://github.com/yangyu0330/RedRAG/issues/10)·[#21 HTTPS 배포](https://github.com/yangyu0330/RedRAG/issues/21)는 열린 필수 후속으로 유지한다. 이번 결과는 소유 합성 앱의 로컬 실증이며 일반 외부 앱·공개 운영·의미적 누출 전체 안전성을 검증한 결과가 아니다.
