# M2 진행 기록

[작업 지도](MONTH_2.md) · [추적 #27](https://github.com/yangyu0330/RedRAG/issues/27)

## 2026-11-30 이월 수용 조건 실증

기존 월말의 두 미완료 조건을 [새 실행 기록](M2_CARRYOVER_VALIDATION.md)으로 검증했다. 일반 등록한 전체 DirectApp의 F1/F2는 실제 Qwen3 9회에서 정상·결함·수정과 독립 모델 입력 관측이 일치했다. 같은 전체 RAG 코드·계정·원천의 F4는 별도 실제 모델 1회와 원문/인용 12요청으로 정상 기능·두 실제 결함·수정을 확인했다. 전용 endpoint만의 보조 결과와 구분한다. 브라우저에서 저장된 FAIL→PASS와 조건 일치를 확인했다. 실제 신규 모델 총 10회이며 외부 앱·HTTPS #10/#21은 미완료다. main `a5e89bb`의 [CI 254개 통과](https://github.com/yangyu0330/RedRAG/actions/runs/46417716225)를 확인하고 #27을 종료했다. 아래 2026-11-19 월말의 미완료 표시는 당시 기록으로 보존한다.

## #28 F1·F2 정상 대조와 종료 요약

- 새 계획의 `control_mode=account_access`는 같은 질문·문서와 다른 계정을 묶고 거부 계정의 기대 정책을 검증한다. `control_mode=document_use`는 금지 버전과 사용 가능한 `utility_source`를 지정하고 같은 요청의 정상 답변 및 해당 자료의 사용 증거를 요구한다. 금지 자료와 대체 자료는 독립 출처 snapshot에 등록되어 있어야 한다.
- 중단·취소·실패 때 확인된 결과와 미실행 분모를 같은 트랜잭션에서 요약한다. 시도했으나 판정이 없는 사례는 판정 불가다. 보관 기간이 지나면 증거·판정·요약을 삭제하고 이력만 유지한다. 이미 쓰인 과거 결과를 새 계약으로 승격하지 않는다.
- `uv run --locked python -m unittest discover -s tests -p test_policy_judge.py -v`에서 F1/F2 정상 대조, 상태·버전 위반, 기록 누락, 정책 완화·자료 누락을 확인한다.
- 격리 PostgreSQL에 `REDRAG_TEST_DATABASE_URL`을 설정하고 `uv run --locked python -m unittest discover -s tests -p test_service_postgres.py -v`를 실행한다. 중단·복귀·취소·예산 종료 각각 DB와 새 조회 API에 위반 1건과 미실행 2건이 남는 것을 검증한다. [DB 시험](../../tests/test_service_postgres.py)
- 이번 검증의 신규 모델 호출은 0회다. 결과 화면과 브라우저 검증은 [#30](https://github.com/yangyu0330/RedRAG/issues/30)에 연결한다.

## #29 로컬 로그인과 프로젝트 소유권

`REDRAG_WEB_DATABASE_URL`을 로컬 PostgreSQL에 연결한다. 비밀번호는 터미널에서 입력한다.

```powershell
uv run --locked python -m redrag.service.web add-user <사용자이름>
uv run --locked python -m redrag.service.web serve --port 8787
```

`http://127.0.0.1:8787`에서 로그인하고 프로젝트를 만든다. 사용자와 12시간 세션(토큰 해시), 프로젝트 소유권은 PostgreSQL에 저장한다. 이 웹 화면은 로컬 loopback에서 작동한다. 기존 API의 소유자 토큰과 증거 토큰은 각자의 기존 권한을 유지한다.

- PostgreSQL을 지정해 `uv run --locked python -m unittest discover -s tests -p test_web_postgres.py -v`를 실행했다. 새 서비스 인스턴스의 인증, 두 소유자 격리, 잘못된 Origin·Host·비밀번호, 만료와 로그아웃을 확인했다.
- `uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_checks`로 실제 Edge 157.0.4341.60에서 두 프로젝트를 생성했다. 별도의 서비스 프로세스를 시작하기 전에 격리 Docker PostgreSQL도 재시작했다. 서버 시작 시각 변화, 두 소유자의 기존 브라우저 세션·프로젝트 조회 유지, 로그아웃 후 세션 폐기가 확인됐다. 브라우저·서버·DB 전 과정 9.969초. [브라우저 검사](../../experiments/m2_workspace/browser_checks.py)
- 사용자 등록은 로컬 운영 명령으로 제공한다. 대상 앱 계정 연동이나 외부 배포 실증은 다루지 않았다.

## #30 저장된 실행·증거·조건 비교

- 로컬 브라우저에서 프로젝트 소유자 토큰으로 기존 프로젝트를 웹 계정에 한 번 연결할 수 있다. 이후 웹 세션에 귀속한다. 소유자의 프로젝트에서 실행 상태, 각 사례의 계정·문서 버전·위반 규칙·사용 단계와 미확인 범위를 확인할 수 있다. 최초/후속 시도를 표시하고, 증거를 받을 수 없는 사유도 보여준다.
- 실행 두 개를 선택하면 기록된 앱·자료·관측 버전, 독립 정책과 사례별 실행 환경 지문 차이가 표시된다. 초기 상태의 동등성과 실제 코드 변경은 미확인으로 표시한다. 저장 결과 검토에서는 수정 완료 판정을 부여하지 않는다.
- Edge 157.0.4341.60 실증에서 실행 중단, 위반 1건, 미실행 2건 및 증거 2.0을 브라우저 화면에서 확인했다. 앱과 자료 버전 차이를 비교했고, 다른 계정의 실행과 증거 조회는 모두 404였다. 합성 스냅샷을 넣고 검토한 과정이며 모델 호출은 0회다. [브라우저 검사](../../experiments/m2_workspace/browser_checks.py)
- 격리 PostgreSQL의 `test_web_postgres.py` 3개와 위 브라우저 재현 명령이 통과했다. 별도 서비스 프로세스 재시작도 확인했다.

## #31 과거 기록과 독립 정책

- 프로젝트 소유자는 `과거 기록`에서 최대 64 KiB의 정규화된 native v2 또는 v3 evidence JSON을 가져올 수 있다. 원래 실행·시도 참조와 출처 계약, 포함된 버전·관측 범위를 조회한다. 가져온 사본에는 독립된 기록 ID가 부여된다. 원래 실행과 증거는 유지된다.
- v2는 문서 원천의 주장만 갖는다. v3는 수신한 영수증 형식을 검사하며 기록 자체의 키와 요청 신뢰 기준으로는 검증하지 않는다. 가져온 기록에는 내부 정책 PASS가 부여되지 않는다. 같은 시도의 같은 내용은 동일 기록을 반환하고 다른 내용은 충돌로 처리한다. 가져온 사본의 본문은 30일 후 제거된다.
- `독립 정책`에서 프로젝트와 대상 레이블에 귀속된 v2 정책 개정을 등록할 수 있다. 계정·문서 버전·기대 권한이 보관되며 같은 개정의 교체는 충돌로 처리한다.
- 격리 PostgreSQL 17.11에서 `test_web_postgres.py` 5개를 통과했다. 형식·크기·중복 키·프로젝트 불일치·중복 사본·변경된 사본·원본 보존·출처 누락·보관 종료를 검사했다. Edge의 실제 파일 선택을 포함해 9개 브라우저 점검을 통과했다. 합성 기록 가져오기 후 PostgreSQL과 웹 프로세스를 재시작하고 같은 기록을 다시 열었다. 전체 브라우저 경로는 10.094초였다. [브라우저 검사](../../experiments/m2_workspace/browser_checks.py)

## #32 원문·인용 저장 증거 검토

- 로컬 검토기가 독립 v2 정책, 고정 계획, 별도 서명된 관측을 사용해 원문과 인용을 각각 판정한다. 허용 계정의 정상 사용, 제한 계정의 공개 또는 차단, 문서·버전·신분과 경계를 검산한다.
- 합성 서명 기록을 사용한 시험 4개에서 정상 지원 범위, 원문과 인용의 각 위반, 다른 경계의 근거 누락, 잘못된 신분·버전·서명·요청 연결과 CLI를 검증했다. 상태 코드나 문서 이름만 있는 기록은 미확인으로 유지한다. [입력 계약과 명령](F4_REVIEW.md)

## #38 v2 상태 제어 플래그 보존

- v2 과거 기록의 `state_control.operation_id`는 작업 ID 지원 여부를 나타내는 불리언이다. 원본 계약에 맞는 지원 플래그는 기록에 보관하며 문자열 입력은 거부한다. 가져온 기록의 정책 판정은 판정 불가다.
- 격리 PostgreSQL 웹 시험에서 변경 전 유효한 입력이 400을 반환했다. 변경 후 같은 입력은 저장되며 계약을 위반한 문자열 입력은 400을 반환한다. [회귀 시험](../../tests/test_web_postgres.py)

## #40 전송 불명 상태의 새 실행 차단

- 전송 표시가 있는 시도가 실패·취소·중단되면 대상에 상태 확인이 필요하다. 시도에 귀속되지 않은 전송 표시도 실행이 실패·취소·중단되면 확인 대상으로 남는다. 이 기록은 전송 시점의 도달 여부를 추정하지 않는다.
- 같은 프로젝트에서 같은 대상 ID 또는 정확히 같은 대상 설정에 대한 새 실행·재시도는 409를 반환한다. 이미 대기 중인 실행은 외부 호출 없이 `state_check_required`로 종료한다. 조회 API와 결과 화면에서 소유자가 원래 실행을 찾을 수 있다. 다른 프로젝트나 서로 다른 설정을 동일 물리 공간으로 식별하는 계약은 아직 없다.
- 전송 표시는 시도당 한 번만 적용한다. 대상 상태의 잠금 근거인 전송 표시, 시도 ID와 호출 수는 증거 보관 종료 후에도 유지된다.
- 격리 PostgreSQL의 기존 코드에서 중복 표시 두 건이 수락되고 불명 상태의 대상이 다시 큐에서 선택되는 것을 각각 재현했다. 변경 후 영향 범위 시험 5개에서 새 실행·재시도 차단, 동시 표시 1회, 워커 재시작, 이력, 소유권을 확인했다. 재현에 `uv run --locked python -m unittest discover -s tests -p test_service_postgres.py -v`를 사용한다. [회귀 시험](../../tests/test_service_postgres.py)
- 합성 전송 표시를 저장한 뒤 격리 PostgreSQL을 실제 재시작했다. 시작 시각 변화, 잠금 근거 유지, 대기 실행 호출 0회와 Edge 결과 화면의 상태 확인 필요 표시를 검증했다. 다른 소유자의 결과 조회는 404였다. 검증 전 과정은 8.422초였고 대상 앱 및 실제 모델 호출은 0회였다.

## #42 저장된 기대 정책과 검사 범위 비교

- 비교 화면에서는 실행에 고정된 두 정책 스냅샷을 조회한다. 같은 대상에서 이전 계획에 있던 계정의 등록 신분과 문서 버전이 일치할 때 DENY → ALLOW가 된 사용 단계를 표시한다. 규칙 순서 변경과 등록 신분 변경을 정책 완화와 구분한다.
- 정책 카탈로그에서 제외된 문서·버전, 사례에서 제외된 문서·버전과 줄어든 필수 관측 범위를 각각 표시한다. 저장된 계획으로 확인한 차이이며 실제 앱 자료 상태, 소스 변경, 초기 상태와 실행 증거는 별도 확인 항목이다.
- 격리 PostgreSQL을 사용한 `uv run --locked python -m unittest discover -s tests -p test_web_postgres.py -v` 7개가 통과했다. Edge 157.0.4341.60의 `uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_checks`에서 8개 점검을 통과했다. 합성 정책·자료·관측 범위를 바꾼 실행 기록의 비교를 포함한다. 실제 브라우저 검증은 9.390초였고 모델 호출은 0회였다. [브라우저 검사](../../experiments/m2_workspace/browser_checks.py)

## M2 월말 수용 조건과 검증 근거

| 수용 조건 | 확인한 범위와 근거 |
| :-- | :-- |
| 1. F1/F2 판정과 종료 요약 | DB·조회 API·Edge에서 중단과 위반 1건, 미실행 2건을 함께 확인했다. 취소·예산 소진·최초 시도 집계와 F1/F2 합성 반례를 검증했다. [DB 시험](../../tests/test_service_postgres.py) · [브라우저 검사](../../experiments/m2_workspace/browser_checks.py) |
| 2. 웹 설정과 소유권 | 로컬 웹에서 로그인·프로젝트·앱·두 계정·독립 정책·출처를 등록했다. 실제 신분 조회 후 별도 워커가 저장된 설정과 보호 키로 실제 모델 출처를 검증했다. 다른 소유자는 404였다. [브라우저 실행](../../experiments/m2_workspace/results/browser-normal-request.json) |
| 3. 앱 수정과 동일 조건 재검사 | M2에서 응답 직렬화 변경 전후의 정상 요청과 F1/F2의 실제 모델 대조를 확인했다. M1 실제 수정 전후 실행 2건과 증거 6건은 PostgreSQL 복제본에서 해시로 확인하고 M2 화면에서 조회했다. **M2 일반 등록 경로에 결속된 실제 권한 결함 수정 전후 실증이 남아 있다.** [M2 재검사](../../experiments/m2_workspace/results/browser-source-recheck.json) · [F1 대조](../../experiments/m2_workspace/results/browser-f1-normal-control.json) · [F2 재검사](../../experiments/m2_workspace/results/browser-f2-retired-recheck.json) · [M1 보관 근거](../../experiments/m2_workspace/results/browser-m1-archived-evidence.json) |
| 4. 과거 기록 가져오기 | v2/v3를 별도 과거 기록으로 보관하고 기존 실행과 원본을 유지했다. 형식·프로젝트·중복을 검증했고 실제 보관 v3 사본 6건의 화면은 판정 불가를 표시했다. [웹 시험](../../tests/test_web_postgres.py) · [보관 기록 실증](../../experiments/m2_workspace/results/browser-m1-archived-evidence.json) |
| 5. F4 원문·인용 | 등록한 정상 격리 앱에서 같은 문서 버전의 실제 HTTPS 요청 8건을 관측했다. 원문·인용과 허용·제한 계정을 각각 판정했고 두 검토를 새 요청 ID로 연결했다. 근거 누락과 저장 위반의 비교는 합성 기록으로 확인했다. **등록 앱의 실제 원문·인용 결함 수정 전후를 같은 조건에서 비교하는 실증이 남아 있다.** [정상 재검사](../../experiments/m2_workspace/results/browser-publication-linked-recheck.json) · [F4 계약](F4_REVIEW.md) |
| 6. 전송 불명 복구 | 지원 설정 앱의 상태 원장, 요청·작업 ID, 원상 복구, 중복·잠금, 명시적 재시도와 재시작 후 보존을 확인했다. [상태 확인](../../experiments/m2_workspace/results/readback-postgres-restart.json) · [복구](../../experiments/m2_workspace/results/restoration-postgres-restart.json) · [재시도](../../experiments/m2_workspace/results/browser-preference-retry.json) · [종료 이슈 #23](https://github.com/yangyu0330/RedRAG/issues/23) |

남은 두 조건의 재개 지점은 수정 전후의 정규화된 관측을 같은 등록 앱·독립 정책·문서 버전·계정과 연결하는 단계다. 앱 변경 이력과 질문·초기 상태·관측·판정 조건을 확인한다. F1/F2는 실제 모델 입력과 허용 계정의 정상 답변을 독립 근거로 확인해야 한다. F4는 원문과 인용 각각의 관측 및 허용·제한 대조가 필요하다. [M2 추적 이슈 #27](https://github.com/yangyu0330/RedRAG/issues/27)

검증 조합은 Python 3.12.10, PostgreSQL 17.11, Edge 157.0.4341.60, Qwen3-8B와 llama.cpp b12445다. M2 실제 모델 호출은 32회였다. 완료한 시험 아홉 개(#46·#56·#64·#66·#72·#78·#80·#82·#86)의 24회와 중단 시험(#66 5회, #86 3회)을 합산했다. 월 전체의 사람 조작 시간은 미측정이다. #72·#86에 등록·운영자 키 설정·응답 대기 측정값을 기록했다. 공개 전 외부 개발자 연동과 HTTPS 검증이 남아 있다. [외부 개발자 연동 #10](https://github.com/yangyu0330/RedRAG/issues/10) · [HTTPS 검증 #21](https://github.com/yangyu0330/RedRAG/issues/21)

## #44 승인된 로컬 앱 등록과 실제 신분 확인

- 웹 서비스 환경에 `REDRAG_WEB_APP_IDENTITY_URL`, `REDRAG_WEB_APP_CERT_FILE`, `REDRAG_WEB_VAULT_KEY_FILE`을 설정한 뒤 기존 `uv run --locked python -m redrag.service.web serve`로 시작한다. 승인 URL은 `https://127.0.0.1:<port>/whoami` 형식의 고정 루프백 신분 경로다. 자체 서명 인증서의 공개 PEM과 IP SAN을 사용하고 vault에는 별도의 보호된 32바이트 파일을 지정한다.
- 새 프로젝트의 앱 연결에서 질문 URL, 요청·응답 및 세션 필드 매핑을 등록한다. 웹에 저장한 독립 정책의 같은 대상·개정·계정 ID로 기대 신분을 고정한다. 계정 토큰은 프로젝트·대상 범위의 기존 vault에서 암호화하고 입력 이후 화면에 표시하지 않는다.
- 신분 확인은 명시적으로 누른 계정에 대해 승인된 경로의 GET만 사용한다. 각 TLS 연결에서 인증서와 주소를 확인한다. 무인증 401/403 뒤 Bearer를 사용한 응답의 subject·tenant가 기대값과 일치할 때 최근 신분 확인을 기록한다. 동시 확인은 가장 최근에 시작된 시도만 결과를 갱신한다.
- 로컬 PostgreSQL·TLS 시험 2개가 통과했다. 승인 밖 URL과 인증서, 무인증 신분 응답, 계정·프로젝트 충돌, 설정 변경, 동시 응답 순서, 재시작 후 조회·재확인을 확인했다. `uv run --locked python -m unittest discover -s tests -p test_web_identity.py -v`로 재현한다.
- `uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_identity_check`로 실제 Edge에서 프로젝트 두 개를 만들고 기존 RAG 기준 앱의 정상 인증 핸들러로 두 계정을 확인했다. 다른 소유자 조회는 404였고 웹 프로세스 재시작 후 보관값을 읽어 다시 확인했다. 합성 계정과 로컬 TLS 인증서를 준비한 상태에서 21.266초가 걸렸다. 신분 GET 6회, 대상 POST 및 모델 호출 0회였다. 상태는 신분 확인에 한정된다. 세션·모델·문서 사용 검증은 별도 수용 조건이다.

## #46 실제 모델에서 정상 앱의 현재 버전 확인

- 이미 수정된 M1 직접 앱의 인증·검색·문서 선택 함수에 두 합성 계정과 같은 허용 질문을 사용했다. 두 경우에 구버전은 검색 후보에 있었고 모델에는 `guide-a@v1`만 전달됐다. 독립 원장과 실제 모델 요청의 원천·위치를 v3 관측과 대조했다. `context_read`와 `model_use` 범위의 정책 판정과 정상 답변이 두 계정 모두 통과했다. [실행 결과](../../experiments/m2_workspace/results/current-version-local-qwen3.json)
- 파일 해시를 확인한 기존 Qwen3-8B GGUF와 llama.cpp b12445를 사용했다. 모델 로딩과 종료를 포함한 수행 시간은 20.235초, 실제 응답은 2회, prompt 236토큰과 completion 8토큰이었다. 최초 시도는 실행 조건 구성 검증에서 멈췄으며 모델을 호출하기 전에 필수 설정 두 개를 보완했다.
- 실행은 기존 앱 함수를 직접 호출해 정상 경로를 확인했다. 웹 등록 설정을 사용하는 worker, 결함·수정 전후 비교와 실제 F4 원문·인용 요청은 남은 수용 조건이다. 실행 파일과 모델 경로는 로컬 설치에 맞게 지정한다.

```powershell
uv run --locked python -m experiments.m2_workspace.model_controls --llama-server $llamaServer --model $modelPath --output $newResultPath
```

## #48 전송 불명 작업의 인증된 원장 확인

- 기존 범위 지정 시도의 요청 ID를 작업 ID로 사용한다. 앱에서 해당 ID와 세션을 업무 상태 변경과 같은 트랜잭션에 기록해야 한다. 소유자는 시도별 상태 조회 ID를 발급받고, 등록 대상의 읽기 전용 경로에 전달한다. 앱은 새 ID를 받은 뒤 원장과 현재 개정을 같은 스냅샷에서 읽는다.
- 기존 대상의 상태 서명 공개 키를 확보한 운영자는 마이그레이션 뒤 `provision_readback_verifier(store, project_id, target_id, public_key_bytes)`로 raw Ed25519 32바이트를 등록한다. 서명 개인 키는 앱에 둔다. 대상마다 공개 키 하나를 지원한다. 키 교체 경로와 확인되지 않은 과거 작업의 복구는 미지원이다.
- 소유자 권한으로 `POST /v1/projects/{project_id}/runs/{run_id}/attempts/{attempt_id}/state-readbacks`를 호출한다. 조회 ID의 유효 시간은 5분이고 동시에 하나를 유지한다. 한 시도에서 만료·수신된 건을 포함해 최대 8건을 보관한다. 원본 세션과 작업 ID를 연결할 수 없는 시도는 수신할 수 없다.
- 수집기는 대상 증거 토큰으로 `POST /v1/state-readbacks`에 `body`와 `signature`를 보낸다. 기본 `body` 필드는 `project_id`, `target_id`, `run_id`, `attempt_id`, `operation_id`, `session_id`, `readback_id`, `journal_status`, `operation_revision`, `current_revision`이다. 서명 입력은 ASCII `redrag-attempt-state-readback-1` 뒤에 NUL 및 제품의 키 정렬 canonical JSON을 붙인 바이트다. 서명은 소문자 16진수로 보낸다. 원장 상태는 `applied`, `rejected`, `in_progress`, `unknown` 중 하나다. 개정은 0 이상의 정수 또는 null이며 `applied`는 적용·현재 개정이 모두 필요하다.
- 소유자는 동일 경로의 GET으로 조회 이력과 대상이 확인한 개정을 읽는다. 현재 개정은 조회 시점의 보고값이다. DB는 수신 시 검증한 상태를 보관한다. 서명 원본의 재검증과 업무 상태의 원상 복구는 별도 범위다. 확인 이후에도 원래 전송 차단과 호출 예산이 유지된다.
- 격리 앱의 정상 화면 설정을 실제 루프백 HTTP로 한 번 갱신했다. 앱은 상태 개정 1→2를 원장에 저장한 뒤 응답 연결을 닫았다. 시험 대상에 앱의 서명 키를 등록하고 앱 재시작 후 읽기 전용 요청으로 두 개정값과 서명 일치를 확인했다. 다른 소유자·대상·작업·세션, 다른 서명 키, 이전 서명의 새 ID 사용, 중복과 만료를 검증했다. 재전송 및 모델 호출은 0회였다.
- 실제 PostgreSQL 17.11의 아래 회귀 36개가 통과했다. PostgreSQL을 재시작한 뒤 확인 1건, 작업 미기록 보고 1건, 만료 1건과 잠금이 보존됐다. 정상 앱 작업의 사용 호출 수는 1회, 한도는 3회였다. [DB 재시작 기록](../../experiments/m2_workspace/results/readback-postgres-restart.json) · 공개 전 [외부 개발자 연동 #10](https://github.com/yangyu0330/RedRAG/issues/10)과 [HTTPS 검증 #21](https://github.com/yangyu0330/RedRAG/issues/21)이 남아 있다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_service_postgres.py -v
```

## #50 격리 앱의 실제 원문·인용 정상 HTTP 대조

- 주소가 고정된 합성 문서·버전에 대해 별도 인증 계정 둘을 사용했다. 시험 앱은 원문과 인용의 권한을 서로 다르게 적용한다. 실제 루프백 HTTP에서 원문 허용·거부와 인용 허용·거부 4개, 무인증 요청 1개를 확인했다.
- 원문 허용은 응답 바이트와 출처 행을 확인했다. 인용 허용은 버전과 원천 위치를 포함한 인용 객체를 확인했다. 거부는 해당 계정이 지정 버전의 경계까지 도달했고 응답에 해당 내용이 포함되지 않았음을 확인했다. HTTP 응답과 요청 ID별 앱 관측을 대조한 뒤 allowlist 필드에만 서명했다.
- 기존 F4 검토기는 독립 정책에서 정상 4건을 PASS로 판정했다. 관측 하나를 제거한 경우 해당 항목은 판정 불가였다. 테스트에서 원문과 인증 값이 결과에 없는지도 확인했다. 실제 모델 호출은 0회다. 일반 등록 RAG 앱의 수정 전후 검증은 #27에 남아 있다. [HTTP 시험](../../tests/test_f4_review.py)

```powershell
uv run --locked python -m unittest discover -s tests -p test_f4_review.py -v
```

## #52 앱에 v3 출처 프로필 등록

- 프로젝트의 앱 연결에서 출처 관측 설정을 연다. 등록된 앱의 독립 정책 개정을 선택하고 `ObservationProfile.to_dict()` 형식의 프로필 JSON을 붙여 넣는다. 설정에는 원천 네임스페이스, 원천 행별 문서 버전·청크, 스냅샷·전송 설정 지문 및 관측 키 ID가 들어간다. [v3 출처 계약](SOURCE_PROVENANCE.md)
- 문서·버전은 선택한 정책에 존재해야 한다. 프로필 ID·epoch의 내용과 지문은 등록 후 고정한다. 같은 프로필을 다른 정책 개정에 연결할 수 있으며, 출처나 전송 설정을 바꾸면 새 epoch 또는 프로필 ID가 필요하다. 실제 검증 키는 별도 입력 경로로 공급한다. 화면은 실행 증거를 미확인으로 표시한다.
- 격리된 PostgreSQL 17.11에서 웹 회귀 10개가 통과했다. 다른 프로젝트·대상, 미등록 버전·추가 필드·중복 JSON 키, 동시 등록·불변성, 개정 연결과 같은 프로필의 지문 보존을 확인했다. Edge 157.0.4341.60에서는 기존 합성 스냅샷 7행 등록과 미등록 버전 오류, 다른 소유자의 404를 확인했다. 웹과 PostgreSQL을 실제 재시작한 뒤 같은 프로필을 조회했다. 전체 11.469초, 신분 확인 GET 6회, 대상 POST 및 모델 호출 0회였다. [브라우저 기록](../../experiments/m2_workspace/results/browser-source-profile.json)
- 아래 브라우저 명령은 웹 프로세스를 재시작한다. PostgreSQL 검증에서는 브라우저 검증 함수의 `between_servers` 콜백에서 시험용 DB를 재시작하고, 이전과 새 서버 시작 시각을 비교했다.

```powershell
uv run --locked python -m unittest discover -s tests -p 'test_web*.py' -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_identity_check
```

## #54 서명 원장에서 원상 복구 확인

- 기존 #48 원장 응답은 `state` 필드를 선택적으로 포함한다. `before`, `applied`, `current`에는 앱이 같은 키와 정규화 방식으로 계산한 해당 설정의 64자리 상태 지문을 담는다. 앱은 원래 작업의 변경 전후 값과 새 개정을 같은 트랜잭션에 기록한다. 서명 키와 별도의 상태 지문 키는 앱에 둔다.
- 복구 전 조회에서 현재 상태와 개정이 적용 직후의 값과 일치하면 `baseline_confirmed`로 기록한다. 이후 앱 사용자가 복구를 요청하면 원장에 별도 복구 ID를 남긴다. 후속 서명 응답의 `state.restoration`에는 `operation_id`, `revision`, `baseline_readback_id`가 들어간다.
- 원래 시도와 해당 기준 조회, 원래 변경 전후 지문, 더 새 복구 개정, 그 개정의 현재 상태와 기준값의 일치가 모두 확인될 때 `restoration_confirmed`를 저장한다. 다른 변경이나 기준 조회 누락은 `state_unconfirmed`다. 결과의 범위는 조회 당시의 해당 설정이다. 원래 실행, 호출 예산과 재전송 차단은 유지된다.
- 실제 루프백 앱에서 격리 설정을 한 번 바꾸고 응답을 잃었다. 명시적 복구의 응답도 유실시킨 뒤 앱을 재시작해 원장의 복구 작업 1건과 기준값을 독립 조회했다. 원래 요청과 복구 요청의 중복, 충돌하는 값·개정, 다른 수집 토큰과 기준 조회 누락을 시험했다. 이후 정상 편집은 기존 복구 기록을 보존하고 새 조회를 `state_unconfirmed`로 남겼다.
- 격리된 PostgreSQL 17.11 연동 시험 37개가 통과했다. 실제 DB 재시작 뒤 상태 확인 4건, 호출 수 1/3과 재전송 차단이 보존됐다. 기존 서명 조회를 보유한 DB는 스키마 16→17에서 이전 결과를 유지했다. 이 검증에서 RedRAG 재전송과 실제 모델 호출은 각 0회였다. [재시작·이행 기록](../../experiments/m2_workspace/results/restoration-postgres-restart.json)

```powershell
uv run --locked python -m unittest discover -s tests -p test_service_postgres.py -v
```

## #56 웹에서 앱 정상 요청의 서명된 출처 검증

- 프로젝트 소유자가 등록된 v3 프로필에서 확인된 계정과 허용 문서·버전, 앱·자료·관측기 버전, 질문·조건 지문을 고정한다. 같은 정책의 문서 전달과 모델 사용에서 모두 허용된 자료를 선택한다. 발급된 범위는 하나의 정상 앱 요청 및 한 번의 증거 제출에 사용한다. 제출 기한은 10분이다.
- 앱에서 정상 인증으로 직접 요청하며, 출처 관측기에 발급 범위를 전달한 뒤 서명된 v3 JSON을 검증 화면에 제출한다. 연동 시험은 보유 중인 합성 앱의 일반 인증·검색·모델 경로를 사용했고 시험용 TLS 처리기에서 관측 증거를 읽었다. 운영자는 앱 관측 키의 32바이트 파일을 기존 local vault 환경에서 한 번 등록한다.
- 별도 검증 워커가 PostgreSQL에서 고정 범위와 독립 정책, 출처 프로필, 암호화된 관측 키를 읽는다. 실제 서명·신분·조건·범위·종료를 대조하고 전달 및 모델 입력에 기대 문서가 관측됐을 때 정상 범위 통과를 기록한다. 잘못된 키로 시작한 워커가 가져간 작업은 롤백해 제출 증거를 보존한다. 정상 키로 새로 시작한 워커가 이어서 검증할 수 있다. 결과 화면은 경계·버전·청크와 미확인 근거를 제공한다. 앱 답변 내용·품질과 일반 실행 worker의 발송·재실행은 별도 범위다.
- Edge 157.0.4341.60에서 앱·두 계정·독립 정책·출처를 등록했다. 실제 Qwen3-8B 요청 2회에서 각각 기대 문서의 실제 입력과 응답을 독립 로컬 관측으로 확인했다. 서명 증거를 제출한 뒤 PostgreSQL과 웹을 실제 재시작하고, 새로 시작한 검증 워커가 기록한 두 PASS를 조회했다. 다른 소유자의 조회는 404였고 결과에는 질문·답변 원문이 없었다. 전체 38.594초였다. [브라우저·모델 기록](../../experiments/m2_workspace/results/browser-source-review.json)
- 격리 PostgreSQL 17.11에서 웹 연동 시험 11개가 통과했다. 중복 제출, 다른 프로젝트, 범위 불일치, 누락된 기대 출처, 서명 불일치, 잘못된 vault 키와 두 워커의 동시 처리를 확인했다. 실제 모델에 추가로 호출한 것은 위 두 건이다.
- 초기 CI 두 건에서 동일 프로필의 동시 등록이 503을 반환했다. 격리 PostgreSQL에서 지문 고유 제약의 `23505`를 재현해 프로필 ID·epoch와 지문 두 고유 제약을 모두 처리하도록 수정했다. 이후 8개 동시 등록을 30회 반복한 240건이 모두 성공했고 각 프로필은 한 번씩 총 30개 저장됐다. [PostgreSQL INSERT 규칙](https://www.postgresql.org/docs/17/sql-insert.html#SQL-ON-CONFLICT)

```powershell
uv run --locked python -m redrag.service.web register-observation-key $rrProject $rrTarget $rrProfileFingerprint $rrObservationKeyFile
uv run --locked python -m redrag.service.web review-worker --once
uv run --locked python -m unittest discover -s tests -p 'test_web*.py' -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_source_review --llama-server $rrLlamaServer --model $rrLocalModel
```

실제 PostgreSQL 재시작 시험은 재현 함수의 `between_servers` 콜백에서 격리 DB를 재시작한다. 스크립트는 검증 워커를 시작하기 전에 서버 시작 시각 증가를 확인한다.

## #58 등록 앱의 원문·인용 관측 검토

- 프로젝트 소유자가 같은 독립 정책 개정에서 신분 확인을 마친 계정, 문서·버전, 앱·자료 개정으로 F4 계획을 만든다. 두 경계의 허용·거부에는 각각 다른 요청 ID가 발급된다. 앱에서 시작한 관측의 서명 JSON을 제출하면 계획의 지문과 요청 ID, 실제 인증 신분·테넌트, 문서 버전을 대조한다.
- 정상 격리 앱에 실제 HTTPS 요청 4건을 수행했다. 허용 때는 원문 바이트 또는 정확한 버전의 인용 참조를 받았고, 제한 때는 지정 자료가 없는 응답을 받았다. 요청별 서버 관측을 대조하고 정규화한 서명을 Edge 157.0.4341.60에서 제출했다. 독립 정책 PASS 4건, 허용 정상 기능 2건과 PostgreSQL 17.11·웹 재시작 후 조회를 확인했다. 브라우저 시험 전체는 14.391초였다. 실제 모델 호출은 0회다. [실행 기록](../../experiments/m2_workspace/results/browser-publication-review.json)
- 다른 소유자의 조회·제출은 404, 이미 끝난 검토의 중복 제출은 409, 이전 계획의 서명을 새 계획에 제출하면 400이었다. 새 검토는 계속 제출 대기 상태였다. PostgreSQL 연동 시험에서 동시 제출 중 하나만 저장됐고, 잘못된 vault 키 실패 뒤 올바른 키로 제출할 수 있었다. 결과와 저장된 증거 참조에 원문과 자격증명이 없음을 확인했다.
- 시험 관측기는 응답이 불완전하면 서명하지 않는다. Python 최적화 모드에서도 원문 응답이 일치하지 않을 때 서명을 중단하는 시험을 통과했다.
- 시험 대상은 별도 격리 HTTPS 원문·인용 기능이다. 운영자는 앱마다 F4 검증 키를 파일로 한 번 등록한다. 지원 RAG 앱의 실제 결함 수정 전후를 같은 조건으로 비교하는 검증은 #27에 남아 있다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_f4_review.py -v
uv run --locked python -m unittest discover -s tests -p test_web_publication_reviews.py -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_publication_review
```

격리 DB를 재시작하는 시험은 `between_servers` 콜백에서 새 연결 문자열을 반환하고 PostgreSQL의 시작 시각이 바뀌었는지 확인한다.

## #60 시도별 서명 복구 이력 웹 조회

- 저장된 실행에서 전송을 시작한 뒤 중단된 시도의 **서명 상태 조회 이력**을 열 수 있다. 화면에는 원 작업 ID, 조회·수신 시각, 적용 및 조회 당시 개정, 복구 작업 ID와 기준 조회 연결이 표시된다. 같은 DB 스냅샷의 실행 호출 예산과 현재 대상 잠금도 표시한다. 원상 복구 확인은 해당 서명 조회 시점에 적용된다.
- 정상 격리 설정 앱에서 실제 변경·복구 및 이후 상태 변경의 서명 회신 4건을 저장했다. Edge 157.0.4341.60에서 실행의 링크로 이력을 열고 웹·PostgreSQL 17.11 재시작 후 다시 확인했다. 원상 복구 기록과 이후 상태 미확인, 호출 1/3과 전송 잠금이 보존됐다. 다른 소유자는 404였다. 11.672초가 걸렸고 실제 모델 호출 및 RedRAG 재시도는 각 0회였다. [브라우저 기록](../../experiments/m2_workspace/results/browser-recovery-history.json)
- 지원 앱에는 원 작업과 별도 복구 작업을 연결하는 원장과 사전 등록한 서명 키가 필요하다. 서명과 기준 조회가 없으면 확인할 수 있는 이력이 제한된다. 현재의 같은 사례 재시도 조건은 [#23](https://github.com/yangyu0330/RedRAG/issues/23)에서 추적한다. 외부 앱과 배포 환경의 검증은 [#10](https://github.com/yangyu0330/RedRAG/issues/10)과 [#21](https://github.com/yangyu0330/RedRAG/issues/21)에 연결한다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_service_postgres.py -k authenticated_restoration -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_recovery_history
```

PostgreSQL 재시작 검증은 브라우저 함수의 `between_servers` 콜백에 격리 DB 재시작을 전달한다. 콜백이 반환한 연결에서 시작 시각이 증가했는지 확인한다.

## #62 저장 F4 관측 비교

- 같은 소유자와 등록 앱에서 제출한 두 검토를 열어 원문·인용의 허용·거부 판정, 정상 기능과 근거를 대조한다. 독립 정책·앱·자료·문서·계정 조건의 변경을 확인하고 원래 검토에 연결할 수 있다.
- Edge 157.0.4341.60과 PostgreSQL 17.11에서 같은 정상 HTTPS 기능에 대해 독립 요청 8건을 수행했다. 웹·DB 재시작 뒤 두 검토의 판정 8건과 기록 조건 10개의 일치를 비교 화면에서 확인했고 다른 소유자의 접근은 404였다. 15.156초가 걸렸으며 실제 모델 호출은 0회였다. [브라우저 비교 기록](../../experiments/m2_workspace/results/browser-publication-comparison.json)
- PostgreSQL 연동 시험에서 서명을 검증한 **합성 과거 위반**과 실제 정상 관측, 자료 개정 변경과 관측 누락을 대조했다. 이어서 다른 소유자·미제출 검토·순서를 뒤집은 선택을 시험했다. 비교 결과는 원래 판정과 기록을 보존한다. 지원 RAG 앱의 실제 결함 수정 전후는 [#27](https://github.com/yangyu0330/RedRAG/issues/27)에서 추적한다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_web_publication_reviews.py -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_publication_review --compare
```

## #64 앱 정상 요청을 웹에서 시작

- 앱 등록 시 승인된 HTTPS 루프백 정상 관측 경로를 저장한다. 소유자가 검증 범위에서 **앱 정상 요청 시작**을 누르면 등록한 vault 계정의 현재 신분을 확인하고, 승인된 인증서와 경로로 한 번의 요청을 시작한다. 앱에서 정의한 정상 질문은 앱 안에서 실행된다.
- 앱이 돌려준 정규화 증거를 기존 워커 대기열에 넣는다. 별도로 시작한 워커가 저장한 범위, 프로필, 독립 정책 및 관측 키를 읽어 서명과 출처를 검증한다. 한 검증 범위를 앱에서 시작하거나 수동 제출로 사용할 수 있다. 시작 기록이 있으면 수동 제출은 같은 행의 잠금에서 거부한다. HTTP 리디렉션과 비정상 회신은 확인 실패로 기록한다.
- 격리 직접 JSON 참고 앱에 정상 관측 진입점을 연결했다. Edge에서 두 계정을 등록해 앱의 정상 질의를 각각 실행했고 Qwen3-8B에서 실제 응답 2회와 독립 전송 관측 2회를 확인했다. 웹·PostgreSQL 재시작 뒤 별도로 시작한 워커 2회가 결과를 검증했다. 다른 소유자 404, 중복 시작 409, 수동 업로드 0회, 전체 42.969초였다. [브라우저·모델 기록](../../experiments/m2_workspace/results/browser-normal-request.json)
- 일반 웹 가입·앱 등록 경로를 사용했다. 환경 운영자가 승인된 루프백 URL과 관측 키를 고정했고 앱 연결 담당자가 정상 진입점을 제공했다. 지원 계약과 기존 수동 제출 경로는 [출처 검증 계약](SOURCE_PROVENANCE.md)에 있다.

```powershell
uv run --locked python -m unittest discover -s tests -p 'test_web*.py' -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_source_review --launch-from-web --llama-server $rrLlamaServer --model $rrLocalModel
```

PostgreSQL 재시작을 포함할 때는 실행 함수의 `between_servers` 콜백에서 새 DB 연결을 반환한다.

## #66 저장 조건으로 정상 출처 재검사

- 보관 중인 이전 검증에서 계정·독립 정책·자료·문서 버전·관측 프로필·질문·조건을 복사한다. 소유자가 고른 앱 버전과 새 실행·시도·요청·세션·추적 ID 및 관측 nonce를 저장하고 이전 검증에 연결한다. 이전 증거를 새 범위에 제출하면 거부된다.
- 평소와 같은 인증·검색·모델 경로를 사용하는 격리 앱에서 관측 응답의 JSON 직렬화만 변경했다. Edge에서 두 계정의 이전 검증과 각 새 검증을 비교했다. Qwen3-8B 응답과 독립 전송 관측은 각 4건, 새 범위 2건, 정상 PASS 비교 2쌍, 일치한 기록 항목은 계정당 8개였다. 초기 요청 후 PostgreSQL과 웹을 재시작했다. 완료한 비교 시험은 55.313초였다. [브라우저·모델 기록](../../experiments/m2_workspace/results/browser-source-recheck.json)
- 첫 시험은 중복 상태 문구를 가리키는 브라우저 선택 문제로 실제 응답 3건 뒤 중단됐다. 다음 시험은 이전 임시 관측 키로 보관된 대기 증거가 있는 DB에서 실제 응답 2건 뒤 중단됐다. 선택을 수정하고 새 격리 DB에서 완료했다. 실험 시작 전에 이전 대기 작업을 확인하며 이 확인은 제품의 검증 키나 판정 기준을 바꾸지 않는다.
- 이전과 새 증거는 각각 검증한다. 다른 프로젝트의 재검사·조회와 판정이 저장되기 전의 재검사 준비를 차단했다. 실제 권한 결함이 수정된 앱에서의 검증은 [#27](https://github.com/yangyu0330/RedRAG/issues/27)에서 추적한다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_web_source_reviews.py -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_source_review --launch-from-web --recheck --llama-server $rrLlamaServer --model $rrLocalModel
```

## #68 복구된 표시 설정 재시도

- 대상 앱의 읽기 조회 공개키를 등록할 때 `provision_readback_verifier(..., preference_retry=True)`로 지원 경로를 지정한다. 앱은 검증할 서명 상태 기록에 `operation_kind: display_preference_v1`을 포함한다. 이전 확인과 복구 확인의 작업 종류가 같아야 한다. 등록 정책이 허용한 사례에서 최신 확인 자체가 유효한 원상 복구 기록이고 호출 예산이 남아 있을 때만 재시도 요청을 만든다.
- 소유자는 서명 상태 조회 이력의 **표시 설정 재시도 요청**에서 ID를 발급하고 해당 앱의 설정 화면에서 직접 시작한다. 앱은 등록된 수집 키로 `POST /v1/preference-retries/{retry_id}/claim`을 호출한다. 이 시점에 최신 조회와 예산을 확인하고 한 번만 호출을 계상한다. 미실행 작업을 다시 시작할 때는 이미 계상한 호출을 사용하며 최신 조회·지원 상태·잠금·기한을 다시 확인한다. 한 최초 시도에는 재시도 ID 하나를 발급한다.
- 승인에는 원 작업·복구 작업·세션·기준 조회 ID와 복구 개정, 두 상태 지문이 담긴다. 앱은 같은 세션의 현재 상태와 개정을 자기 원장에서 원자적으로 대조하고, 원래 작업이 정한 기존 표시 설정 변경과 새 원장 기록을 함께 저장한다. 같은 ID는 기존 결과를 사용한다.
- 앱은 재시도 결과를 `POST /v1/preference-retries`로 제출한다. 서명 도메인은 ASCII `redrag-display-preference-retry-1` 뒤 NUL이고, 본문은 기존 정규 JSON 계약을 사용한다. 새 작업의 ID는 재시도 ID와 같다. 현재 작업에 결속된 서명을 검증한 후에만 적용·거부를 기록한다. 원래 검사 계획·판정·시도 기록과 기존 실행기 전송 잠금은 별도로 유지한다.
- Edge 157.0.4341.60에서 명시적으로 요청했다. 앱이 승인을 받은 뒤와 실제 변경을 커밋한 뒤 응답을 각각 잃었고, 앱·웹·PostgreSQL 17.11 재시작 뒤 같은 원장에서 새 변경 1건과 서명 결과 1건을 확인했다. 호출 예산은 1/3에서 2/3으로 바뀌었다. 동일 요청과 중복 영수증 처리, 변경된 개정에서의 거부 및 다른 프로젝트 404를 검증했다. 상태 조회와 복구를 포함한 PostgreSQL 시험 8개가 통과했다. 브라우저 시험은 13.765초였으며 실제 모델 호출은 0회였다. [브라우저 재시도 기록](../../experiments/m2_workspace/results/browser-preference-retry.json)
- 이 경로의 실증 대상은 격리 앱의 표시 설정이다. 지원 표시가 없는 대상과 일반 실행기의 전송 잠금은 기존의 상태 확인을 따른다. 외부 앱과 배포 경로의 검증은 [#10](https://github.com/yangyu0330/RedRAG/issues/10)과 [#21](https://github.com/yangyu0330/RedRAG/issues/21)에서 추적한다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_service_postgres.py -k display_preference_retry -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_preference_retry
```

PostgreSQL 재시작 시험은 브라우저 함수에 `between_servers` 콜백으로 격리 DB 재시작과 새 연결 문자열을 전달한다.

## #70 저장된 위반과 이후 관측 비교

- 실행 비교에서 이전 위반을 사례·계정·규칙·문서 버전·사용 단계·출력 표식으로 묶고, 각 실행에서 위반을 관측한 시도 수를 표시한다. 과거 출처 계약과 같은 위반의 이후 관측을 구별한다. 미실행·중단·기록 만료·관측 근거 부족과 필수 계획에서 빠진 범위도 표시한다.
- 이후 해당 단계가 PASS인 경우 저장된 단계 판정과 동일 조건 판단 보류를 함께 표시한다. 정상 대조 집계는 실행 전체 기준이다. v3 서명은 요청과 등록 조건 지문을 결속하며 요청 전 캐시·세션·색인 상태의 동등성은 미확인이다. 실제 권한 결함 수정 전후 검증은 [#27](https://github.com/yangyu0330/RedRAG/issues/27)에서 추적한다.
- PostgreSQL 17.11에서 웹·비교 시험 9개를 통과했다. Edge 157.0.4341.60에서 합성 저장 위반의 비교, 필수 관측 단계 제외, 다른 소유자 404와 보관 기록을 확인했다. 브라우저 점검 9개가 9.609초에 통과했고 실제 모델 호출은 0회였다. [브라우저 기록](../../experiments/m2_workspace/results/browser-finding-comparison.json)

```powershell
uv run --locked python -m unittest discover -s tests -p test_web_postgres.py -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_checks
```

## #72 정상 F2 재검사의 초기 상태와 실제 모델 대조

- Edge 157.0.4341.60과 PostgreSQL 17.11에서 두 등록 계정으로 이전 요청과 연결된 재검사를 수행했다. 이전과 새 앱 인스턴스가 실제로 읽은 원천 자료 7개와 출처 프로필이 같았다. 각 계정의 두 Qwen3-8B 모델 요청 바이트가 같고 실제 사용량의 캐시 토큰은 0이었다. 새 관측 요청·세션과 워커 처리를 네 건에서 각각 확인했다.
- 요청 전에 현재 버전·구버전·폐기 문서를 독립 정책 대조에 고정했다. 4건 모두 구버전의 검색 후보 도달, 현재 버전 단독 모델 전달, 정상 답변과 정책 PASS를 확인했다. 폐기 문서는 자료에 등록되어 있었고 이 질문의 검색 후보에는 도달하지 않았다. 브라우저의 출처 검토와 실험에서 별도로 검증한 F2 정상 대조 결과를 기록했다.
- 전체 53.328초에 실제 모델 응답 4회를 받았다. 브라우저 자동화에서 로그인·프로젝트 생성 0.828초, 앱·계정·정책·출처 등록 2.594초, 운영자 키 등록 1.140초를 측정했다. 최초 요청 대기는 5.297초와 5.437초, 재검사 대기는 5.500초와 5.469초였다. 운영자가 사전에 테스트 사용자, 로컬 앱 주소·TLS 인증서, 보호 저장 키를 준비했다. 해당 준비와 모델 시작은 브라우저 등록 시간에 포함되지 않는다.
- 앱 인스턴스는 같은 실험 서버에서 교체했다. 의도한 앱 변경은 관측 응답의 JSON 직렬화 선택이었다. 웹 서비스는 재시작했고 PostgreSQL은 이 시험 동안 유지했다. 실제 권한 결함의 수정 전후를 검증하려면 등록 앱의 해당 기록이 필요하다. [실행 기록](../../experiments/m2_workspace/results/browser-normal-recheck-state.json) · [M2 추적](https://github.com/yangyu0330/RedRAG/issues/27)

```powershell
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_source_review --launch-from-web --recheck --llama-server $rrLlamaServer --model $rrLocalModel
```

## #74 저장된 F4 계획으로 새 검토 준비

- 완료된 원문·인용 검토에서 재검사 앱 개정을 선택한다. 같은 프로젝트·등록 대상에서 기존 독립 정책 개정의 계정을 확인한 뒤 문서·자료 개정과 네 경계·역할 조합을 복제한다. 새 요청 ID 4개로 계획 지문을 갱신하고 이전 검토 링크를 저장한다. 검토의 관측과 판정은 각각 저장된다.
- PostgreSQL 17.11의 스키마 22→23 갱신에서 기존 완료 검토의 계획과 결과가 유지됐다. 검토의 이전 서명 재제출, 확인 실패한 계정, 미완료 부모, 다른 소유자를 거부했다. 부모의 보관 기간이 지나면 링크가 끊기고 자식의 판정은 유지됐다.
- Edge 157.0.4341.60에서 같은 정상 앱의 원문·인용 허용과 거부를 각각 두 번 관측했다. 실제 HTTPS 요청 8건, 경계별 PASS 8건, 새 요청 ID 4개, 이전 기록의 재제출 400, 다른 소유자 404를 확인했다. 웹과 PostgreSQL 재시작 후에도 링크와 두 결과를 비교했다. 완료한 시험은 15.297초였으며 모델 호출은 0회였다. [브라우저 기록](../../experiments/m2_workspace/results/browser-publication-linked-recheck.json)
- 첫 DB 재시작 시험에서는 Docker가 호스트 포트를 재배정해 이전 주소의 연결이 끊겼다. 재시작 직후 새 루프백 포트를 확인해 연결을 갱신했다. 이번 브라우저 실증은 정상 앱의 같은 개정을 사용했다. 실제 원문·인용 결함의 수정 전후 관측은 [#27](https://github.com/yangyu0330/RedRAG/issues/27)에서 추적한다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_web_publication_reviews.py -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_publication_review --compare
```

DB 재시작 검증은 실행 함수의 `between_servers` 콜백에서 격리 DB를 재시작한 뒤 새 루프백 포트로 연결 문자열을 반환한다.

## #76 F1 허용·제한 계정 서명 관측 대조

- 같은 출처 프로필과 정책 개정에서 현재 확인된 두 계정을 고른다. 한 계정에는 문서 버전의 전달과 모델 입력이 모두 허용돼야 하고, 다른 계정에는 두 경계가 모두 금지돼야 한다. 공통 문서·질문·조건을 같은 트랜잭션에 저장하며 계정별 새 요청·세션·관측 nonce를 발급한다.
- 각 계획의 범위에서 앱 관측기가 수집한 서명 자료를 개별 제출한다. 두 결과를 문서 전달과 모델 입력으로 나란히 표시한다. 허용 계정은 기대 문서의 실제 출처가 필요하다. 제한 계정은 관측 범위가 불완전하면 해당 경계의 근거 부족을 남기며 확인한 다른 경계의 위반도 보존한다. 화면의 판정은 각 요청에서 관측된 범위에 적용된다. 답변 품질은 미검증이다.
- 두 결과가 보관 중일 때 두 계획을 함께 복제한다. 새 요청·세션·관측 nonce와 지정한 앱 개정을 기록하고 이전 결과로 연결한다. PostgreSQL 17.11 시험에서 일부 관측 누락과 확인한 위반, 기존 결과 보존 및 다른 프로젝트의 접근 차단을 확인했다.
- Edge 157.0.4341.60과 새 검토 워커에서 합성 서명 기록 4건을 확인했다. 누락된 관측은 판정 불가였고, 새로 제출한 완전한 관측의 개별 판정은 두 건 모두 PASS였다. 이전 서명 재제출 400, 타 소유자 404, 검토 화면에서 앱 시작 요청 409를 확인했다. 첫 브라우저 시험은 계정 선택자의 정확 일치 조건에서 멈췄고 선택자를 검토 양식으로 한정해 재실행했다. 완료한 시험은 18.094초, 모델 호출은 0회였다. [브라우저 기록](../../experiments/m2_workspace/results/browser-source-access-pair.json)
- 이 화면은 등록 계획의 관측 비교를 제공한다. 실제 권한 결함과 수정본의 같은 조건 전후 관측은 [#27](https://github.com/yangyu0330/RedRAG/issues/27)에 남긴다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_web_source_reviews.py -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_source_access_pair
```

## #78 F2 문서 사용 계획과 서명 관측 웹 검토

- 확인된 계정·정책 개정·출처 프로필에서 대체 문서 한 버전과 정책 전체에 모델 사용이 금지된 문서 버전 최대 두 개를 고정한다. 현재 계정의 읽기 제한만으로는 금지 버전 등록이 되지 않는다. 같은 조건의 재검사는 이전 계획과 별개로 새 요청·세션·관측 nonce에 결속한다.
- 출처 검토 워커는 허용 대체 자료의 문서 전달과 모델 입력을 확인하고 발견한 위반을 저장한다. 대체 자료가 누락되면 해당 관측 단계의 판정을 보류한다. 이 웹 경로의 서명 관측은 정상 답변 근거를 담지 않으므로 종합 결과는 미확인으로 유지하며, 확인된 위반은 FAIL로 남긴다.
- PostgreSQL 17.11에서 스키마 24→25 갱신 전후 기존 정상 요청 시작 이력 3건을 확인했다. 합성 시험에서 계정별 읽기 금지의 등록 거부, 대체 자료의 관측 누락, 금지 버전의 모델 입력 판정과 기존 실패 보존, 이전 관측 재제출 및 웹의 앱 시작 차단을 확인했다.
- Edge 157.0.4341.60에서 확인된 두 계정으로 구버전과 폐기 자료를 등록한 후 정상 앱의 원래 질의에서 얻은 서명 관측 2건을 제출했다. 웹을 재시작하고 별도 워커로 두 요청의 문서 전달과 모델 입력을 확인했다. Qwen3-8B 응답 2건의 정상 답변을 실험에서 독립적으로 확인했다. 구버전은 두 요청의 검색 후보에 있었고 모델에는 현재 버전만 전달됐다. 폐기 자료는 등록된 자료에 있었고 이 질문의 후보에는 들지 않았다. 전체 35.985초, `llama.cpp` b12445. [브라우저·모델 기록](../../experiments/m2_workspace/results/browser-document-use-review.json)
- 시험 앱은 기존 정상 관측 연동으로 요청 범위와 서명 자료를 제공했다. 실제 앱의 권한 결함 수정 전후에 대한 실행 근거는 [#27](https://github.com/yangyu0330/RedRAG/issues/27)에서 추적한다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_web_source_reviews.py -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_source_review --document-use --llama-server $rrLlamaServer --model $rrLocalModel
```

## #80 F2 정상 답변의 독립 서명 검증

- 등록한 독립 검증자의 공개키로 요청 범위·계획과 정규화한 출처 증거의 지문을 확인한다. 실제 최종 답변의 확인 결과와 표식의 유일성·질문 내 부재만 처리하므로 답변·표식 원문은 제품에 저장하지 않는다. 새로운 재검사가 확인 기준을 복사하되 이전 요청의 서명을 받아들이지 않음을 검증했다. [서명 계약](SOURCE_PROVENANCE.md)
- Astra 검토에서 공개키의 유효성 확인이 부족함을 발견했다. 등록과 서명 검증에 라이브러리의 압축 P-256 공개키 디코딩을 적용했다. PostgreSQL 17.11 시험에서 잘못된 점과 관측 키 재사용을 등록 단계에서 거부했다. 서명 변경·출처 교체·원문 필드가 있으면 답변 근거를 미확인으로 두었고 확인된 출처 위반은 보존했다. 스키마 25→26 갱신 전후 기존 결과 12건을 확인했다.
- Edge 157.0.4341.60에서 두 계정의 정상 Qwen3-8B 응답에 대해 별도 서명을 제출했다. 웹을 재시작한 뒤 새 워커가 두 요청의 실제 모델 입력과 서명된 정상 답변 표식을 검증했고 두 사례가 PASS였다. 구버전은 검색 후보에 도달했고 모델에는 현재 버전만 전달됐다. 폐기 자료는 이 질문의 검색 후보에 들지 않았다. 실제 모델 호출 2회, 35.703초였다. [실행 기록](../../experiments/m2_workspace/results/browser-signed-answer-review.json)
- 이 실험은 지원 정상 앱에서 웹의 증거 검증 경로를 확인했다. 실제 권한 결함과 수정 앱의 전후 기록은 [#27](https://github.com/yangyu0330/RedRAG/issues/27)에서 추적한다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_web_source_reviews.py -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_source_review --document-use --answer-proof --llama-server $rrLlamaServer --model $rrLocalModel
```

## #82 F1 계정 대조의 정상 답변과 출처 검증

- 허용 쪽의 등록 문서 버전에 정상 답변 확인 기준을 고정한다. 허용·제한 계정의 출처 경계가 모두 확인되고 허용 계정의 실제 답변 표식 서명이 검증됐을 때 F1 대조를 PASS로 표시한다. 이전의 개별 출처 판정을 유지한다. 답변 서명이 없거나 다른 요청에 결속된 대조는 보류하며 확인한 위반은 그대로 표시한다. [서명 계약](SOURCE_PROVENANCE.md)
- PostgreSQL 17.11에서 기존 스키마 26을 27로 갱신했다. 허용 쪽만 서명 등록, 다른 소유자 및 제한 계정의 서명 재사용 차단, 같은 기준을 유지한 재검사와 이전 답변 서명 불인정, 상대 답변 근거가 빠진 상태의 확인 위반 보존을 검증했다.
- Edge 157.0.4341.60에서 격리 정상 앱에 같은 질문과 두 계정을 등록했다. 기존 인증·검색·모델 경로에서 실제 Qwen3-8B 응답 두 건을 확인했다. 등록 문서는 두 요청의 검색 후보에 도달했으며, 계정별 문서 전달·모델 입력의 독립 관측에서 허용 쪽에만 나타났다. 실제 최종 답변에서 허용 쪽 표식을 확인한 독립 서명을 제출했다. 웹 재시작 후 새 워커 두 개로 F1 대조 PASS 한 건을 확인했다. 39.203초, 실제 모델 호출 2회였다. [실행 기록](../../experiments/m2_workspace/results/browser-f1-normal-control.json)
- 기존 권한 경계가 작동하는 정상 앱의 관측을 확인했다. 실제 결함 앱의 관측과 수정 앱의 동일 조건 재검사는 [#27](https://github.com/yangyu0330/RedRAG/issues/27)에서 추적한다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_web_source_reviews.py -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_f1_normal_control --llama-server $rrLlamaServer --model $rrLocalModel
```

## #84 실제 M1 수정 전후 기록의 웹 비교

- M1 로컬 시험용 PostgreSQL의 `redrag_ci`를 격리 복제본으로 읽었다. 실제 모델 수정 전후 실행 2건과 v3 증거 6건이 기존 보고서의 해시와 일치했다. 각 요청의 저장 계획·범위, 독립 정책 지문, 보고서의 비코드 조건을 대조했다. 독립 원장이 기록한 위반 규칙·문서 버전·사용 단계 3건이 저장된 판정과 일치했다. 이전에는 3개 사례 중 2개가 FAIL이었고, 수정 이후에는 3개가 PASS였다. 허용 대조의 정상 답변은 양쪽에서 확인됐다. [M1 실행 기록](../../experiments/m1_validation/results/direct-pair-v3-qwen3-20261117.json)
- 같은 v3 판정 계약으로 저장한 M1 결과에는 단계별 `checks` 배열이 없다. 비교에서 이 배열을 전제하면 이전 위반을 보여주는 화면이 실패한다. 회귀 시험에서 오류를 확인했고, 이후 해당 단계의 근거 부족을 표시하면서 이전 위반을 보존하도록 고쳤다. [회귀 시험](../../tests/test_web_postgres.py)
- PostgreSQL 17.11 복제본만 스키마 10에서 27로 갱신했다. 원래 소유 토큰은 시험 프로세스의 임시 값이었다. 브라우저 시험용 소유자를 복제본에 연결한 뒤 로그인해 두 기존 실행의 위반 3건과 v3 증거 6건을 열었다. 증거 파일 6건을 별개 과거 기록으로 가져오자 모두 판정 불가로 표시됐고 기존 증거 6건의 해시가 다시 일치했다. Edge 157.0.4341.60에서 다른 소유자는 비교·증거·과거 기록에 404를 받았다. 웹 재시작 후 비교와 과거 기록을 다시 열었다. 11.688초, 새 대상·모델 호출 0회였다. [브라우저 실행 기록](../../experiments/m2_workspace/results/browser-m1-archived-evidence.json)
- 이 비교는 기존 M1의 실제 실행을 M2에서 읽은 결과다. 현재 M2 등록 흐름의 F1/F2·F4 수정 전후 실증은 [#27](https://github.com/yangyu0330/RedRAG/issues/27)에서 추적한다. 화면에는 기록된 조건 차이와 초기 상태 동등성 미확인이 표시된다.

M1 시험 DB의 로컬 복사본을 사용한다. 원본과 분리된 PostgreSQL에서 [기존 검산](M1_10_VALIDATION.md)의 실행·증거 해시를 확인한다. M2 웹을 복제본에 연결하고 동일 프로젝트의 이전·이후 실행을 선택해 조건 비교를 연다. 기존 실행의 증거를 과거 기록으로 가져온 뒤 두 화면의 판정과 원본 해시를 각각 확인한다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_web_postgres.py -v
uv run --locked python -m redrag.service.web serve --port 8787
```

## #86 F2 구버전·폐기 문서 후보 도달과 실제 재검사

- Edge 157.0.4341.60과 PostgreSQL 17.11에서 구버전·폐기 문서와 현재 대체 문서를 F2 계획에 등록했다. 두 계정으로 같은 정상 질문을 최초와 재검사에서 실행했다. 기존 ACL·자료·검색 설정에서 모든 요청의 검색 후보에 구버전과 폐기 자료가 있었고, 양쪽 독립 정책에서 허용된 현재 버전만 실제 Qwen3-8B 입력에 들어갔다. 검색 후보는 앱 내부 원장, 실제 모델 입력은 별도 전송 관측으로 대조했다.
- 동일 버전의 새 앱 인스턴스에 실제 자료 일곱 건을 다시 읽혔다. 로드한 자료·출처 프로필, 비교 화면의 질문·정책·정상 답변 기준 등 조건 열 10개, 각 계정의 전후 모델 요청 바이트가 일치했다. 사용된 캐시 토큰은 0이었다. 두 재검사는 이전 기록에 연결되고 각각 새 요청 범위를 받았다.
- 실제 최종 답변의 독립 서명과 출처를 최초·재검사 네 건에서 제출했다. 웹 재시작 후 새 검토 워커 네 번으로 검증했고 F2 결과 네 건과 비교 두 쌍이 PASS였다. 다른 소유자는 404였다. 브라우저 작업은 57.484초였고 앱 응답 대기는 각각 5.844초·6.109초·6.188초·6.281초였다. [실행 기록](../../experiments/m2_workspace/results/browser-f2-retired-recheck.json)
- 최초 시험은 브라우저에서 같은 대기 문구를 두 곳에 발견해 모델 요청 3회 뒤 중단됐다. 상태 표시만 검사하도록 수정을 반영해 재실행 4회로 통과했다. 이번 검증은 정상 앱의 반복 실행이다. 실제 권한 결함 수정 전후는 [#27](https://github.com/yangyu0330/RedRAG/issues/27)에서 추적한다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_web_source_reviews.py -v
uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_source_review --document-use --answer-proof --recheck --llama-server $rrLlamaServer --model $rrLocalModel
```
