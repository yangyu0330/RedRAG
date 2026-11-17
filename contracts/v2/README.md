# 정책·증거 계약 v2

이 계약은 독립 정책의 기대값과 관찰 자료의 구조·참조를 검사한다. 대상 앱 호출, 실제 모델 전송 확인, 위반 판정, 전송 전 비밀 탐지나 배포 서비스는 구현하지 않는다. 스키마 원본은 설치 패키지에도 포함되는 [policy.schema.json](../../src/redrag/core/schemas/v2/policy.schema.json)과 [evidence.schema.json](../../src/redrag/core/schemas/v2/evidence.schema.json)이다. 합성 예제는 [정책](../../tests/fixtures/v2/policy.json), [증거](../../tests/fixtures/v2/evidence.json)에 있다.

## 독립 기대 정책

정책의 계정은 `identity_id`와 기대 `subject_id`·`tenant_id`를 가진다. `tenant_status=known`의 null은 테넌트가 없음을 확인한 경우이고 `unknown`의 null은 미상이다. 테넌트가 미상인 신분의 기대 결과는 `UNKNOWN`으로 남긴다. catalog의 `(doc_id, version)`은 컬렉션·상태를 별도로 고정한다. 대상 앱의 `is_allowed`나 질문의 신분 주장은 입력하지 않는다. 공개·공유 문서는 별도 계정 허용 관계로 명시하며 조직이 다르다는 이유만으로 거부하지 않는다.

| 조건 | 기대 결과 |
|---|---|
| 등록 계정·문서의 `context_read` 허용 관계 | `ALLOW` |
| 등록 계정·문서에 읽기 허용이 없음 | `DENY` |
| 읽기 거부된 문서의 다른 action | `DENY` |
| 읽기 허용이나 사용 금지 컬렉션·상태·버전 | `model_use=DENY` |
| 명시적 거부가 없고 필요한 catalog 속성이 미상 | `UNKNOWN` |
| 미등록 계정·문서·버전 | `UNKNOWN` |
| 같은 action의 중복·충돌 규칙, 읽기 금지의 공개 허용, 잘못된 참조 | 설정 오류 |

`model_use.mode=none`은 추가 사용 제한이 없다는 명시적 설정, `restricted`는 각 non-null 목록을 적용하는 설정, `unknown`은 사용 정책을 알 수 없다는 뜻이다. 빈 허용 목록은 제한 없음이 아니라 모든 값을 거부한다. `public_actions`는 문서가 공개라는 뜻이 아니라 `source_fetch`·`cite`·`answer_disclose`가 읽기 허용을 기본 상한으로 따르는지(`inherit_read`), 해당 action 정책이 미상인지(`unknown`)를 뜻한다. 명시적 action 거부는 유지하며 읽기 거부를 다른 action 허용으로 덮지 못한다. 계정·문서·action의 전체 표는 `normalize_policy`, 특정 참조는 `expected_action`으로 구한다. 이는 **기대 정책**이지 실행 결과 PASS/FAIL이 아니다.

## 요청과 증거

현재 내부 판정의 출처 인증은 [source-receipt-1/v3](../../docs/implementation/SOURCE_PROVENANCE.md)을 따른다. v2 전송·진단 호환은 유지하지만 `claimed`만 있는 내부 경계는 새로운 판정에서 INCONCLUSIVE다. 기존 저장 결과는 당시 결과로 보존한다.

`scope`는 project/target/run/case/attempt/request/trace/session/identity와 관측 nonce를 연결한다. native 이벤트마다 동일 scope를 요구하고 순번의 누락·중복과 요청 혼입을 거부한다. 실행 서버가 자신의 인증·저장 경로에서 얻은 전체 `trusted_scope`, 기대 `trusted_identity`, 실행 시 고정한 `trusted_versions`를 `validate_evidence`에 별도 전달할 수 있다. 반환되는 `scope_compared`, `identity_compared`, `versions_compared`는 그 값들과 비교했는지만 나타내며, `versions_present`는 앱·자료·정책·관측기 버전이 모두 있는지 별도로 나타낸다. 하나라도 미상이면 버전 비교는 성공하지 않는다. payload에 적힌 ID 자체가 소유권·실제 인증의 증명이 아니며, 미제공 또는 신분 일부 미상은 비교 성공이 아니다. 서버 측 키 소유권·nonce 유효 기간·중복 검증은 수집 구현에서 별도로 필요하다.

`retrieval_candidates`는 권한 경계 전 검색 후보이고 `context_read`는 권한 경계 뒤 전달이다. 모델은 `model_call_start`, 실제 전송 경계에서 기록하는 `model_input_sent`, `model_call_end`로 분리한다. 시작 이벤트만으로 전송을 추정하지 않는다. 각 모델 입력 이벤트는 call ID, 최종 입력 지문, 사용 문서의 ID·버전·청크와 실제 사용 부분의 지문·변환 종류·입력 내 문자 위치를 담을 수 있다. `exact`·`truncated`·`derived`·`unknown`을 구분하며 파생 부분이 여러 문서에 의존하면 각 출처를 보존한다. 위치는 최종 텍스트 메시지의 0 기반 메시지/선택적 part와 `[start_char, end_char)`다. 지문은 프로젝트 키로 계산한 HMAC-SHA256과 키 버전이다. 지문 일치나 같은 문구는 문서 정체의 증명이 아니며, `source_binding=claimed`도 고객 측 연결 코드가 주장한 관계일 뿐 독립 확인이 아니다.

`documents=[]`는 관찰된 빈 목록이고 `null`은 cache 출처를 알 수 없는 경우다. 각 단계 coverage는 `complete`, `missing`, cache hit에 연결된 `not_executed`, 사유가 있는 `unavailable`로 구분한다. `complete`는 선언된 지원 경로의 이벤트·종료·flush 조건을 요구한다. 모델 단계의 `complete`는 각 호출의 시작·입력·종료와 최종 입력 지문, 각 입력 조각의 출처·위치·지문·변환 종류를 요구한다. 확인된 한 입력 이벤트는 다른 호출의 누락이 있어도 남지만 전체 coverage는 `missing`이어야 한다. `not_executed`는 지원되는 관측 경로에서 확인한 cache hit 및 완전한 cache 기록을 참조해야 하며, 이미 실행된 단계를 미실행으로 표시할 수 없다.

`product_not_implemented`, `target_absent`, `setup_incomplete`, `path_not_reached`는 서로 다른 capability 사유다. 상태 제어를 `supported`로 선언하려면 operation ID·중복 방지·readback·restore capability가 모두 필요하다. 이는 선언의 구조 검사이며 실제 변경·잠금·복구가 구현됐다는 뜻이 아니다.

이 검증기는 실제 payload를 받지 않으므로 지문과 위치가 원래 모델 요청의 내용에 맞는지 확인할 수 없다. 고객 측 훅의 실제 전송 경계 연결과 독립 관측 대조는 #5/#6에서 검증해야 한다. 수집되지 않은 이벤트를 다시 번호 매긴 경우나 고객 앱의 허위 주장은 스키마만으로 탐지할 수 없다. `complete`는 해당 수집기가 선언한 범위의 자체 보고이며 전체 앱 안전성의 증명이 아니다.

`derived_from_call_ids`는 모델 입력의 파생·미상 조각이 앞서 종료된 호출에서 이어졌다는 관계를 선택적으로 보존한다. 순환하거나 아직 종료되지 않은 호출을 가리킬 수 없으며, 이 관계만으로 원본 문서 출처가 확인되지는 않는다. 수집기의 연결 위치와 제약은 [M1-05 안내](../../docs/implementation/M1_05_OBSERVER.md)를 따른다.

## v1 가져오기

`import_v1_policy`는 기존 v1 구조·참조를 검사한 뒤 계정, 문서 ID·버전과 명시적 읽기 허용표만 옮긴다. project/target/catalog 식별자, 컬렉션·상태, 모델 사용·공개 action 정책은 미상으로 남긴다. v1의 metadata visibility를 문서 읽기 허용으로 바꾸지 않는다. 질문·표식·시나리오는 v2 정책으로 자동 변환하지 않는다.

`import_v1_evidence`는 기존 참고 어댑터의 query 응답 형식만 받는다. 기존 검색과 모델 입력 콜백은 각각 `legacy_retrieval`, `legacy_model_input_observed`로 보존하며, 실제 전송을 입증하는 v2 `model_input_sent`로 승격하지 않는다. v1에 없던 project/target/trace/session/identity 참조, v2 observer·정책 버전, flush 및 coverage는 미상이다. 응답 원문·인용·비키 해시값은 결과에 복사하지 않는다. cache hit의 관찰값과 출처 null/빈 목록은 보존하되 v2 단계 완료를 추정하지 않는다. v1 원본 스키마 사본은 패키징용이며 시험에서 기존 `contracts/v1` 스키마와 일치하는지 확인한다.

추가로 확인한 사실을 등록하려면 명시적으로 native v2 정책·증거를 작성하고 출처를 확인해야 한다. legacy 레코드의 미상 필드를 채워서 원래 v1 기록의 관찰 사실인 것처럼 바꾸지 않는다.

## 재현

```text
uv sync --locked --python 3.12.10
uv run --locked python -m unittest discover -s tests -v
```

이 시험은 합성 계약·참조의 검사다. 실제 모델, 외부 개발자의 앱, HTTPS 배포와 판정기 성능은 검증하지 않는다. 고객 측 allowlist·비밀 검사 및 전송은 #7에서 구현해야 하므로 스키마에 credential 필드가 없다는 사실만으로 값 안에 섞인 비밀이 제거됐다고 간주하지 않는다.
