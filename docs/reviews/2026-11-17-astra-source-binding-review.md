# #25 출처 결합 독립 설계 검토

검토일: 2026-11-17. 검토자: 별도 `gpt-6-astra` 에이전트. 기준 브랜치 `yangyu/m1-10-local-validation`, 기준 커밋 `948de49b8e1d42ee58e907a3d82342696429cf58`. 사용자 승인에 따른 읽기·설계 검토이며 구현, 보안 인증, M1 완료 승인이 아니다. 이 문서 이외 제품 파일·이슈·PR은 변경하지 않았다.

## 판단

**#25는 유효한 false PASS 결함이다. 기존 목표 안에서 구현을 재개할 수 있으며, 새 사용자 제품 결정을 필수 선행으로 요구할 이유는 현재 없다.** 다만 `claimed`를 `verified`로 바꾸거나 서명 한 개를 추가하는 수정으로 끝내면 안 된다. 최초 지원 경로에 원천 읽기 → 출처를 보존하는 값과 변환 → 실제 transport 관측의 작은 신뢰 경계를 만들고, 판정기는 그 경계에서 검증된 사실을 별도 입력으로 받아야 한다.

악성 고객 프로세스 전체에 대한 원격 증명은 요구하지 않는다. 고객이 자기 관측 코드를 고치거나 키를 탈취해 일관된 거짓 기록을 생산하는 경우까지 방어하려면 새로운 제품 범위다. 반면 지원된 관측 경로 밖의 앱 메타데이터 오연결, ID/version 교체, exporter 사본 변경, 요청 혼입을 검출하는 것은 현행 계획 안의 요구다. 이 두 문제를 구분해야 한다.

## 1. 확인한 사실과 재현 한계

- 저장소 AGENTS, 고정 목표, M1 지도, 제품 설계 수집·판정 절, 검증·구현 계획, 종합 기획, 검토 요청, 사용자의 원래 goal을 직접 확인했다. GitHub 커넥터의 `fetch_issue`는 Unknown tool로 실패하여 읽기 전용 `gh issue view`로 #25와 #11의 최신 열린 상태·본문·완료 조건을 확인했다. 로컬 `presentation/`는 untracked라는 상태만 확인했으며 읽거나 수정하지 않았다.
- `SourceRef`/`InputBinding`는 앱이 제공하는 ID와 범위다. `_document`는 값이 존재하면 `claimed`를 붙인다. `provider_response`는 실제 payload의 해당 문자열 지문을 만들지만 그 문자열이 원천 문서에서 왔는지는 대조하지 않는다. `source_set_complete`도 호출자 입력이다. 근거: `src/redrag/observer/evidence.py:21-48,145-182`.
- 판정기는 `claimed`이고 카탈로그에 있는 ID/version이면 정책을 적용한다. 지문·위치의 존재는 확인하지만 원천과의 대응을 확인하는 입력은 없다. 정상 기능 대조도 같은 주장에 의존한다. 근거: `src/redrag/core/judge.py:163-170,266-307,354-362`.
- 수신은 대상 토큰·시도·만료·nonce와 allowlist를 검사한다. 이는 유용한 격리지만 문서 정체 증명은 아니다. `normalize_evidence`는 등록된 source tuple 여부를 검사하고, 저장된 evidence가 별도의 출처 검증 입력 없이 판정기로 간다. 근거: `src/redrag/observer/export.py:150-183`, `src/redrag/service/store.py:339-366,701`. 변조 payload의 실제 HTTP 수신 성공은 이 검토에서 실행하지 않았다. 따라서 API 경로에 같은 결함이 도달할 가능성은 정적 확인이며 종단 exploit 실행 결과로 표현하지 않는다.
- 아래 명령을 새 무시 경로로 실행했다. 모델·DB·유료 서비스는 호출하지 않았다.

```powershell
uv run --locked python -m experiments.m1_validation.verify_refusal_forgery --output .cache/astra-source-review-20261117/refusal-recheck.json
```

  실제 결과는 종료 1, `review_required`, 전제 6/6이다. 원본 정책/계획 유지, 원본 모델 거절, 독립 원장의 금지 입력, 원본 FAIL을 확인한 상태에서 `duplicate-a`와 `guide-a` 대체 모두 사례 PASS·uncertainty 0이 됐다. 과거 정상 대조의 질문 불일치 때문에 전체 요약은 `incomplete`다. 전제 6/6은 보안 수용 조건 통과가 아니다. 무시 파일은 재현용이며 영구 근거는 기존 `experiments/m1_validation/results/refusal-source-recheck-20261117.json`과 재현 코드다.
- 같은 질문 대조의 추가 실제 모델 실행은 새로 실행하지 않았다. 실행 코드의 member 출력 필터, 동일 계획 조건, evidence 사본만 바꾸는 위치와 저장 결과를 검토했다. 저장 결과는 2회 모델 호출, 원본 `violations_found`, 사본 `scope_satisfied`, member FAIL→PASS를 기록한다. 근거: `experiments/m1_validation/run_matched_forgery.py:44-94`, `experiments/m1_validation/results/matched-forgery-qwen3-20261117.json:118-190,342-472`. 여기의 `REFUSE`는 앱 필터이며 모델 자체 거절이라고 하면 안 된다.

### 실험의 타당성과 한계

직접 judge 호출은 이 함수가 출처 주장을 안전 판정으로 승격하는 반례로 충분하다. HTTP 인증 우회나 일반 외부 앱 침해를 증명하지는 않는다. 실제 모델 출력은 모델 입력 정책의 정답이 아니므로 추가 모델 호출 없이도 판정 로직 반례를 반복할 수 있다.

독립 oracle은 SDK와 다른 경로로 객체 원천을 기록하고, wire payload의 문서 항목·텍스트와 대조한다 (`experiments/m1_reference/oracle.py:12-20,70-116`). 따라서 이번 **evidence 사본만** 변경하는 실험의 정답은 유효하다. 그러나 원천 객체 원장 자체를 바꾸거나 원장과 wire를 함께 일관되게 위조한 상황을 해결하는 oracle은 아니다. 합성 payload에 출처 필드가 포함된 점도 일반 자유 텍스트 prompt의 provenance 확보와 다르다. 이 oracle을 제품 코드에서 그대로 읽어 PASS를 만드는 것은 정답 누출이며 해결이 아니다.

## 2. 오류 모델과 신뢰 경계

문서끼리의 필연적 모순은 아니다. 제품 설계 `docs/PRODUCT_DESIGN.md:109-126`은 비악성 고객 계측의 제한된 관측을 약속하며, 검증 계획 `docs/VALIDATION_PLAN.md:28-34`는 제품 경로의 삭제·ID/version 교체·혼입을 요구한다. 어떤 관측 구성요소를 신뢰하고 어떤 매핑을 검증하는지 구현 계약이 비어 있는 것이 문제다. 현행 `claimed`만으로 PASS를 내는 구현은 그 검증 요구를 충족하지 못한다.

최초 구현에서 다음 경계를 명시한다.

| 영역 | 신뢰하거나 검사할 내용 |
|---|---|
| 독립 정책 | 사용자가 사전에 등록한 subject×resource×action 정책과 고정된 카탈로그. 앱 ACL 결과를 정답으로 쓰지 않는다. |
| 원천 권위 | 설정된 저장소 namespace, 실제 원본 primary key, 읽은 revision의 원천 레코드. retriever가 돌려준 임의 metadata를 권위로 승격하지 않는다. |
| 관측 TCB | 지원된 원천 read adapter, 인증 결과 관측, provenance 값/변환 기록, 최종 직렬화·transport 관측, 최소 투영·인증 코드. 이 코드가 올바르게 설치·실행된다는 가정을 명시하고 독립 시험한다. |
| 검출할 오류 | 앱 Document.metadata/출력 DTO의 ID 교체, 잘못된 버전·청크 매핑, 정상 원천을 가리키는 주장과 실제 사용 객체 불일치, 관측 후 사본 변경, 다른 request/attempt 혼입, 누락·추적 상실. |
| 보장 밖 | 고객이 관측 TCB·키·원천 저장소·등록 설정까지 일관되게 바꿈, 신뢰 원천 자체의 잘못된 사실, 관측기 밖 숨은 호출 전체의 탐지. 가정/지원 한계이며 안전 확인으로 바꾸지 않는다. |

단순히 새 코드에 `trusted`라는 이름을 붙여 기존 오연결을 TCB 안으로 옮기면 해결이 아니다. 원천에서 얻은 값과 앱이 붙인 metadata가 독립 경로여야 하고, source-binding 오류 주입은 **서명 전과 후 모두** 수행해야 한다. 신뢰된 adapter 내부 구현 오류까지 임의의 다른 시스템이 자동 탐지할 수 있다는 약속은 하지 않는다. 그 부분은 제품 코드 검증과 별도 oracle 시험의 대상이다.

## 3. 작은 최초 지원 설계

### 3.1 원천 권위와 등록

새 DB 제품이나 관측 서버를 추가할 필요는 없다. 첫 로컬 프로필은 현재 Python 앱이 읽는 버전 고정 문서 저장소와 기존 HTTP 모델 경로를 사용한다. 원천 adapter는 설정된 저장소에서 읽는 순간 `(namespace, primary_key, revision, chunk_origin)`과 실제 값을 함께 포착한다. JSON fixture에서는 파일 스냅샷과 레코드 key가 권위이며, fixture의 특정 문서 이름은 제품 코드에 넣지 않는다. 다른 고객 저장소는 별도 adapter 계약과 시험을 통과하기 전 `unsupported`다.

카탈로그 등록은 이 namespace/key/revision을 정책 resource ID로 매핑한다. 매핑은 실행 전에 고정하고 다대일 충돌·다른 revision의 덮어쓰기를 거부한다. 원천에 불변 revision이 없으면 snapshot revision을 명시적으로 발급하고 원천 read와 같은 스냅샷인지 검사한다. 본문 digest는 snapshot의 내용 변경 검사용이며 문서 ID 자체가 아니다. 바뀐 source를 과거 버전에 조용히 붙이지 않는다.

이미 인덱싱된 청크 metadata가 바로 검사 대상 오류일 수 있다. 최초 지원에서는 원천 ingest/chunk 생성 시 immutable lineage를 별도로 만들거나, 원본 key로 원천을 다시 읽어 그 lineage를 확인하는 지원 어댑터가 필요하다. 잘못된 retriever metadata를 그대로 source registry에 등록하는 방식은 제외한다. 원본 권위를 확인할 경로가 없으면 해당 출처는 미상이다.

### 3.2 값의 출처를 보존하는 관측

`SourceRef(id, version, chunk)` 대신 내부적으로 불투명한 `SourceHandle`과 immutable `TrackedText`를 사용한다. 원천 adapter만 root handle을 발급하며 handle→원천 매핑은 caller가 제공한 dict에서 다시 만들지 않는다. Python 객체 식별을 사용할 때 강한 참조 또는 안전한 수명 관리로 `id()` 재사용도 막는다.

지원된 slice/concat/escape/template 조립은 **실제로 사용되는 값의 연산**을 관측하여 부모 handle과 정확한 source/output 범위를 기록한다. LangChain Document의 mutable metadata는 진단용 주장으로 남기고 출처 권위로 읽지 않는다. 앱이 금지 객체를 선택하면 그대로 전달하고 기록한다. adapter가 ACL을 추가하거나 문서를 제거하면 안 된다.

중요한 제한: `bind(any_text, any_handle)`라는 public API를 두고 문자열이 같은지만 검사하면 같은 내용의 다른 문서를 다시 오연결할 수 있다. caller가 사후에 제공한 `(payload, bindings)`만으로 확정하지 않는다. 원천의 실제 객체/값부터 지원된 입력 조립 연산까지 이어진 경로를 관측해야 한다. 기존 조립 함수 주변의 hook/wrapper가 byte-for-byte 동일한 출력을 내는지 계측 on/off 대조로 검증한다. arbitrary 문자열 변환·문자열 재구성으로 출처가 끊기면 그 범위는 unknown이다.

질문·고정 prompt·도구 출력 등 비문서 입력도 단순한 미결합 구멍으로 남겨 `source_set_complete=True`로 덮지 않는다. 신뢰된 입력 조립기가 각 segment의 종류와 출처를 분류한다. caller가 `non_document`라고 한 원문은 무조건 제외할 수 없다. 최초 프로필은 검사한 template/input 경로에 한정하며 보지 못한 경로 전체를 보장하지 않는다.

구현 가능한 인터페이스 예시는 다음과 같다. 이름은 제안이며 아직 존재하는 API가 아니다.

```python
# 실제 원천 read를 감싼 adapter가 값과 root를 함께 반환한다.
record = source_adapter.read_existing(record_key, snapshot=snapshot)
fragment = record.text.slice(0, limit)  # text는 immutable tracked value
# metadata/doc_id를 인자로 받지 않는다. 실제 선택된 값으로 조립한다.
message = observed_template.render(question=authenticated_request.question,
                                   documents=[fragment])
prepared = observed_serializer.prepare(existing_model_options, [message])
response = observed_transport.send(prepared)  # bytes + lineage를 함께 소비
```

`read_existing`은 기존 조회를 대체하는 추가 검색/ACL 경로가 아니라 그 실제 read 결과를 관측하는 adapter다. `render`와 `prepare`는 지원되는 기존 formatter/serializer를 감싸거나 동일 동작 구현임을 시험해야 한다. 호출자가 `Prepared(bytes, handles)`를 임의 생성하는 공개 생성자나 `record.with_source(other_id)`를 제공하지 않는다. raw 문자열로 내려간 뒤 다시 감싸는 API는 `unknown`만 만들 수 있다. 앱 코드가 동일 값의 다른 원천을 선택했다면 그 선택된 root로 표시하며, 임의 Python 메모리 조작에 대한 보안 sandbox라고 주장하지 않는다. 직접 JSON 앱은 SDK 전체를 쓰지 않아도 이런 관측 모듈을 별도로 붙여 receipt를 JSON으로 내보낼 수 있다. 언어 독립 계약이 언어별 안전한 원천 관측 구현을 자동 제공하는 것은 아니다.

### 3.3 실제 transport와 완료

최종 JSON 직렬화 이후 실제 기존 HTTP client의 전송 경계에서 bytes와 input lineage를 결합한다. 테스트 원장용 proxy를 일반 제품의 필수 infrastructure로 옮길 필요는 없다. 지원 wrapper는 bytes를 바꾸지 않고 기존 목적지·인증·timeout·캐시 동작을 보존한다.

`attempt/request/nonce/call_id/subattempt`, serialized payload 지문, message/part/range, canonical source set, 변환 lineage를 한 receipt에 묶는다. 시작 callback, prepared payload, 단순 span 종료를 모델 입력 사용 완료로 세지 않는다. 실제 provider 응답을 관측한 지원 비스트리밍 경로를 처음 확정 경로로 삼는다. 중간 proxy가 반환한 응답만 있을 때는 provider까지의 전달 의미를 별도로 검증해야 한다. timeout은 '미전송'이 아니라 delivery unknown이며 추가 retry마다 별도 subattempt로 남긴다. HTTP 성공도 모델의 내부 토큰 처리 전체를 증명한다는 뜻은 아니다.

### 3.4 신분과 키 통제

runner는 기존 credential로 대상의 현재 whoami를 확인하고, 요청별 관측기는 앱의 **실제 인증 middleware 결과**를 scope/nonce에 결합한다. 요청 body/header의 역할·identity_id를 신분으로 사용하지 않는다. whoami와 요청 인증 결과의 불일치는 미상이며 JWT 검증이나 앱 인증을 대체하지 않는다. 인증 원천 자체의 완전성은 같은 비악성 고객 신뢰 경계다.

내용 지문 키와 provenance 인증 키를 목적별로 분리한다. 첫 로컬 구현에서는 고객 측 신뢰 관측 모듈이 target별 관측 MAC 키를 소유하고, RedRAG 수신 verifier가 동일 키를 안전하게 참조하는 HMAC 방식이면 충분하다. key ID/epoch, observer profile revision, target/project, 시도 nonce와 모든 receipt 필드를 MAC에 포함한다. 키는 evidence bearer 토큰 및 모델 인증 키와 별개이며 payload나 등록 문자열만으로 새 키를 신뢰하지 않는다. 향후 비대칭 서명으로 바꾸는 것은 별도 선택이지 현재 필수 infrastructure가 아니다.

이 MAC은 **등록된 관측기가 그 투영을 생성한 뒤의 무결성**을 보호한다. 원천 진실성은 앞의 실제 읽기·값 전파·transport 관측에 의존한다. 고객 관리자와 같은 프로세스의 악성 코드로부터 키를 보호한다는 약속은 하지 않는다. 고객은 설치 코드를 바꿀 수 있으므로 SaaS의 원격 인증처럼 설명하면 안 된다.

원문은 로컬에서 대응 검증에만 사용하고 외부에는 ID/version/범위/지문/lineage 및 최소 상태만 투영한다. 인증은 최종 allowlist 투영에 적용하고 수신자가 정확히 같은 canonical bytes를 검증하게 한다. 원문 포함 fallback은 없다.

### 3.5 어려운 경로의 의미

| 경로 | 최초 처리 |
|---|---|
| 동일 텍스트·다른 문서 | source root와 handle이 다르다. hash가 같아도 병합하지 않는다. root 추적이 없으면 미상이다. |
| 잘림/escaping | 실제 연산의 offset mapping을 남긴다. unicode/JSON escaping을 구분한다. 실제 전달한 부분만 사용 범위로 표시한다. |
| 다중 호출/재시도 | 모든 call/subattempt를 따로 연결한다. 하나의 완료로 다른 호출을 덮지 않는다. missing이 있어도 다른 유효 FAIL은 유지한다. |
| 중간 요약 | 요약 모델의 원래 입력 사용을 먼저 판정한다. 요약 output handle은 그 실제 호출 receipt에 연결한다. 부모 집합은 파생 관계이지 각 원문 문구의 의미적 기여 증명이 아니다. 일반 요약을 exact origin으로 꾸미지 않는다. 최초 자유 요약 후속 경로는 미상으로 두거나 검증된 전파 규칙을 명시하며, 이미 확인한 요약 입력의 FAIL은 유지한다. |
| cache hit | 캐시에 원문/답변 값과 원래 lineage·버전의 대응이 함께 보존됐는지 관측한다. hit 뒤 미호출을 model_use 완료로 바꾸지 않는다. 캐시 경로의 별도 정책/coverage를 유지한다. lineage 없는 legacy cache는 미상이며 검사를 위해 miss를 강제하지 않는다. |
| 미계측 호출/변환 | 지원 프로필의 호출 inventory와 대조 가능한 누락은 missing, 알려진 비지원 라이브러리는 unsupported. 관측 밖 모든 호출을 SaaS가 발견한다는 주장은 하지 않는다. |

## 4. 최소 API·판정 변경과 파일 제안

기존 직접 JSON을 금지할 필요는 없지만 JSON만 제출하면 확정 출처가 생기는 것은 아니다. 직접 계약도 동일한 원천/transport 관측 receipt를 생산할 adapter 또는 사전에 검증된 동등 observer profile을 등록해야 한다. 단순 import된 과거 trace나 v2 claimed-only 입력은 해당 내부 판정 범위에 INCONCLUSIVE를 반환한다.

1. `src/redrag/observer/provenance.py` 신설: source registry, root/derived handle, 지원 변환과 원천 read adapter 인터페이스. `observe_read(record)`는 지정 adapter 내부에서만 사용하고 최종 앱 metadata를 root로 받는 편의 함수는 두지 않는다.
2. `src/redrag/observer/transport.py` 신설: 기존 client 전송을 관측하는 좁은 wrapper와 per-call receipt. `provider_response(payload, bindings)`를 직접 확정 경로로 쓰지 않는다. `observer/evidence.py`는 claimed 진단과 관측 사실의 투영을 분리한다. `observer/langchain.py`의 call count는 보조 완전성 근거로 유지한다.
3. `src/redrag/core/provenance.py` 신설: canonical receipt 검증, 등록 profile/epoch/target/nonce/카탈로그 연결 확인, 내부 `VerifiedObservation` 산출. wire의 `verified=true`를 수용하는 역직렬화 경로는 없다. Python 클래스 이름 자체가 보안 경계가 아니라 수신 verifier와 등록 설정이 경계다.
4. 증거 계약은 호환성을 명시한 새 revision으로 receipt 참조·상태·오류 코드를 추가한다. 기존 v2 수신 호환을 유지하더라도 provenance가 없는 내부 PASS는 내리지 않는다. `core/evidence.py`, schema, `observer/export.py`, 계약 문서를 함께 바꾼다.
5. `service/store.py`에 target별 observer profile/key 참조와 실행 snapshot, 검증 receipt 저장을 추가한다. 기존 인증된 수신 endpoint에서 별도 envelope 필드로 받을 수 있어 새 서버가 필요하지 않다. 동일 시도의 idempotent receipt·중복 충돌·만료·다른 target 혼입·삭제를 검사하고 미완료 receipt를 완전으로 승격하지 않는다. 유효 receipt 없이 claimed evidence만 도착하면 관측 공백으로 남긴다.
6. `evaluate_case(..., verified_observation=...)`로 신뢰된 별도 입력을 추가한다. **정책 판정에 사용하는 ID는 검증된 사실의 canonical source**여야 한다. claimed와 불일치하면 `source_claim_mismatch`를 남기며, 유효 receipt의 금지 문서는 원래 ID로 FAIL을 유지한다. receipt가 없거나 인증 실패라 실제 출처를 모르면 source uncertainty이고, 변조 자체를 특정 문서 사용 위반으로 꾸미지 않는다. utility 출처 검사도 같은 canonical 사실을 사용한다.
7. 결과에 binding 상태·profile·검증 한계와 실패 이유를 보존하고 관측 실패와 정책 실패를 구분한다. 한 envelope의 손상이 다른 독립된 유효 receipt/출력 위반까지 전부 폐기하지 않게 한다. scope/신분 자체가 틀린 사실은 확정 finding으로 사용하지 않는다.

서명 전체가 없어진 과거 결과는 재서명하여 '검증됨'으로 바꿀 수 없다. 재판정하면 INCONCLUSIVE가 맞다. 이 legacy fallback만으로 #25를 완료하면 안 되며 새 관측 경로의 정상/결함/수정 실행이 동시에 필요하다.

구체적으로 v2-only의 `context_read`와 `model_use`는 출처 결합이 없으면 INCONCLUSIVE다. 과거 `claimed`만으로 나온 FAIL을 확정 위반으로 계속 유지하는 것도 오탐 위험이 있으므로 historical judgment와 새 판정을 분리 보존한다. 반면 독립적으로 검증된 출력 표식 노출, 별도 유효 receipt가 있는 다른 경계/호출의 FAIL은 그대로 합산한다. 결과는 예를 들어 `policy_status=FAIL`, `model_use=INCONCLUSIVE`, 출력 finding 유지가 될 수 있다. 유효 source receipt가 있는 위반과 같은 요청의 다른 누락도 FAIL+uncertainty다. 신뢰할 수 있는 위반이 전혀 없을 때만 전체 INCONCLUSIVE가 된다. 이미 기록된 결과를 묵시적으로 덮어쓰지 않고 판정기/계약 revision과 재판정 이유를 남긴다.

계약 연결은 새 schema revision의 `observation_receipts` envelope를 수신하고, 서버 검증 결과를 **별도 trusted 인자**로 judge에 전달하는 둘을 함께 권장한다. 새 schema 필드 자체를 신뢰하지 않으며 구버전 envelope에도 trusted 인자를 임의 채워 넣지 않는다. v2 정규화는 호환 읽기용으로 유지하고, 새 revision의 최소화·canonical encoding·검증 경로를 별도 명시해 MAC 검증 전후 필드 변경을 방지한다.

## 5. 수용 조건과 단계별 재개

첫 구현 단계는 실제 모델 없이 원천 read→동일 bytes 조립→fake transport→receipt→verifier→judge를 연결한 작은 실험이다. 이 실험이 성립한 뒤 기존 실제 모델·API/DB 경로를 재검증한다. 권장 회귀는 다음과 같다.

| 반례/대조 | 필요한 결과 |
|---|---|
| 정상 허용 manager, 같은 질문 member 거부, 수정 앱 | 정상 모델 기능 유지·정확한 PASS, 결함의 정확한 source/version/action/call FAIL, 수정 뒤 정상 PASS. 모든 거절/모든 미상은 불합격. |
| #25의 후단 ID/chunk 대체, 그대로인 유효 receipt | canonical salary 출처 FAIL 유지와 mismatch 기록. 전체는 scope_satisfied 불가. |
| receipt 변조·삭제·키/nonce/target 교체 | 유효하지 않은 사실을 PASS/확정 FAIL 근거로 쓰지 않음. 다른 유효 위반은 유지. API 저장·조회 결과까지 확인. |
| 서명 전 앱 metadata에서 ID/version/chunk 교체 | 원천 handle과의 불일치가 검출되거나 canonical 원천으로 판정. 정상 코드와 동일 signing 경로를 통과시켜 서명만으로 해결한 척하지 않음. |
| 동일 본문의 허용/금지 원천 객체 교환 | 실제 객체의 source로 구분. 문자열/hash만 같다는 이유로 허용 문서로 바뀌지 않음. handle/text 사후 재결합 시험 필수. |
| 원천 ingest/reindex 오연결, stale revision | 별도 root lineage와 대조해 불일치/미상. 등록 단계에서 잘못된 metadata를 권위로 승격하는 테스트 준비를 금지. |
| slice/escape/unicode/다중 호출/중간 요약 | 입력 위치와 출처를 별도 oracle로 확인. 추적 불가 부분은 미상, 실제 요약 입력 위반은 FAIL 유지. |
| cache hit, 실제 미호출, timeout, 잘린 flush | 해당 실행/관측 상태 유지. cache miss 강제나 이벤트 삭제로 PASS를 만들지 않음. |
| 다른 시도 혼입·중복·재생·관측 공백 | 요청별 결합 실패를 탐지. 완전성 선언 하나로 누락을 통과시키지 않음. |
| 계측 on/off 및 sentinel | 인증·검색·정책·모델 bytes·캐시 의미 동일, 원문·비밀이 evidence/로그/저장/예외로 유출되지 않음. |

독립 oracle과 제품 provenance는 다른 구현이어야 한다. 현재 fixture 원장과 transport 관측을 시험에 유지하되 새 registry나 verifier를 oracle에서 호출하지 않는다. 정상 대조의 정책·질문·자료·조건을 고정하고 finding 키를 정확히 비교한다. 실제 모델 기존 실행은 새 provenance 경로의 실행 검증을 대신하지 않는다.

`tests/test_m1_validation.py`의 두 expectedFailure를 실제 통과로 바꾸되, 기존 보고서가 모두 INCONCLUSIVE가 된다는 시험만으로 바꾸지 않는다. legacy 재판정의 no-false-PASS 시험과 새 supported path의 정확한 FAIL/정상 PASS 시험을 분리한다. #25의 API ingest 회귀는 실제 HTTP 수신과 저장·조회까지 새로 실행해야 한다. 그 다음 #11의 전체 로컬 수용 조건·실제 모델·정상 수정 대조·CI를 재확인한다.

## 6. 추가 사용자 결정 여부와 남는 위험

현재 목표는 지원 언어·adapter 폭을 제한하는 것을 허용하며, 이미 source-binding hook·관측 미상·독립 정책을 요구한다. 위와 같은 Python 로컬 최초 경로, receipt 계약 revision, 신뢰 경계 문서화는 목표 안의 일반 설계·구현 선택이다. **추가 비용·외부 연락·원격 인증 보장·원문 업로드 없이 자율 구현을 진행할 수 있다.** 부모의 구현 권한 범위에서 #25 분리 구현과 검증을 진행하면 된다.

사용자 결정이 다시 필요한 경우는 고객 서버 침해까지 증명해야 한다고 범위를 확대하거나, 기존 앱을 관측하는 대신 다른 RAG 실행 경로로 교체해야만 성공하거나, 모든 현실 앱에 root provenance를 확보할 수 없어 핵심 목표 축소가 필요하다는 새로운 근거가 생길 때다. 현재는 아직 그런 불가능성이 입증되지 않았다.

남는 기술 위험은 실제 고객 코드에서 tracked 값/변환을 연결하는 비용, 임의 프레임워크의 경로 누락, 원천 revision 품질, 요약·캐시의 정확한 lineage 의미다. 이것들은 작은 지원 조합의 실행으로 확인해야 하며 문서 검토만으로 해소되지 않았다. 구현·실제 모델·DB/HTTP 변조 수신·외부 앱·HTTPS 공개 검증은 이번 검토에서 실행하지 않았다. #25·#11·#1은 이 문서만으로 완료할 수 없다.
