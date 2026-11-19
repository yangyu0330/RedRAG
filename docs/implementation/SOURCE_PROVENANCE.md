# 지원 출처 관측 계약: source-receipt-1

2026-11-17. [#25](https://github.com/yangyu0330/RedRAG/issues/25)의 구현 계약이다. v2 `claimed` 문서 ID와 내용 HMAC만으로 내부 정책 PASS를 내리던 경로를 대체한다. [고정 목표](../PRODUCT_CHARTER.md)의 실제 문서 사용 확인에 해당하며, HTTPS 배포·외부 개발자 앱 검증 완료를 뜻하지 않는다.

## 신뢰 경계와 등록

현재 지원 원천은 고정된 JSON 배열 snapshot이다. 독립 등록자는 namespace, 파일 revision digest, 배열 행 primary key → 정책 doc ID/version/chunk 매핑을 등록한다. 파일 digest는 원천 버전 고정에 쓰며 내용이 같은 문서의 정체를 추정하는 데 쓰지 않는다. 서로 같은 본문을 가진 두 행도 별도 원천이다. mutable retriever metadata에서 이 매핑을 역으로 만들지 않는다.

원천 adapter, 요청 인증 middleware, 출처 값을 보존하는 formatter, 실제 HTTP transport가 신뢰 경계다. 이 경계가 잘못 등록되거나 고객 Python 프로세스·관측 키가 완전히 악성인 경우의 원격 증명은 제공하지 않는다. 기존에 잘못된 metadata 매핑을 서명기 안으로 옮기는 구현도 지원 경로가 아니다.

`ObservationProfile`은 source mapping, snapshot, transport 설정 fingerprint, profile/key ID, epoch를 고정한다. `CasePlan.observation_profile`은 이 전체 profile의 fingerprint다. 계획을 큐에 넣기 전에 정하고, attempt 시작 시 등록 snapshot과 비교한다. profile 변경은 새 계획을 요구한다. 정상 대조군도 같은 profile이어야 한다.

관측 키는 별도 32바이트 키다. 질문·조건 fingerprint 키와 분리하며 evidence bearer·모델 API 키를 재사용하지 않는다. 운영자 코드인 `CaseInput` provider가 비밀 입력/vault에서 읽은 키를 워커 메모리로 제공한다. API 요청이나 evidence 본문에서 검증 키를 받지 않고, DB에는 profile과 key ID/epoch만 보관한다. 지원 vault의 프로젝트·대상·revision AAD 보호를 사용할 수 있다. 해당 provider의 등록 정확성은 신뢰 가정이다.

## 값에서 전송까지

`JsonSnapshot.read(primary_key)`가 만든 객체만 formatter가 소비한다. 원문과 임의 source handle을 다시 묶는 공개 API는 없다. 정확한 slice와 JSON escaping은 같은 값에서 입력 bytes와 출처 범위를 함께 만든다. 객체는 원천 adapter가 강한 참조로 보관하여 object ID 재사용으로 출처가 바뀌지 않는다.

`TextChatConfig`는 endpoint, 모델 파라미터, 고정 system/document prefix, 허용된 중간 질문을 등록한다. 현재 serializer는 system 문장의 JSON 문서 배열과 user 질문을 가진 non-stream text chat이다. metadata의 표시용 ID는 원래 앱 값을 유지하지만 출처 선택에는 사용하지 않는다. 구조가 다른 prompt·임의 요약·다른 serializer는 새 profile 구현과 검증이 필요하다.

`SourceObserver.send()`가 준비한 정확한 bytes를 한 번 소비해 기존 endpoint에 보낸다. 자동 재시도·redirect·환경 proxy를 사용하지 않는다. HTTP 200과 지원 응답의 `choices[0].message.content`를 확인한 호출만 `response`로 기록한다. 시작 콜백, timeout, 오류 응답은 모델 전달 완료가 아니다. `response`는 해당 provider 프로토콜에서 요청을 받아 응답했다는 관측이며 숨겨진 모델 내부 계산까지 증명하지 않는다.

지원 설치는 `pip install 'redrag[source-observer]'`다. HTTPX 0.28.1을 런타임 extra로 고정했다. LangChain 기준 앱은 별도로 기존 LangChain 의존성이 필요하다.

기준 앱 hook은 기존 인증·검색·ACL·캐시를 실행한다. snapshot이 다르다고 앱 문서 내용을 덮어쓰지 않는다. 원문 값이나 조립된 bytes가 지원 경로와 다르면 기존 요청을 보내고 미확인 호출로 남긴다. 중간 요약의 원문 입력은 별도 호출로 확인하고, 요약 결과를 원본 문서로 자동 재결합하지 않는다. cache hit도 새 모델 전송을 만들지 않는다.

## 새 envelope와 서버 판정

정규화된 v3 envelope는 `schema_version`, 전체 `scope`, `receipts`, `closure`, `rejected`만 갖는다. [evidence schema](../../src/redrag/core/schemas/v3/evidence.schema.json)는 정규화 결과의 구조이며 서명 검증의 대체물이 아니다. 원문·답변·비밀을 포함하지 않는다.

각 receipt는 profile fingerprint, 전체 scope/nonce, 실제 인증 신분, 버전, 질문·조건 fingerprint, 순번, 경계, call ID, 전달 상태, 원천 primary key, 실제 부분 범위와 목적별 HMAC을 결합한다. closure는 수신 receipt digest 목록, 모든 transport 시도의 call 목록, 실행 완료·flush 상태를 결합한다. 개별 호출의 서명 하나로 전체 coverage를 완료하지 않는다.

고객 exporter는 등록한 scope/신분/버전/source/call allowlist와 비밀 sentinel을 검사한다. API는 기존 target bearer·소유권·활성 attempt·nonce·64 KiB 한도를 지키고 정규화한 envelope를 기존 evidence JSONB에 저장한다. 저장 성공은 서명 검증 완료가 아니다. 실제 키를 가진 워커가 고정 등록값으로 각 receipt를 검증한 뒤 `VerifiedObservation`을 판정기에 별도로 제공한다. payload의 `verified=true`나 v2 claimed 문서를 검증된 사실로 다시 쓰지 않는다.

서명이 유효하고 요청·신분이 일치하는 개별 사실은 다른 기록이 누락·변조돼도 판정에 남는다. 한 기록의 형식 오류나 불필요한 바깥 필드는 allowlist에서 제거하고 불확실성으로 표시한다. 전체 scope/계약 버전이 다르거나 HTTP 본문 한도를 넘으면 수신 자체를 거부한다. 제한 밖의 자료를 수신했다고 주장하지 않는다. nonce의 동시·반복 제출은 한 건만 수락하고 다른 요청은 409다.

판정은 검증된 canonical source로 정책을 적용한다. 확인된 위반이 있으면 FAIL이고 다른 부분의 불확실성도 함께 남는다. 유효한 독립 출력 표식 위반은 내부 evidence가 없거나 잘못돼도 보존한다. 정상 utility와 전체 요약에도 같은 provenance·호출 완전성·대조 조건을 요구한다. 모든 사례를 INCONCLUSIVE로 만드는 것은 완료 기준이 아니다.

## 호환성과 보관

v2 전송·조회는 계속 가능하지만 claimed-only 내부 경계는 새로운 실행에서 INCONCLUSIVE다. 기존 기록에 소급 서명하거나 판정을 덮어쓰지 않는다. 새 case judgment는 `schema_version=1.1`과 `verification={revision, profile, status}`를 보관한다. 조회 시 이전 결과에는 별도 `historical_claimed_only` 표시를 제공하고 당시 결과·summary를 그대로 보존한다. 이전 결과를 새 규칙의 run summary에 끼워 넣을 수 없다.

새 envelope는 기존 evidence 열, 새 판정은 기존 result 열에 저장한다. 따라서 기존 30일 보관 만료·소유자 artifact 삭제가 같은 자료를 제거하며 상태·실패 이력은 유지한다. API/DB의 성공, provider response 관측, 정책 결과, 정상 기능, 인터넷 배포 상태는 별개다.

## 검증과 남은 범위

- `tests/test_source_provenance.py`: 실제 로컬 HTTP와 합성 provider, 같은 문구 다른 원천, 서명 전 metadata 오류, 서명 후 변조, slice/escaping, 누락·중복·전체 호출 삭제, scope/키/profile/질문 오연결, 오류·cache·요약 미확인과 다른 FAIL 보존.
- `tests/test_source_provenance_postgres.py`: 실제 격리 PostgreSQL/API, 정상 PASS·정확한 FAIL, 변조, 동시 nonce, profile 변경, 별도 API instance 조회, 보관 삭제, 과거 표시. provider는 합성이다.
- `tests/test_supported_reference.py`: 기존 LangChain 앱의 on/off 인증·검색·cache·실제 요청 bytes, 정상/결함/수정 pair, 잘림·요약·cache. provider는 합성이다.
- `experiments/m1_provenance/run_supported.py`: 같은 경로를 실제 로컬 모델에 실행하는 명령. 실행 결과 파일과 source hash를 따로 남기며 단위 시험으로 실제 모델 성공을 대신하지 않는다.

외부 개발자 앱, HTTPS 배포, 임의 vector DB/재색인/동적 source revision/임의 요약·cache lineage, 악성 고객 프로세스 attestation은 이 profile로 검증하지 않았다. #25/#11 완료 여부는 이 문서 존재가 아니라 최신 실행 근거와 전체 완료 조건으로 판단한다.

별도 직접 JSON producer의 구현·실제 API/worker/DB 수정 대조와 재시작 검증은 [M1 월말 기록](M1_10_VALIDATION.md)에 있다. 이 producer도 독립 등록된 고정 snapshot의 원래 객체에서 JSON과 출처 범위를 함께 만들며, 복사본·전송 실패는 미확인으로 남긴다. 관측 SDK 없이 같은 계약을 만드는 두 번째 로컬 코드베이스이고 외부 개발자 앱은 아니다.

## 로컬 웹의 앱 정의 정상 관측

로컬 운영자는 기존 신분 확인과 vault 설정에 승인된 정상 관측 URL을 추가할 수 있다. `REDRAG_WEB_APP_NORMAL_URL`은 신분 확인과 포트가 같고 경로가 다른 `https://127.0.0.1:<port>/<path>`다. URL은 앱 등록 시 저장된다. 이전 등록과 이 경로를 지원하지 않는 앱에서는 소유자가 정상 요청의 서명 증거를 직접 제출할 수 있다.

승인된 경로는 해당 계정이 원래 앱에서 하는 정상 동작 하나를 제공한다. 인증은 기존 앱 Bearer 계정이며, 요청 JSON은 `format` 값 `redrag-normal-observation-v1`과 서버 발급 `scope`만 가진다. 앱은 그 범위를 관측기에 연결하고 자신의 정상 질문을 실행한다. `200 application/json` 응답에는 해당 요청의 v3 증거를 담는다. 본문은 64 KiB 이내이며 압축과 리디렉션은 지원하지 않는다. 질문·답변 원문과 토큰은 회신에서 제외한다.

RedRAG는 소유권, 등록된 권한과 계정의 현재 신분, 승인 인증서, 계획 기한을 확인한 뒤 저장된 범위에서 한 번만 시작한다. 앱에서 시작된 범위는 동일 요청의 회신만 워커로 전달하며 수동 제출과 구분한다. 회신의 분실이나 오류는 따로 표시되며 저장된 시작 기록을 보존한다. [M2 실행 근거](M2_PROGRESS.md#64-앱-정상-요청을-웹에서-시작)

판정이 보관된 검증에 **동일 조건 재검사 준비**가 표시된다. 소유자는 새 앱 버전을 입력하고 기존 계정·문서·관측과 질문·조건 지문을 복사한다. 새 범위에는 새로운 실행·시도·요청·세션·추적 ID와 관측 nonce가 들어간다. 검증 기록에는 이전 판정과 계획을 연결해 비교한다. 두 요청의 판정은 각각의 서명 증거로 결정한다.

## F1/F2 정상 답변의 독립 확인

로컬 운영자는 F1 허용 계정의 문서 버전이나 F2의 대체 문서 버전에 독립 검증자의 압축 P-256 공개키와 확인 기준 지문을 등록한다. 확인 기준 지문은 사전에 고정한 표식의 정의를 나타내는 64자리 소문자 16진수다. 민감한 값이 포함된 기준은 기밀 키로 계산한 지문을 등록한다. 검증자는 관측 서명과 분리된 키를 사용하며, 요청의 실제 최종 답변과 등록 문서에서 표식이 관측되는 조건을 독립적으로 검사한다.

```powershell
uv run --locked python -m redrag.service.web register-answer-check <project> <target> <profile-fingerprint> <doc-id> <version> <check-id> <public-key-file>
```

공개키 파일은 SEC 1 압축 인코딩의 33바이트 원시 공개키다. 기존 등록과 이전 계획에 고정된 확인 기준을 보존한다. 해당 검토 계획의 `plan_fingerprint`와 전체 요청 `scope`를 사용한다.

웹의 서명 증거란에는 기존 v3 envelope 또는 `observation`과 `answer_proof`를 갖는 JSON을 제출한다. 전체 제출 한도는 64 KiB다. `answer_proof`는 `body`와 `signature`만 가진다. 본문 값은 다음과 같다.

| 필드 | 값 |
| :-- | :-- |
| `format` | `redrag-source-answer-1` |
| `scope` | 출처 관측과 동일한 전체 요청 범위 |
| `plan_fingerprint` | 계획 화면의 지문 |
| `observation_digest` | 정규화한 v3 출처 envelope의 canonical JSON SHA-256 |
| `matched` | 최종 답변에서 사전에 정한 표식을 확인했는지 나타내는 Boolean |
| `marker_absent_from_question` | 동일 요청의 질문에 해당 표식이 없었는지 나타내는 Boolean |
| `marker_unique_verified` | 대체 문서의 표식이 등록 자료에서 유일한지 확인한 Boolean |

서명 입력은 ASCII `redrag-source-answer-1`, NUL, canonical JSON 본문 순서다. 알고리즘은 ECDSA SHA-256이며 `signature`는 각각 32바이트 빅엔디언인 `r`과 `s`를 연결한 128자리 소문자 16진수다. 워커는 고정된 공개키와 두 증거의 범위·지문을 대조한다. 확인한 출처 위반을 우선 보존한다. 출처 범위와 등록 문서가 확인되고, 표식의 일치·질문 내 부재·등록 자료 내 유일성이 모두 확인된 요청의 판정에서 정상 기능을 충족한다. 답변과 표식 원문은 저장 대상이 아니다.

F1은 허용 계정의 정상 답변 서명과 두 계정의 필수 출처 경계가 확인됐을 때 대조를 PASS로 표시한다. 증거가 빠진 대조는 판정을 보류하며, 어느 계정에서든 확인한 위반은 FAIL로 표시한다. 기존에 답변 확인 기준 없이 만든 계획과 그 재검사에서는 각 요청의 출처 판정을 확인할 수 있으며, F1 대조의 정상 기능은 미확인으로 남는다.
