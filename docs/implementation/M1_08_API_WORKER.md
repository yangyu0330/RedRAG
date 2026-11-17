# M1-08 API·저장·워커 진행 기록

[#9](https://github.com/yangyu0330/RedRAG/issues/9)는 외부 개발자의 앱을 검사한 결과를 인증된 HTTPS 경로에서 보존·조회하기 위한 단계다. 이 브랜치는 **진행 중**이며 아직 배포 가능한 서비스나 이슈 완료 산출물이 아니다.

## 현재 구현한 경계

- `Store.migrate()`는 PostgreSQL에 프로젝트, 대상, 정책 스냅샷, 실행과 시도를 만든다. 정책 개정은 전체 내용의 fingerprint와 함께 불변으로 보존한다. 연결 문자열은 객체 표현에 출력하지 않는다.
- 운영자가 프로세스 내부에서 별도로 등록한 무작위 owner key와 target evidence key는 해시만 DB에 저장한다. owner key는 한 프로젝트의 결과·정책·실행을 선택하며 evidence key는 별도 한 대상에만 묶인다. 동일 key를 재사용하지 않는다. 공개 가입·자격증명 발급 UI는 없다. 키 길이 검사만으로 난수성은 증명되지 않으므로 운영자는 암호학적 난수로 발급해야 한다.
- 제한 API는 인증된 운영자의 정책 등록, 실행 대기, 상태·결과 조회, 취소와 대상 key를 이용한 증거 수신을 제공한다. 증거의 project/target은 payload가 아닌 key 소유권에서 결정한다. 서버가 만든 시도 범위·계정·버전·등록 출처와 만료 시각을 대조하고 PostgreSQL 행 잠금으로 nonce의 동시 재사용을 거부한다. source binding의 진실성은 고객 측 주장이라는 한계가 남는다.
- 정규화 증거는 64 KiB 이하로 수신하고 다시 allowlist 검증한다. 다른 본문 필드와 중복 JSON 키를 거부하며 일반 오류는 고정 코드만 반환한다. 알려진 evidence key는 본문에 포함되지 않게 검사한다. 타 서비스의 APM이나 reverse proxy 로깅 설정까지 이 코드가 제어하는 것은 아니다.
- 단일 worker의 PostgreSQL session 잠금과 queue·호출 예산, queued/running/cancelling/cancelled/failed/interrupted 상태를 마련했다. 잠금 재획득 시 이전 running 시도는 interrupted로 남기며 자동 재실행하지 않는다. 취소나 실패 때 이미 받은 부분 증거와 시도는 지우지 않는다. 이는 상태 기반 구성요소이며 실제 실행 루프는 아직 없다.
- `purge_expired()`는 종료 30일이 지난 정규화 evidence/result를 삭제하고 시도 상태·이유를 남긴다. 이 함수가 일정에 따라 자동 실행되도록 연결하지 않았고 사용자 단위 삭제·백업 삭제도 미구현이다. 별도 선택 원문·답변 저장 기능은 아직 없으므로 계획된 7일 보관 설정도 적용할 저장 경로가 없다.

## 검증과 미완료

로컬 격리 컨테이너의 PostgreSQL **17.11**, Python **3.12.10**, FastAPI **0.162.2**, psycopg/psycopg-binary **3.3.9**, Uvicorn **0.54.0**을 설치·연결했다. psycopg는 [LGPL-3.0](https://github.com/psycopg/psycopg/blob/master/LICENSE.txt), FastAPI는 [MIT](https://github.com/fastapi/fastapi/blob/master/LICENSE), Uvicorn은 [BSD-3-Clause](https://github.com/Kludex/uvicorn/blob/main/LICENSE.md)다. 배포 이미지로 배포할 때 각 구성요소의 라이선스 고지와 변경·교체 가능성을 별도로 확인해야 한다.

`REDRAG_TEST_DATABASE_URL`에 **격리된 폐기용 DB**의 연결 설정을 안전한 로컬 환경 변수로 제공한 다음 `uv run --locked python -m unittest discover -s tests -p test_service_postgres.py -v`를 실행한다. 값은 명령 인자나 보고서에 넣지 않는다. 변수 없이 실행하면 DB 통합 시험은 skip되며 통과한 것으로 세지 않는다. CI는 테스트 전용 PostgreSQL 서비스와 합성 자격증명을 사용한다.

실제 DB와 FastAPI 테스트 클라이언트에서 프로젝트 간 조회·증거 주입, 서로 다른 key, nonce 불일치·만료·동시 재사용, 중복 JSON·크기 초과·원문 필드, 취소, worker 잠금·재시작과 수동 보관 삭제를 확인했다. 이 DB 시험 8개를 포함한 전체 로컬 시험 **130개가 통과**했다. 테스트 클라이언트는 배포된 HTTPS가 아니다.

최초 원격 push CI는 nonce 난수 문자열이 `_`로 시작했을 때 allowlist 식별자 규칙에 맞지 않아 실패했다. 생성하는 nonce에 영문 접두사를 붙이고 `_`와 `-`로 시작하는 난수에 대한 DB·연결기 회귀 사례를 추가했다. 수정 후 관련 로컬 DB 시험 9개와 연결기 시험 14개가 통과했으며, 최신 head의 원격 CI에서 전체를 다시 확인한다.

**아직 필요한 작업:** 대상 제어 확인, 안전한 비밀 참조, 고정된 사례 manifest, 실제 연결기→수집기→판정기 실행과 DB 결과 저장, 명시적 재시도·프로젝트 간 공정 대기열, 실제 HTTP 서버·PostgreSQL 재시작, 기본 보관의 자동 실행·사용자 삭제, 인증된 HTTPS 배포 및 외부 개발자 자기 앱의 종단 검증. 완료 결과를 임의로 만들지 않으며, 이 상태에서 #9는 열린 Draft로 둔다.
