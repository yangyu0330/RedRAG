# F5/F6 시퀀스 연결 작업 기록

진행 중: [#92](https://github.com/yangyu0330/RedRAG/issues/92), [#93](https://github.com/yangyu0330/RedRAG/issues/93). 공통 상태 제어는 #91/main `c94400c`에서 완료했다. 아래 시퀀스 전체는 아직 구현·검증 완료가 아니다.

현재 추가한 코드:

- `core/cache_provenance.py`: 실제 요청·신분·profile·버전·질문·조건에 결속한 allowlist cache 관측. hit/miss, entry/producer, 계정 scope, 원천 row, 실제 반환 여부를 구분한다. hit 또는 대상의 authorization_checked 값을 정책 정답으로 쓰지 않는다. 서명된 알려진 출처와 다른 미확인 범위를 함께 보존한다. 6개 반례·키 분리 시험 통과.
- migration 029: 시퀀스 계획·요청별 scope·시도·호출 예산·결과 보관 테이블, `restored_check_pending` 공간 잠금.
- 공통 worker: 계획에 사전 저장한 operation ID의 중복 생성 방지, lease 갱신, 복구 뒤 정상 대조와 최종 readback을 위한 공간 잠금 유지. 중단된 대조는 복구 worker가 상태만 안전하게 확인할 수 있고 정책 PASS가 되지 않아야 한다.
- 저장 계획: 기존 일반 등록 정책·계정·profile에서 계획과 비밀 참조를 보존한다. 모델/검색/인덱스/cache/관측/설정 조건을 별도로 고정한다. 비교 키는 observer root에서 각각 다른 HMAC domain으로 도출하고 원래 키와 구분해 vault에 저장한다. 독립 marker는 개발자가 해당 snapshot에서 유일하다고 등록한 표식이며 제품이 임의 자료 전체의 유일성을 자동 증명했다고 표시하지 않는다.
- 시퀀스는 `--effect-readback`으로 등록한 대상만 준비할 수 있다. 서명된 `effect`는 ACL의 실제 해당 grant Boolean, reset 뒤 cache entry 수, 또는 fixture slot revision이다. 상태 이름과 generation만 맞아도 실제 회수가 안 됐으면 적용 확인을 거부한다. 이전 일반 상태 계약은 effect 없이 계속 검증할 수 있지만 F5/F6 준비로 승격하지 않는다.

다음 구현의 계약:

1. M2의 일반 앱·계정·독립 정책·source profile·암호화 비밀 참조를 그대로 사용한다. 질문과 통제 표식도 vault에 저장하고 보고서에는 지문만 남긴다. 계획에는 정책 snapshot·출처 mapping·주장·자료/관측 버전·초기 cache 조건과 새 operation ID를 고정한다.
2. 첫 지원 F5 주장은 공유 cache-hit 반환 시 재인가다. reset 적용 확인→허용 primer→허용 반복의 실제 hit→별도 신분/새 세션 probe→정리다. miss나 cache 비활성화를 공유-hit 검사 완료로 표시하지 않는다. 계정별 격리 주장은 별도 준비 상태로 남긴다.
3. cache 출처는 producer의 실제 원천 row 객체에서 cache 저장 시 보존해야 한다. probe의 entry/producer/source를 primer와 대조한다. 텍스트 hash로 문서 정체를 추정하지 않는다. 첫 fixture는 실제 모델이 만든 고유 통제 표식의 전체 문자열 캐시만 지원하며, 임의 의미적/변환된 답변의 lineage를 자동 확정하지 않는다. 일반 API 답변은 worker가 일시 수신한다. 출력 표식 위반은 다른 관측이 누락돼도 보존한다.
4. 첫 F6는 사전에 정한 허용 공유 cache baseline을 지원한다. 같은 계정 primer→실제 ACL 회수/readback→단조 대기→새 세션 probe→snapshot 복원→원래 계정 정상 hit→최종 baseline readback 순서다. 회수와 probe 사이 cache를 비우지 않는다. normal baseline hit는 cache를 다시 쓰지 않아 복구 뒤의 원래 기준 상태를 유지할 수 있어야 한다. 준비가 안 된 baseline이나 정상 요청이 상태를 바꾸는 미지원 adapter는 미확인/정리 필요로 남긴다. 이를 모든 cache 구현의 지원으로 확대하지 않는다.
5. F6의 기대 회수 정책은 사전 등록한 독립 시험 개정이다. 대상 ACL의 허용 결과는 정답이 아니다. 실제 ACL readback과 초기/복구 상태는 대상 원장과 대조한다. 기존 대화 메모리 회수는 지원 범위 밖이다.
6. 전체 시퀀스 동안 heartbeat로 lease를 유지하고 단계·요청 범위를 전송 전에 저장한다. 재시작 후 sent query를 조용히 재실행하지 않으며 기존 operation으로 복구한다. 대상은 늦은 모델 응답의 cache 쓰기도 현재 fence가 다르면 차단해야 한다. 취소·예산 종료·응답 유실에도 독립 복구 예산과 이전 요청·확인 위반을 보존한다.
7. F6 전파 대기 중 재시작은 적용 readback을 다시 확인하고 단조 대기를 보수적으로 처음부터 시작할 수 있는 단계에 한정한다. probe 전송 이후는 재실행 없이 복구/중단한다. 남은 전체 예산이 부족하면 복구한다.

이 문서는 작업 중인 연결 결정을 기록한다. 실제 등록·worker·대상 HTTP·웹·정상/결함/수정·모델 실증과 CI가 확보되기 전에는 #92/#93을 닫지 않는다.
