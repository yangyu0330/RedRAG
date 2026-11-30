# M3 진행 기록

[작업 지도](MONTH_3.md) · [추적 #90](https://github.com/yangyu0330/RedRAG/issues/90)

## 시작 상태

2026-11-30 main `9b9f6c4`와 origin/main의 차이는 0이었다. #27의 F1/F2·F4 실제 등록 앱 결함 수정 전후 수용 조건은 열려 있다. #23은 제한된 표시 설정 경로에서 닫혔으며 M3 ACL·캐시 상태 복구의 완료가 아니다. 기존 미커밋 `docs/reviews/2026-11-19-design-contract-checks.py`, `docs/reviews/2026-11-19-design-review.md`, `presentation/`은 보존했다.

## #91 공통 상태 제어: 로컬 검증 완료, main/CI 대기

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

참고: [PostgreSQL 17 row lock 문서](https://www.postgresql.org/docs/17/explicit-locking.html#LOCKING-ROWS). 트랜잭션 row lock은 공간 원장 갱신을 직렬화하며, 트랜잭션 종료 후의 외부 상태 잠금은 `active_operation`으로 보존한다.

## 남은 작업과 재개점

1. #91 main 반영/정확한 SHA CI 확인 후 충족 조건으로 이슈 갱신.
2. #27 이월 실증. 기존 정상 모델·일반 등록 경로를 재사용하되 새 실행에서 실제 결함·수정을 대조한다.
3. F5/F6 일반 등록·저장·worker·정책·출처·웹·재검사 통합과 실제 모델/장애 대조.
4. F3 고정 fixture와 대표 정상/누락 사례.
5. 완료 조건 검산 후 실제 충족 이슈만 종료. #10/#21은 유지한다.
