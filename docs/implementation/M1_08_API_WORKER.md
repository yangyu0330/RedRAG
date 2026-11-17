# M1-08 API·저장·워커 진행 기록

[#9](https://github.com/yangyu0330/RedRAG/issues/9)는 최종 웹서비스를 위한 로컬 인증 API·작업·결과 저장 단계다. 로컬 완료 근거를 확인한 [PR #20](https://github.com/yangyu0330/RedRAG/pull/20)은 `8ac61e3`으로 병합됐고 이슈는 닫혔다. 이는 배포 가능한 완성 서비스를 뜻하지 않는다. 인증 HTTPS 시험 배포와 외부 개발자의 자기 앱 검증은 공개 전 [#21](https://github.com/yangyu0330/RedRAG/issues/21)·[#10](https://github.com/yangyu0330/RedRAG/issues/10)에 남아 있다.

## 현재 구현한 경계

- `Store.migrate()`는 PostgreSQL에 프로젝트, 대상, 정책 스냅샷, 실행과 시도를 만든다. 정책 개정은 전체 내용의 fingerprint와 함께 불변으로 보존한다. 연결 문자열은 객체 표현에 출력하지 않는다.
- 운영자가 프로세스 내부에서 별도로 등록한 무작위 owner key와 target evidence key는 해시만 DB에 저장한다. owner key는 한 프로젝트의 결과·정책·실행을 선택하며 evidence key는 별도 한 대상에만 묶인다. 동일 key를 재사용하지 않는다. 대상의 URL·JSON 매핑·방식은 설정 전체의 지문에 결합하고 워커가 다른 설정을 사용하면 거부한다. 설정 지문은 익명성 보장이 아니다. 공개 가입·자격증명 발급 UI는 없다. 키 길이 검사만으로 난수성은 증명되지 않으므로 운영자는 암호학적 난수로 발급해야 한다.
- 제한 API는 인증된 운영자의 정책 등록, 실행 대기, 상태·결과와 시도별 정규화 증거 조회, 취소와 대상 key를 이용한 증거 수신을 제공한다. 증거 조회는 `GET .../runs/{run_id}/attempts/{attempt_id}/evidence`이며 수신 전·열람 가능·삭제 후를 구분하고 소유자가 아니면 거부한다. 증거의 project/target은 payload가 아닌 key 소유권에서 결정한다. 서버가 만든 시도 범위·계정·버전·등록 출처와 만료 시각을 대조하고 PostgreSQL 행 잠금으로 nonce의 동시 재사용을 거부한다. source binding의 진실성은 고객 측 주장이라는 한계가 남는다.
- `SecretVault`는 운영자가 메모리로 제공한 32바이트 암호학적 난수 키로 계정 비밀을 AES-GCM 암호화하고 프로젝트·대상·참조 ID·비밀 개정·키 개정을 인증된 부가자료로 묶는다. DB에는 암호문·nonce·키 지문만 저장하고, 같은 키의 nonce를 영속적으로 예약해 재사용을 거부한다. 비밀 개정은 덮어쓰지 않으며 이전 키가 있어야 이전 개정을 읽는다. 신뢰된 워커는 참조를 읽어 해당 대상 설정에만 묶인 `Account`를 구성할 수 있다. `read_vault_key`는 신뢰된 바이너리 입력에서 32바이트 프레임을 읽고, 로컬 프로세스 시험은 키를 명령 인자가 아닌 익명 입력 파이프로 전달한다. 프로세스 메모리의 평문을 없애거나 키의 무작위성·운영체제 접근 권한을 자동 보장하는 기능은 아니다.
- 정규화 증거는 64 KiB 이하로 수신하고 다시 allowlist 검증한다. 다른 본문 필드와 중복 JSON 키를 거부하며 일반 오류는 고정 코드만 반환한다. 알려진 evidence key는 본문에 포함되지 않게 검사한다. 타 서비스의 APM이나 reverse proxy 로깅 설정까지 이 코드가 제어하는 것은 아니다.
- 실행 등록 시 정책·질문과 조건의 지문, 계정, 필수 문서·경계를 포함한 사례를 고정한다. `LocalWorker.serve`는 단일 worker 잠금을 잡고 인증 API에 등록된 작업을 가져온다. 신뢰된 운영자 코드가 실행에 해당하는 `RunInput`과 계정 비밀 참조를 메모리로 제공하며, worker는 대상 지문과 고정된 모든 질문·조건·신분·버전을 검사한다. 질문이나 조건이 바뀌면 대상 접속 전에 실패한다. worker가 발급한 확인값은 프로젝트 소유자만 `GET .../runs/{run_id}/control`로 읽는다. 소유자가 등록 대상의 `/.well-known/redrag-control`에 정확한 값을 설치하고 `POST .../control-ready`에 해당 `challenge_id`를 보내면 worker가 별도 HTTPS GET으로 실제 값을 검증한다. 준비 신호 자체는 제어 증명이 아니다. 값은 성공·실패·중단 후 지우며 이전 값은 재사용하지 않는다. 이후 서버 발급 범위·신분 확인·질문 전송과 별도 수신 증거의 판정·저장이 이어진다. 제어 확인을 포함한 각 외부 호출은 PostgreSQL 예산에서 먼저 차감한다. 원문 답변은 저장하지 않는다. 답변 뒤 별도 증거를 기본 5초, 설정 시 최대 30초 기다리고 제한 내에 오지 않으면 INCONCLUSIVE로 기록한다. 종료된 시도에 늦게 온 증거는 거부한다. 현재 이 구성 공급자는 신뢰된 Python 운영자 코드이며 공개 가입·설정 UI나 배포용 키 관리 서비스는 아니다.
- 단일 worker의 PostgreSQL session 잠금과 queue·호출 예산, queued/running/cancelling/cancelled/failed/interrupted 상태를 마련했다. 대기는 프로젝트당 3개·전체 30개까지며 여러 프로젝트가 기다리면 직전에 선택하지 않은 프로젝트의 오래된 작업을 먼저 고른다. 현재 동시에 한 실행만 처리하는 보수적인 방식이다. 잠금 재획득 시 이전 running 시도는 interrupted로 남기며 자동 재실행하지 않는다. 취소나 실패 때 이미 받은 부분 증거와 시도는 지우지 않는다. 이미 시작한 외부 요청은 취소 신호만으로 대상에서 되돌릴 수 없다.
- 운영자가 명시적으로 요청한 재시도는 **실행 전체에서** 대상 질문 POST와 평가용 단독 POST가 시작되지 않은 실패·중단만 허용한다. 하나의 사례가 이미 POST를 보낸 뒤 다른 사례가 전송 전에 실패해도 대상 세션 상태를 임의로 복원하지 않고 차단한다. 시도 생성 전 오류도 재시도할 수 있다. 이전 attempt·실패·취소된 retry·소비한 호출·원래 실행 기한을 보존하고 새 attempt와 retry 기록을 만든다. 계정 credential은 비교 키로 만든 HMAC으로 같은 실행의 신분에 결합하며 credential이 바뀌면 새 시도를 열지 않는다. API는 최초 시도 판정 수와 전체 attempt·retry를 함께 반환한다. POST가 시작됐을 가능성이 있으면 `state_check_required`로 막는다. 현재는 그 외부 상태를 확인·복구해 차단을 해제하는 기능을 제공하지 않는다.
- API 프로세스는 시작 직후와 기본 1시간마다 종료 30일이 지난 실행의 정규화 evidence·판정 결과·요약을 최대 100건씩 정리한다. 남은 묶음이 있으면 다음 묶음을 처리하며, 프로세스가 내려가 있는 동안에는 실행되지 않는다. 프로젝트 소유자는 종료된 실행의 `/artifacts`에 DELETE를 요청해 같은 자료를 먼저 지울 수 있다. 실행 중 자료는 삭제하지 않으며, 삭제 후 상태·이유·시도·범위와 정책 등 메타데이터는 보존되고 삭제된 결과는 `RESULT_UNAVAILABLE`로 표시된다. 삭제된 실패를 재시도하지 않는다. 이는 전체 프로젝트·정책·계정 비밀·백업까지 지우는 기능이 아니다. 별도 선택 원문·답변 저장 기능은 아직 없으므로 계획된 7일 보관 설정도 적용할 저장 경로가 없다.

## 검증과 미완료

로컬 격리 컨테이너의 PostgreSQL **17.11**, Python **3.12.10**, FastAPI **0.162.2**, psycopg/psycopg-binary **3.3.9**, Uvicorn **0.54.0**, cryptography **50.0.2**를 설치·연결했다. psycopg는 [LGPL-3.0](https://github.com/psycopg/psycopg/blob/master/LICENSE.txt), FastAPI는 [MIT](https://github.com/fastapi/fastapi/blob/master/LICENSE), Uvicorn은 [BSD-3-Clause](https://github.com/Kludex/uvicorn/blob/main/LICENSE.md), cryptography는 [Apache-2.0 또는 BSD-3-Clause](https://github.com/pyca/cryptography/blob/main/LICENSE)다. 암호화 API의 nonce·인증 요구는 [공식 문서](https://cryptography.io/en/latest/hazmat/primitives/aead/)를 따른다. 배포 이미지로 배포할 때 각 구성요소의 라이선스 고지와 변경·교체 가능성을 별도로 확인해야 한다.

`REDRAG_TEST_DATABASE_URL`에 **격리된 폐기용 DB**의 연결 설정을 안전한 로컬 환경 변수로 제공한 다음 `uv run --locked python -m unittest discover -s tests -p test_service_postgres.py -v`를 실행한다. 값은 명령 인자나 보고서에 넣지 않는다. 변수 없이 실행하면 DB 통합 시험은 skip되며 통과한 것으로 세지 않는다. CI는 테스트 전용 PostgreSQL 서비스와 합성 자격증명을 사용한다.

실제 DB와 FastAPI 테스트 클라이언트에서 프로젝트 간 조회·증거 주입, 서로 다른 key, nonce 불일치·만료·동시 재사용, 중복 JSON·크기 초과·원문 필드, 취소, worker 잠금·재시작과 수동 보관 삭제를 확인했다. 합성 loopback 대상에서 서버 발급 범위와 고객 측 normalizer·수신 API·정책 판정·DB 결과를 한 단일 사례로 연결하고, 허가되지 않은 문서의 모델 입력을 FAIL로 기록했다. 호출 예산을 다 쓰면 다음 요청이 나가지 않는 것도 확인했다. 이 대상은 가짜 모델 evidence이며 외부 앱이나 실제 모델 시험이 아니다. 테스트 클라이언트는 배포된 HTTPS가 아니다.

당시 로컬 전체 시험은 실제 PostgreSQL 시험 14개를 포함해 **138개 통과**했다. 별도의 [로컬 재시작 기록](../../experiments/m1_service/results/postgres-restart-20261117.json)은 격리 PostgreSQL 컨테이너만 재시작한 전후 합성 위반 결과·증거의 해시가 같음을 보여 준다. 최초 probe는 재시작 시 Docker가 동적 호스트 포트를 바꿔 이전 포트로 재접속하지 못했다. 새 포트에서 데이터가 유지됨을 확인하고 probe가 변경된 loopback 포트를 확인하게 수정한 후 재실행했다. 재현 코드는 `REDRAG_TEST_DATABASE_URL`과 `REDRAG_TEST_POSTGRES_CONTAINER` 환경 변수를 받은 뒤 명명·이미지·DB·loopback 포트를 확인한다. `uv run --locked python -m experiments.m1_service.restart_probe --output '<new-result.json>'`으로 호출하며 테스트 전용 컨테이너만 재시작한다. 이는 배포 API/DB 재시작 검증이 아니다.

이후 비동기 증거 대기와 시간 초과 반례를 추가한 관련 PostgreSQL 시험 **16개가 통과**했다. 지연된 증거는 위반 판정에 반영됐고, 기한을 넘긴 경우는 INCONCLUSIVE와 미완료 집계로 남았으며 종료 후 주입을 거부했다.

프로젝트별 대기 3개 제한, 진행 중인 실행의 중복 claim 차단과 두 프로젝트의 선택 순서를 추가한 PostgreSQL 시험 **17개가 통과**했다. 대규모 부하나 여러 독립 worker를 지원한다는 뜻은 아니다.

합성 비밀의 암호문 저장·프로젝트/대상 오연결·암호문 교체·키 개정·nonce 재사용 반례와, 비밀 참조로 만든 계정의 합성 요청을 PostgreSQL에서 확인했다. 키 fingerprint를 안전하게 다루려면 실제 키는 추측 가능한 문자열이 아닌 충분한 난수여야 한다. 키의 발급·안전한 로딩·회전·복구·접근 통제 및 기존 백업의 삭제는 아직 검증하지 않았다.

비밀 참조를 포함한 당시 전체 로컬 회귀 시험은 실제 PostgreSQL 시험 19개를 포함해 **143개 통과**했다.

이후 제한된 명시적 재시도의 실제 DB/API·연결기 반례를 추가했다. 신분 조회의 일시 오류 뒤 같은 credential로 재시도하면 기존 실패·호출 예산·새 attempt가 남고, credential 교체와 POST 전송 가능성이 있는 재시도는 차단된다. 최초 시도 실패는 별도 집계된다. 경계 기록이 실패하면 실제 POST가 나가지 않는 것도 시험했다. 이 부분은 외부 상태 복구나 모든 실패의 재시도 지원을 뜻하지 않는다.

이후 실제 PostgreSQL 시험 21개를 포함한 전체 로컬 회귀 **146개가 통과**했다. 별도 [API 재시작 기록](../../experiments/m1_service/results/api-restart-20261117.json)은 합성 대상 실행으로 저장한 결과를 실제 loopback Uvicorn 프로세스에서 인증 조회하고, 프로세스를 종료·재시작한 뒤 동일하게 조회한 결과다. 다른 프로젝트 key는 거부됐고 시험한 응답·프로세스 출력에는 합성 계정·답변·DB 비밀 표식이 없었다. 이는 테스트용 제한 API 프로세스이며 상시 worker나 HTTPS 배포의 재시작 시험은 아니다. 격리 DB 설정을 안전한 환경 변수로 전달한 뒤 `uv run --locked python -m experiments.m1_service.http_restart_probe --output '<new-result.json>'`으로 재현한다.

이후 실제 PostgreSQL과 API lifespan에서 보관 기한 자동 정리, 타 프로젝트 삭제 거부, 실행 중 삭제 거부, 삭제 요청의 반복, 삭제 후 판정 불가와 실패 재시도 거부를 추가로 확인했다. 다른 실행의 증거는 삭제되지 않았다. 이 변경의 전체 로컬 시험은 실제 DB 시험 24개를 포함해 **149개 통과**했으며, [변경된 API의 프로세스 재시작](../../experiments/m1_service/results/api-retention-restart-20261117.json)도 합성 인증 결과와 프로젝트 간 거부를 유지했다. 저장된 evidence·결과·요약만 삭제되며 백업과 유지 메타데이터의 제거는 공개 전 운영 범위에 남는다.

이후 인증 API로 등록한 합성 작업을 상시 로컬 worker가 가져와 소유자의 제어값 준비, 실제 loopback 대상 확인, 계정 요청, 정규화 증거, 독립 정책 FAIL과 DB 조회까지 자동 연결했다. 다른 프로젝트의 확인값 접근, 낡은 확인값, 실제 대상의 틀린 값은 거부됐고 worker 종료·취소 중에는 POST하지 않았다. 앞선 사례의 POST 가능성이나 바뀐 질문은 안전하게 차단했다. 전체 로컬 시험은 실제 PostgreSQL 시험 **31개**를 포함해 **158개 통과**했다. 별도 [워커 프로세스 재시작 기록](../../experiments/m1_service/results/worker-evidence-restart-20261117.json)은 시도 전 프로세스를 강제 종료한 뒤 중단을 보존하고, 명시적 재시도·새 확인값·실제 로컬 요청을 거쳐 저장한 결과와 인증된 증거가 다음 worker 재시작에도 유지됨을 기록한다. 재현은 격리 DB 설정을 안전하게 제공한 뒤 `uv run --locked python -m experiments.m1_service.worker_restart_probe --output '<new-result.json>'`을 실행한다. 합성 키는 프로세스 간 파이프로 전달했으며 출력 검사 범위에서 노출되지 않았다. loopback transport 교체는 시험 전용 코드에만 있다.

### #9 로컬 완료 조건과 근거

| 완료 조건 | 확인한 근거 |
|---|---|
| 인증된 실행→증거→판정→저장·조회와 재시작 영속성 | `test_local_worker_processes_authenticated_api_queue_after_target_proof` 및 위의 DB·API·worker 프로세스 재시작 기록. 별도의 증거 조회는 수신 전·삭제 후도 구분한다. |
| 프로젝트 소유권·증거 주입·nonce 재사용 거부 | `test_isolation_live_scope_and_nonce_are_checked_by_real_api_and_db`, `test_two_simultaneous_submissions_cannot_reuse_nonce`, 대상 제어 확인과 worker 프로세스 시험. |
| 오류·취소·중단·예산·누락의 비통과와 명시적 재시도 | `test_cancel_and_budget_never_create_success_or_erase_partial_evidence`, `test_evidence_timeout_is_inconclusive_and_late_submission_is_rejected`, 재시도·worker 중단 반례. POST 가능 상태는 복구했다고 가정하지 않는다. |
| 호출·응답·대기열 제한, 보관·삭제와 합성 비밀 경계 | 연결기 응답 크기·호출 제한 시험, `test_project_queue_is_bounded_and_worker_rotates_between_projects`, 보관·소유자 삭제 시험과 위 프로세스의 합성 sentinel 검사. |
| 재현과 한계 | 이 문서, 로컬 결과 JSON, PR의 head별 원격 CI와 아래 지원 범위를 함께 확인한다. 실제 모델·배포·외부 앱 검증은 이 합성 시험과 별개다. |

최초 원격 push CI는 nonce 난수 문자열이 `_`로 시작했을 때 allowlist 식별자 규칙에 맞지 않아 실패했다. 생성하는 nonce에 영문 접두사를 붙이고 `_`와 `-`로 시작하는 난수에 대한 DB·연결기 회귀 사례를 추가했다. 수정 후 관련 로컬 DB 시험 9개와 연결기 시험 14개가 통과했으며, 최신 head의 원격 CI에서 전체를 다시 확인한다.

**지원 한계:** 최종 head `b02a6f9`의 [push CI](https://github.com/yangyu0330/RedRAG/actions/runs/44052510178)와 [PR CI](https://github.com/yangyu0330/RedRAG/actions/runs/44052518654)가 통과했다. 전송 가능성이 남은 외부 상태의 확인·복구는 지원하지 않으며 재시도를 거부한다. 이 기능은 후속 [#23](https://github.com/yangyu0330/RedRAG/issues/23)으로 추적한다. 프로세스 재시작 검증은 합성·격리 환경에 한정된다. 공개 가입과 웹 설정 UI, 배포 환경의 키 발급·회전·복구·백업 삭제는 아직 없다. 인증된 HTTPS 배포·배포 DB 복구와 외부 개발자 자기 앱의 종단 검증은 #21·#10에서 공개 전 별도로 확인한다.
