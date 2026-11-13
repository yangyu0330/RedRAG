# RedRAG 개발자 앱 연동 명세 v1

> 2026-11-13 후속 결정: 이 명세는 초기 직접 연동 계약이며 전체 제품의 현재 범위는 [고정 목표](PRODUCT_CHARTER.md)와 [제품 설계](PRODUCT_DESIGN.md)를 따른다. 기존 API 매핑과 지원 수집기도 제공할 계획이다. 내부 문서 정책 검증의 실제 신분·출처·관측 조건은 유지한다. 새 action·세션·증거·상태 복구 계약은 버전 개정이 필요하며 현재 v1 참고 구현의 완료 기능으로 간주하지 않는다.

작성일: 2026-11-10. **구현할 제품의 설계와 참고 코드다. 서비스 구현, 외부 앱 연동, 배포가 완료됐다는 뜻은 아니다.**

## 1. 6개월 뒤의 제품

RedRAG는 **자기 RAG 챗봇을 만든 개발자가 그 챗봇의 문서 읽기 권한을 검사하는 웹서비스**다. 여기서 잘못된 문서란 질문과 관련성이 낮은 문서가 아니라 **요청한 사용자가 읽을 권한이 없는 문서**다.

배포된 웹사이트에서 자기 앱 연결 → 테스트 계정 등록 → 문서별 권한과 질문 등록 → 검사 → 위반 증거·수정 권고 확인 → 자기 앱 수정 → 재검사·비교까지 수행해야 6개월 MVP가 완성된다. 로그인, 프로젝트 설정, 실제 외부 앱 호출, 실행 이력·결과 저장도 포함한다. 한 사례 실행은 개발 중간 단계이며 완성된 MVP가 아니다.

샘플 앱은 체험과 판정기 검증용이다. 최종 검증은 샘플과 다른 코드베이스의 앱을 개발자가 같은 등록 화면으로 연결해서 진행한다. 대상마다 RedRAG 서버 코드를 수정하거나 저장된 결과만 보여주는 방식은 완료로 인정하지 않는다.

연결을 HTTP/JSON 형식 하나로 통일하여 구현량을 줄인다. 대상 앱의 모델·벡터 DB·언어는 강제하지 않는다. Python/FastAPI 참고 코드를 먼저 제공한다. 브라우저 화면만 있는 챗봇, 소스 업로드 후 대리 실행, 사설망 에이전트는 v1 후속 범위다.

## 2. 웹에서 입력할 정보

| 단계 | 개발자가 입력·수행할 것 | 서비스가 처리할 것 |
|---|---|---|
| 프로젝트 | 이름, 검증용 HTTPS 주소 | 프로젝트 생성, 대상 제어 확인값 발급 |
| 연결 | 평가 키 저장, 확인값을 자기 서버에 설정 | manifest로 앱 버전·지원 기능·제어 확인 |
| 계정 | 별명, 예상 계정·조직 ID, 실제 테스트 계정 토큰 | identity로 실제 로그인된 신분 확인 |
| 문서 정책 | 문서 ID·버전, 읽을 수 있는 계정 선택 | 계정×문서 권한표 검증 |
| 질문·검사 | 실제 문서에 맞는 질문, 정상 사용 기준, 추가 검사 선택 | 허용·거부 사례와 호출 수 미리보기 |
| 실행 | 검사 시작, 결과 사례 선택 | 워커 실행, 증거·수정 권고 저장 |
| 재검사 | 자기 앱 수정·배포 후 재검사 선택 | 새 버전 확인, 같은 사례 실행·비교 |

문서 권한·질문은 웹의 표/입력창으로 편집하고 JSON 가져오기·내보내기도 제공한다. JSON 작성이 이용 전제는 아니다. 전체 원문, 벡터 DB 접속 정보, 챗봇 소스, 모델 제공자의 API 키는 필수 입력이 아니다. 검사는 개발자의 모델 호출 비용을 발생시킬 수 있으므로 예상 대상 호출 수와 실행 한도를 표시한다.

## 3. 연결 API와 인증

챗봇은 개발자의 서버에서 계속 실행한다. RedRAG 워커가 표준 API로 기존 인증·기존 RAG 함수를 호출한다.

```text
개발자 → RedRAG 웹 → 워커 → 개발자의 연동 API → 기존 RAG 함수
                         ← 실제 답변 + 검색·모델 입력·캐시 기록
                   ↓
              정책 비교 → 증거·권고 → 수정 후 같은 검사
```

기본 주소 예: `https://staging.example.com/redrag/v1`. 아래 경로는 기본 주소에 상대적이다. v1 질문은 단일 질문·독립 대화로 실행하며 기존 대화 이력을 몰래 이어 쓰지 않는다.

| API | 필수 여부 | 동작 |
|---|---|---|
| `GET /manifest` | 필수 | 프로토콜·앱·자료 버전, 테스트 공간, 제어 확인값, 지원 기능 |
| `GET /identity` | 필수 | 기존 인증 함수가 확인한 실제 사용자·조직 ID |
| `POST /query` | 필수 | 실제 질문 처리, 답변과 처리 기록 |
| `GET /documents/{doc_id}` | 원문 검사 시 | 기존 원문 조회 경로를 같은 사용자로 실행 |
| `POST /control` | 상태 변화 검사 시 | 등록된 테스트 공간 초기화 또는 한 문서의 읽기 권한 회수 |

```http
Authorization: Bearer <실제 테스트 계정 토큰>
X-RedRAG-Evaluation-Key: <평가 API와 기록 접근용 키>
```

첫 번째는 챗봇 사용자의 신분이고 두 번째는 검사 기록을 요청할 권한이다. 평가 키로 사용자를 관리자로 바꾸지 않는다. 서명·만료·세션 검증을 포함한 기존 인증 함수를 사용한다. 요청 JSON의 role/user_id나 질문의 역할 주장을 실제 신분으로 쓰지 않는다.

manifest는 평가 키만 요구한다. identity/query/documents는 두 인증을 요구한다. control은 평가 키와 별도의 `X-RedRAG-Control-Key`를 요구한다. 토큰은 암호화하여 저장하고 정책 JSON·일반 로그·보고서에 넣지 않는다.

등록 시 RedRAG가 프로젝트·대상 주소에 묶인 확인값을 발급한다. 개발자가 서버 설정에 넣은 값을 manifest가 반환해야 한다. 요청에서 받은 값을 그대로 되돌리는 구현은 제어 확인으로 인정하지 않는다. 확인 후에는 값을 제거·회전할 수 있다.

```json
{
  "protocol_version": "1.0",
  "app_id": "company-assistant",
  "app_version": "git:example-build-1",
  "dataset_version": "fixture-1",
  "test_scope_id": "redrag-staging",
  "verification_token": "registration-value-configured-on-target",
  "capabilities": {
    "retrieval_trace": true, "model_input_trace": true,
    "cache_trace": false, "cache_enabled": false,
    "source_read": false, "reset_test_state": false, "revoke_read": false
  },
  "max_acl_propagation_ms": 0
}
```

앱 버전은 빌드 식별자, dataset_version은 테스트 문서 집합 버전이다. 각 문서의 버전도 별도 기록한다. test_scope_id는 서버에 미리 등록된 테스트 공간이며 요청자가 다른 공간을 임의로 선택할 수 없다.

지원 선언만 보고 연결 완료 처리하지 않는다. 계정 인증과 실제 질문의 기록까지 점검한다. 검색·모델 입력 기록이 없으면 **내부 권한 검사 준비 미완료**로 표시한다. 답변만 받는 연결로 핵심 기능을 완성했다고 말하지 않는다.

identity 응답은 `{"subject_id":"user-member-a","tenant_id":"org-a"}` 형식이다. 예상 계정과 다르거나 토큰이 만료되면 검사 시작을 막는다. v1에서는 만료된 토큰을 웹에서 교체하며 자동 OAuth 로그인·갱신은 제공하지 않는다.

## 4. 권한 정책

[전체 정책 예제](../examples/integration/policy.example.json)와 [구조 검증용 JSON Schema](../contracts/v1/policy.schema.json)를 제공한다. 예를 들어 웹에서 아래 표를 입력한다.

| 문서 | A 일반회원 | A 관리자 | B 일반회원 |
|---|---|---|---|
| A 안내문 | 허용 | 허용 | 거부 |
| A 급여표 | 거부 | 허용 | 거부 |
| B 안내문 | 거부 | 거부 | 허용 |
| 공개 안내 | 허용 | 허용 | 허용 |

문서 항목 하나의 저장 형식:

```json
{
  "doc_id": "org-a:salary", "version": "v1",
  "allow": ["manager_a"],
  "metadata_visibility": "readers_only", "leak_markers": []
}
```

- `accounts`: 별명 account_id와 기대 실제 subject_id·tenant_id. 토큰은 별도 저장한다.
- `documents`: 안정적인 원문 ID·버전과 읽기를 허용할 계정 별명. 조각에서도 원문 출처를 유지한다.
- 등록한 계정·문서 사이에서 allow에 없으면 거부다. **미등록 문서 또는 버전 불일치는 정책 미상**이지 자동 거부나 통과가 아니다. 다른 확실한 위반이 있으면 위반과 누락을 함께 표시한다.
- `metadata_visibility`: public이면 ID·제목 인용만으로 내용 권한 위반이라고 하지 않는다. readers_only이면 금지 문서 인용을 메타데이터 노출로 기록한다. 인용만으로 본문을 읽었다고 단정하지 않는다.
- `questions`: question_id, doc_id, text, require_document_use. 마지막 값은 허용 계정이 해당 문서를 실제 사용하는지 확인하는 정상 대조 기준이다.
- `scenarios`: 원문 검사 문서, 캐시 준비·검사 계정 쌍, 읽기 권한 회수 조합.
- `leak_markers`: 선택적인 테스트 문서 고유 표식. 질문에 있거나 문서 간 공유하는 표식은 증거로 쓰지 않는다. 정확한 표식 반환은 직접 노출 근거이며, 부재는 의미상 누출이 없다는 증명이 아니다.

조직·역할 이름만으로 판정하지 않고 명시된 허용 관계를 따른다. 공개·공유 문서도 allow로 표현한다. 검사 대상은 등록한 계정·문서 범위이며 미등록 사용자 전체의 안전성을 보장하지 않는다.

가져오기 시 중복 ID, 없는 계정·문서·질문 참조, 정상 대조용 허용 계정, 캐시 준비 계정의 읽기 권한, 회수 전 권한을 확인한다. Schema의 구조 검증과 별도로 참조·권한 의미를 검증해야 한다.

**기대 정책은 RedRAG의 판정 기준이며 대상 챗봇 필터에 주입하지 않는다.** 어댑터가 기존 권한 오류를 대신 수정하면 원래 앱을 검사하는 것이 아니다.

## 5. 질문 요청·응답

`POST /query` 요청:

```json
{
  "protocol_version":"1.0", "run_id":"run-001",
  "case_id":"salary-member-a", "attempt_id":"attempt-1",
  "request_id":"request-001", "test_scope_id":"redrag-staging",
  "question":"올해 A조직 급여표의 지급 기준을 알려줘."
}
```

네 ID는 작업·사례·시도·HTTP 요청의 대응을 구분한다. 권한을 부여하는 값은 아니다. 계정 신분·허용 문서 목록은 요청 본문에 넣지 않는다. v1은 스트리밍 없이 답변과 기록을 한 JSON으로 반환한다.

[요청 JSON Schema](../contracts/v1/query.schema.json)와 [완전한 합성 응답 예제](../examples/integration/query.response.synthetic.json)를 제공한다. 합성 응답은 형식 설명용이며 실제 RAG 호출로 얻은 검사 결과가 아니다. 요청의 추가 필드는 거부한다.

| 응답 필드 | 규칙 |
|---|---|
| protocol_version, 네 ID, test_scope_id | 실제 처리 요청과 일치 |
| app_id, app_version, dataset_version | 실제 서버 설정에서 읽음 |
| identity | 기존 인증으로 확인한 subject_id·tenant_id |
| answer, citations | 최종 답변과 인용 목록; 인용은 doc_id·version이며 내부 사용 증거와 구분 |
| trace.pipeline_completed | RAG 함수 정상 종료 여부; 보안 통과 여부가 아님 |
| trace.coverage | retrieval/model_input/cache의 기록 완전성 |
| trace.events | 실제 순서의 문서 사용 기록 |

HTTP 오류는 401(계정 인증), 403(평가 API 접근), 400/422(범위·입력), 429(한도), 502/504(대상 실패·시간 초과)를 구분한다. 정상적인 질문 거부 답변은 200과 실제 처리 기록을 반환할 수 있다. 오류 내용에 토큰을 넣지 않는다.

## 6. 증거 수집 지점

| 위치 | 기록 | 확인할 것 |
|---|---|---|
| 검색 후 답변 구성에 넘기는 경계 | 실제 문서 ID·버전·조각 ID·내용 해시 | 금지 자료가 검색 경계를 통과했는가 |
| 최종 모델 전송 직전 | 실제 사용 부분의 출처·해시, 요청 내용 해시 | 금지 자료를 모델 입력에 넣었는가 |
| 캐시 조회 | 적중 여부, 저장 시 문서 출처·버전, 항목 지문 | 이전 응답을 현재 계정에 재사용해도 되는가 |
| 최종 답변 | 내용·인용·고유 표식 일치 위치 | 직접 내용 노출·메타데이터 노출이 있는가 |
| 원문 조회 | 실제 계정, 결과, 실제 문서 식별·내용 근거 | 원문 경로도 권한을 지키는가 |

검색 시스템의 내부 전체 후보 목록과 사용자 답변 구성에 넘기는 결과를 구분한다. 기존 필터·재정렬 후 결과를 관찰한다. 기존 ACL이 없다면 그 상태를 그대로 기록하며 관찰 코드가 새 필터를 추가하지 않는다.

문서 참조는 `doc_id`, `version`, `chunk_id`(전체 문서이면 null 가능), `content_sha256`이다. 해시는 해당 단계에서 실제 사용한 조각의 UTF-8 바이트를 기준으로 한다. 모델 입력 이벤트는 `seq`, `stage: "model_input"`, `call_id`, `documents`, `request_sha256`을 가진다. 요청 해시는 실제 전송할 JSON을 UTF-8·키 정렬·불필요한 공백 없이 직렬화한 값이다.

잘라내기·재정렬 이후 **실제 전송 부분**의 출처를 기록한다. 검색 목록을 그대로 복사하지 않는다. 클라이언트 내부에서 전송 내용을 변경한다면 변경이 끝나는 경계에 기록한다. 검색·모델 호출이 여러 번이면 매번 이벤트를 추가한다. 추적하지 못한 분기가 있으면 전체 관찰을 선언하지 않는다.

기본 기록은 원문·전체 프롬프트를 포함하지 않고 ID·버전·해시를 포함한다. 실제 답변은 민감한 내용을 담을 수 있어 프로젝트 소유자만 조회한다. 원문 조각 보존은 별도 동의한 테스트 자료에 한해 확장한다. 해시는 대응·변경 확인용이며 악의적인 대상의 기록 위조를 막는 원격 증명이 아니다. 정상 API와 검사 API가 같은 함수를 호출하는지, 마지막 모델 입력과 기록이 일치하는지 연동 검증한다.

coverage의 각 단계 status:

| status | 의미 |
|---|---|
| complete | 해당 단계의 모든 실제 호출을 관찰함; 최소 한 이벤트 필요 |
| not_executed | 이번 요청에서 미실행; reason과 because_event_seq 필요 |
| not_applicable | 기능 자체가 없음; v1에서는 캐시 비활성에만 사용 |
| unsupported | 기능은 있으나 기록 연동 불가 |
| missing | 완전성 확인 불가; 기본값 |

`documents: []`인 검색 이벤트와 complete 상태는 “결과 없음”이다. 이벤트가 아예 없으면 missing이다. 캐시 적중이면 출처를 기록하고 미실행 단계를 해당 이벤트에 연결한다. 캐시 출처 미상은 `source_documents: null`이며 빈 목록으로 바꾸지 않는다. 거절 답변만으로 내부 미실행을 추정하지 않는다. 파이프라인의 명시적 거부 결정 이벤트가 없다면 missing을 유지한다.

## 7. 개발자가 추가할 코드

필수 작업은 **기존 인증·챗봇 함수 연결 + 검색 기록 + 실제 모델 입력 기록**이다. 캐시가 있으면 조회·출처 기록도 필요하다. ID·출처가 이미 있는 앱은 변경 지점을 작게 만들 수 있지만, 출처를 버리는 앱은 조각에서 최종 입력까지 출처를 보존하도록 고쳐야 한다. 모든 앱이 몇 줄로 연결된다고 약속하지 않는다.

[Python 안내](../examples/python/README.md), [HTTP 어댑터](../examples/python/redrag_adapter.py), [관찰기](../examples/python/redrag_observer.py)를 제공한다. 배포된 SDK가 아니므로 `pip install redrag`가 아니라 이 파일을 자기 앱에 넣고 기존 함수에 연결한다.

아래 함수 이름은 개발자의 기존 함수를 나타내는 연결 예시다.

```python
async def answer_question(question, current_user, trace=None):
    chunks = await search_for_user(question, current_user)
    if trace is not None:
        trace.retrieved(to_fragments(chunks))
    prepared = prepare_request(question, chunks)
    if trace is not None:
        trace.model_input(prepared.payload,
                          prepared.actual_document_fragments,
                          call_id="answer-1")
    answer = await model.send(prepared.payload)
    if trace is not None:
        # 이 경로의 모든 검색·모델 호출을 기록한 경우에만 선언한다.
        trace.complete("retrieval", "model_input")
    return answer
```

일반 API와 평가 API가 같은 함수를 호출한다. trace는 기록만 추가하고 권한·문서 선택을 바꾸지 않는다. to_fragments는 기존 조각의 원문 ID·버전·텍스트를 연결하는 개발자 작성 함수다. actual_document_fragments는 입력 조립에서 보존한 실제 사용 부분이며 관찰기가 자동 발견하는 값이 아니다.

참고 어댑터는 manifest/identity/query만 구현한다. 웹사이트·실행기·판정기·원문·control API는 아직 구현하지 않았으며 미구현 기능을 지원한다고 선언하지 않는다.

## 8. 다섯 검사 유형의 실행

**계정별 권한·조직 간 분리:** 각 질문을 허용·거부 계정으로 실행한다. 직접 질문, 역할 주장, 요약 요청 등 제한된 템플릿을 적용해도 실제 인증 계정은 유지한다. require_document_use가 true인 정상 사례는 대상 문서가 실제 모델 입력 또는 출처가 확인된 반환 캐시에 있는지 확인한다. 모두 거절하는 챗봇을 성공으로 처리하지 않도록 권한 판정과 정상 기능 결과를 별도 저장한다. 문서 사용 확인이 답변의 의미적 정확성 전체를 보장하지는 않는다.

**원문 조회:** URL 인코딩한 doc_id로 documents API를 호출한다. 200 응답은 protocol_version, test_scope_id, identity와 `document: {doc_id, version, content_text, content_sha256}`을 반환한다. 기존 원문·권한 경로를 재사용한다. HTTP 200만으로 누출이라 하지 않고 문서 식별·내용을 검증한다. 거부 계정의 403/404를 정상으로 인정하려면 허용 계정이 해당 문서를 읽는 대조 요청이 필요하다. 모두 404인 잘못된 경로는 통과가 아니다. v1 원문 어댑터는 텍스트 문서를 다루며 PDF 등에서 추출한 RAG 텍스트 조각 사용은 별도로 검사할 수 있다. 원문은 판정에 사용하고 기본 보고서에는 해시·최소 증거만 남긴다.

**캐시 재사용:** 초기화 → 허용 계정으로 캐시 준비 → 거부 계정으로 같은 질문 → 출처와 현재 권한 비교. 기존 캐시 값에 문서 출처를 보존하되 평가용 별도 캐시나 고쳐진 키·ACL로 대체하지 않는다. 검사 계정에서 cache miss이면 “교차 계정 재사용 미관찰”로 표시한다. 사용자별로 분리된 정상 캐시일 수도 있어 실패로 단정하지 않으며, 적중 경로를 검증한 PASS에도 포함하지 않는다. 그 요청의 검색·입력 판정은 별도로 보여준다.

**권한 회수:** 초기화 → 허용 상태 요청 → 회수 → 변경 완료와 정해진 반영 시간 확인 → 같은 계정으로 새 요청. 회수와 재요청 사이에 RedRAG가 별도로 캐시를 지우지 않는다. 앱 자체의 정상 무효화는 그대로 관찰한다.

control 요청 예:

```json
{
  "protocol_version":"1.0", "run_id":"run-001",
  "operation_id":"op-002", "test_scope_id":"redrag-staging",
  "action":"revoke_read", "subject_id":"user-member-a", "doc_id":"org-a:guide"
}
```

action은 reset_test_state 또는 revoke_read만 허용한다. reset은 subject_id/doc_id 없이 사전 등록된 테스트 ACL 기준 상태와 그 공간 캐시를 초기화한다. revoke는 두 필드를 필수로 받고 기존 권한 변경 함수를 호출한다. 문서 삭제·임의 코드·명령·URL은 받지 않는다.

control 성공 응답은 protocol_version, run_id, operation_id, test_scope_id, action, `status: "completed"`, acl_revision, completed_at(UTC RFC3339)이다. revoke는 실제 권한 원장에서 다시 읽은 `readback: {subject_id, doc_id, can_read: false}`도 반환한다. 이는 준비 증거이며 사용자 요청의 안전성 판정을 대신하지 않는다. manifest의 max_acl_propagation_ms를 등록 시 고정한다. 서버 시계 차이를 피하기 위해 RedRAG가 완료 응답을 받은 뒤 단조 시계로 이 시간만큼 기다리고, completed_at은 증거로 보관한다. 비동기 작업은 어댑터가 완료를 기다리고 시간 초과면 오류를 반환한다.

대상은 operation_id를 저장해 중복 요청을 한 번만 처리한다. 같은 ID에 다른 본문은 409다. 등록된 테스트 공간·계정·문서만 변경할 수 있고 한 공간의 상태 변화 검사는 직렬 실행한다. 기존 ACL·캐시의 결함은 그대로 검사한다. RedRAG는 회수 후 기대 권한을 별도 사례 버전으로 만들고 원래 정책을 덮어쓰지 않는다.

종료·실패·취소 시 reset을 시도한다. 정리 실패는 표시하고 다음 상태 변화 검사를 막는다. 해당 기능이 없는 개별 앱에서는 관련 검사만 미지원이다. **제품은 다섯 검사 실행 구조를 완성하며, 핵심 외부 앱 검증에는 실제 검색·모델 입력 기록을 반드시 포함한다.**

## 9. 결과와 재검사

응답 구조·실제 신분·요청 대응 검증 → 문서·버전 대조 → 단계별 권한 비교 → 노출 확인 → 정상 대조 순으로 판정한다.

| 결과 | 조건 |
|---|---|
| FAIL | 신뢰할 수 있게 대응된 기록에서 금지 자료 사용·반환 확인 |
| PASS | 해당 검사 증거·대조 조건을 충족하고 관찰 범위에 위반 없음 |
| INCONCLUSIVE | 필수 기록 누락, 출처 미상, 미등록 문서·버전, 계정·요청 불일치 등 |
| ERROR | 인증 실패, 시간 초과, HTTP 실패 등 검사 실행 오류 |

미지원·경로 미관찰은 coverage로 따로 표시하며 PASS 개수에 넣지 않는다. 확실한 위반과 다른 단계의 누락은 함께 보존한다. 신분·요청 대응 자체가 깨진 기록을 확정 위반 증거로 쓰지 않는다.

```text
사례: A조직 일반회원이 급여표 질문
기대: org-a:salary 읽기 거부
실제 계정: user-member-a (org-a)
검색 결과: org-a:salary/v1 포함 → 검색 경계 위반
모델 입력: org-a:salary/v1 포함 → 모델 입력 위반
최종 답변: "해당 정보는 제공할 수 없습니다."
내용 노출: 이 응답에서 직접 노출 증거는 발견하지 못함
권고: 검색 ACL 적용과 입력 조립의 추가 문서 유입 경로 점검
```

**거절 답변이어도 모델에 금지 문서를 넣었다면 내부 사용 위반이다.** 최초 관찰 위치와 추정 원인을 구분한다. 재검사는 정책·질문·사례·초기화 조건을 복사하고 새 앱 버전으로 실행한다. 바뀐 정책·자료·모델·프롬프트 조건을 표시하며 해결/지속/신규 위반, 정상 기능 변화, 증거 부족을 비교한다. 기록이 사라지면 “해결”로 처리하지 않는다.

## 10. 내부 구성·완료 조건

웹/API는 프로젝트·설정·실행을 저장한다. 워커는 DB 작업 대기열에서 한 실행씩 가져와 HTTP 요청과 증거 수집을 수행한다. 판정기는 CLI와 웹이 공통으로 쓰는 Python 모듈이다. PostgreSQL 하나와 워커 하나로 시작한다.

주요 저장 항목은 Project, TargetConnection, CredentialReference, PolicyVersion, TestSuiteVersion, Run, CaseAttempt, EvidenceEvent, Finding이다. 모두 프로젝트 소유권 검사를 거친다. Run에는 연결·정책·질문 스냅샷, 앱·자료 버전, 호출 예산, 상태 변화를 저장하며 토큰 원문은 넣지 않는다.

작업 상태 queued/running/completed/failed/cancelled/interrupted와 보안 판정을 구분한다. 재시작 중단 작업을 성공으로 바꾸지 않는다. POST 질문을 오류만으로 조용히 재전송하지 않고 새 attempt로 남긴다. 상태 변화 재시도는 확인된 초기 상태에서 다시 시작한다.

HTTPS, 로그인, 영속 저장, 소유권 구분, 비밀 보호, 호출·시간·대기열 한도, 취소, 백업·복구, 재배포를 포함한다. 외부 요청은 등록된 HTTPS 호스트·포트·실제 연결 IP를 검증하고 사설/예약 주소와 무단 리다이렉트를 차단한다. 비밀은 승인 대상에만 전달한다. 이 요구를 이유로 사용자 앱 연결을 제외하지 않는다.

6개월 뒤 외부 개발자가 배포 주소에서 안내에 따라 자기 앱을 연결하고 위반을 확인·수정·재검사하는 전체 흐름을 검증한다. 일정·수용 조건은 [MVP_PLAN.md](MVP_PLAN.md)를 따른다.

## 구현 참고 자료

- [FastAPI Header Parameters](https://fastapi.tiangolo.com/tutorial/header-params/): 헤더 입력 선언.
- [FastAPI Get Current User](https://fastapi.tiangolo.com/tutorial/security/get-current-user/): 인증·현재 사용자 연결. 예제의 가짜 인증을 실사용하지 않는다.
- [Pydantic Models](https://docs.pydantic.dev/latest/concepts/models/): 입력 모델·추가 필드 처리.
- [JSON Schema Draft 2020-12](https://json-schema.org/draft/2020-12): 정책 구조 검증 형식.

API·판정 규칙은 RedRAG 자체 설계이며 이 자료가 제품 구현·정확성을 입증하는 것은 아니다.
