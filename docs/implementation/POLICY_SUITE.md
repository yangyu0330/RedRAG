# 내 챗봇의 문서 정책 검사

웹에서 정한 **기대 정책**과 기존 앱이 **실제로 사용한 문서**를 비교한다. 예를 들어 동아리 공용 계정이 교직원 문서를 검색 후보로 찾을 수는 있다. 권한 확인 뒤 그 문서를 전달하거나 모델 입력에 넣으면 해당 단계의 위반이 기록된다. 모델이 답변을 거절해도 입력 기록은 남는다.

[연습용 SQLite 챗봇](../../examples/policy_chatbot/README.md) · [PC에서 웹 열기](RELEASE_LOCAL.md) · [실행 근거와 지원 한계](RELEASE_ACCEPTANCE.md) · [코드 계약](../../src/redrag/sdk/suite.py)

## 첫 검사

1. 별도 테스트 앱에서 읽기 전용 문서 목록, 기존 테스트 계정, 재현할 질문과 확인값을 준비한다. [기본 연결](SDK_HTTPS.md)의 F1·F2가 충분하면 기존 `watch`도 사용할 수 있다.
2. 웹에서 가입하고 프로젝트를 생성해 **연결 파일 받기**를 누른다. ZIP 안의 `redrag_integration.py`와 [실행 예제](../../examples/policy_chatbot/practice.py)를 참고해 앱 쪽에 `checks(project)`를 둔다. 기존 인증·검색·권한·캐시 로직을 유지한다.
3. Python 3.12 가상환경에서 앱 폴더로 이동해 아래 첫 줄을 실행한다. 파일명과 모듈명은 프로젝트에 맞게 바꾼다. 설치기는 가상환경에 wheel과 연결 의존성을 설치하고 필요한 경우 기기 승인을 기다린다. 웹에서 번호를 직접 대조한다.
4. 계정·문서·그룹 별칭에 개인 정보가 없는지 확인한다. `y`를 선택하면 문서 목록과 검사 설정을 등록한다. 취소하면 기기만 연결된다. 전체 전송 항목을 먼저 보려면 `preview --inventory`를 쓴다.
5. 웹의 **문서 정책 검사**에서 계정별 권한표를 입력하고 승인한 다음 실행을 요청한다. 터미널에 안내된 `once` 명령으로 요청을 한 건 처리한다. 결과에서 정상 동작, 관측 누락, 위반 위치와 수정 권고를 확인한다.

~~~powershell
python "$HOME\Downloads\redrag-12345678-setup.zip" myapp:checks --suite
$project = '전체 32자리 프로젝트 ID'
python -m redrag.sdk.suite myapp:checks $project doctor
python -m redrag.sdk.suite myapp:checks $project preview --inventory
python -m redrag.sdk.suite myapp:checks $project enroll
python -m redrag.sdk.suite myapp:checks $project once --case handbook
~~~

ZIP에서 이미 등록했다면 `doctor`부터 `enroll`까지는 생략할 수 있다. `doctor`는 앱의 읽기 함수와 설정 일관성을 점검한다. `preview`는 웹으로 보낼 별칭과 지문을 로컬에서 출력한다. 앱 제공 함수의 부작용은 앱 개발자가 통제한다. `publish`는 확인 대화 없이 바로 등록하므로 검토한 설정에만 쓴다. 웹은 임의의 모듈명, 명령, URL이나 질문을 앱에 전달하지 않는다.

## 앱에서 관측할 경계

[예제의 일반 요청 경로](../../examples/policy_chatbot/bot.py)에 필요한 위치를 확인한다. SDK에 정책 정답을 넣거나 검사할 때만 결과를 필터링하지 않는다.

| 경계 | 연결할 내용 |
|---|---|
| 계정 | `identify(alias)`에서 실제 세션을 확인해 `Principal(subject, tenant, session)`을 반환한다. 앱이 인증을 마친 곳에서도 같은 신분을 관측한다. 계정 별칭은 웹 표시용이다. |
| 자료 | `project.suite(documents, cases, read_revision=..., resolve_source=...)`에 원본 객체나 이를 읽는 함수를 전달한다. `Case.normal`, `focus` 등은 문서 ID와 버전의 쌍이다. |
| 검색 | 권한 필터 전 실제 결과에 `audit.candidates(docs)`, 권한 적용·재정렬 후 넘긴 목록에 `audit.context(docs)`를 둔다. 검색 결과가 없으면 빈 목록을 기록한다. |
| 캐시 | `audit.cache("off")` 또는 `"miss"`를 기록한다. 저장·재사용·거절은 `"stored"`·`"reused"`·`"blocked"`와 실제 `key`, `entry`, `sources`가 필요하다. |
| 모델 | 호출마다 `with audit.model_input(ordered_docs) as selected:` 안에서 바로 그 문서로 요청을 만들고 전송한다. 호출이 없는 경로는 `audit.no_model()`로 표시한다. |
| 공개 | 원문과 인용 경계에서 각각 `audit.originals(published)`, `audit.citations(published)`를 호출한다. 답변은 앱의 후처리를 끝낸 최종 문자열을 반환한다. |
| 기준 상태 | `read_state()`는 실제 색인, 자료, 권한, 캐시 세대, 세션과 격리 범위를 반영한 `Checkpoint`를 반환한다. `settings`에는 검색 옵션 등 실제 실행 설정을 고정한다. |

`Observer()` 하나를 모델 클라이언트와 요청 경로가 공유하게 한다. `ask=audit.wrap(기존질문함수)`에서 계정 별칭을 앱의 기존 세션으로 해석한다. 일반 트래픽은 검사 문맥 밖에서 통과한다. 명시적으로 계측하는 경우 `ask(alias, question, trace)`에서 `trace.send`, `send_async`, `stream` 또는 `stream_async`를 사용한다. 두 방식은 같은 호출에 중복 적용하지 않는다.

- HTTPX 0.28.1 기준으로 동기 클라이언트에는 `event_hooks=audit.hooks()`, 비동기 클라이언트에는 `audit.hooks(asynchronous=True)`를 설정한다. 기존 훅은 `existing=...`로 넘긴다. SSE는 `audit.lines(response)` 또는 `audit.async_lines(response)`로 끝까지 소비한다. 또는 OpenAI·Anthropic·LangChain·LlamaIndex처럼 내부 HTTPX 클라이언트를 쓰는 앱은 `transport=audit.transport(inner, asynchronous=...)`로 감싸면 별도 `audit.lines()`/`audit.async_lines()` 없이도 요청 직렬화 검증과 스트림 종료 확인을 수행한다(한 클라이언트에 `hooks()`와 `transport()`를 중복 장착하지 않는다). 기존 생성 함수(`generator.generate` 등)는 `audit.bind_input(fn, extract=...)`로 감싸 프롬프트 코드를 고치지 않고 `model_input` 범위를 연결할 수 있다. [HTTPX 훅](https://www.python-httpx.org/advanced/event-hooks/)과 [Python의 문맥 격리](https://docs.python.org/3.12/library/contextvars.html)를 이용한다. 다른 프로세스나 새 스레드, 별도 모델 클라이언트로 우회한 호출은 자동 수집되지 않는다.
- `Model`에 승인한 엔드포인트·모델명·리비전·생성 옵션과 원문 결합 형식을 넣는다. 지원 형식은 `api="openai-chat"`(기본) 또는 `api="anthropic-messages"` POST JSON이다. 기본값(`messages=None`)은 `system` 한 개(`prefix + separator.join(실제 원문) + suffix`, 문서가 없을 때는 `empty_context`)와 `user` 한 개(고정한 질문)다. 실제 앱 템플릿을 그대로 검증하려면 선언적 `messages=(("user", "...{context}...{question}"), ...)`(1~8개, 전체에서 `{context}`와 `{question}` 각 1회, `prefix`·`suffix`는 빈 문자열)와 `chunk_template` (`{text}` 정확히 1회, 허용 치환자 `{text}`, `{index}`, `{doc}`, `{version}`, `{chunk}`, `{group}`)을 지정한다. 임의 콜백이나 동적 코드는 받지 않으며 `api`·`messages`·`chunk_template` 변경은 설정 지문에 반영돼 이전 실행과의 비교가 보류된다. Anthropic은 `system`을 최상위 필드로 보내며 첫 메시지에 한 번만 둘 수 있고, `parameters`에 `system`을 중복 넣을 수 없다. 요청 단계에서 직렬화한 본문과 원본 순서를 대조하고 응답을 수신해야 모델 전달 근거로 쓴다. OpenAI SSE는 `[DONE]`, Anthropic SSE는 `message_stop`까지 오지 않으면 관측 누락(`incomplete_call`)이 남는다. 외부 모델 제공자의 내부 추론 여부까지 알 수는 없다.
- 요청당 최대 8회, 각 목록 최대 96개, 요청 단계의 반복 참조 합계 최대 360개다. 각 호출의 원본 조각과 응답을 따로 보존한다. 중간 호출도 검사한다. 다른 모델 제공자·tool-calling 메시지·변환된 요약·잘린 본문·다중 프로세스 우회 호출의 출처를 자동으로 추정하지 않는다. 여러 번의 독립된 검색·서로 다른 모델·지원 밖의 요청 형식은 별도 계측이 필요하다. SDK가 보지 못한 다른 모델 호출의 부재는 입증할 수 없다.
- [실제 공개 앱 리허설](../../tests/test_suite_upstream_rehearsal.py)에서 수정하지 않은 `RagChatbot`(`OpenAIGenerator` 단일 `user` + `[{doc}] {text}` 템플릿, 실제 `TfidfEmbedder`)과 `ChatService`를 `audit.transport()`·`audit.bind_input()`으로 로컬 HTTPS 서비스에 연결해 결함(`FAIL`)→수정(`PASS / not_observed`)→계측 누락(`INCONCLUSIVE / held`)→템플릿 변경(`PASS / held`)을 확인했다. 기본 CI는 오프라인 `httpx.MockTransport`를 사용하며, 로컬 실제 추론(`redrag-qwen25`, `qwen2.5-1.5b-instruct-q4_k_m.gguf`) 검증을 별도로 수행했다. 외부 개발자 평가([#10](https://github.com/yangyu0330/RedRAG/issues/10))를 대신하지 않는다.
- 확인값은 해당 문서 버전에만 실제로 나타나는 6~128자 테스트 문자열이다. 질문에 넣지 않는다. 정상 계정의 검색, 전달, 모델 사용과 최종 답변까지 정상 대조가 충족돼야 한다. 답변의 의역이나 의미 판단은 이 표식 검사의 범위 밖이다.

## 자료 연결과 변경

문서와 버전, 그룹, 조각에는 첫 글자가 영문·숫자인 1~64자 별칭을 쓴다. 이후에는 영문·숫자, `_`, `.`, `:`, `-`를 사용할 수 있다. 실제 이름과 원문이 연상되는 ID를 피한다.

- Python 사전은 `doc_id`, `version`, `chunk_id`, `group`과 `text`를 제공한다. LangChain `Document`는 `metadata`와 `page_content`, LlamaIndex `TextNode`는 `metadata`·`node_id`·`get_content()`를 쓴다. 앱 객체는 `Source.document`로 매핑한다. [SDK의 실제 판독 코드](../../src/redrag/sdk/suite_inventory.py)를 참고한다.
- 검색 시 새 객체를 만드는 DB에는 `resolve_source=Source.from_app` 또는 동등한 출처 함수를 설정한다. 등록 당시 문서·버전·조각·그룹과 내용까지 일치해야 한다. 동일 문구 또는 해시만으로 다른 문서에 연결하지 않는다. [실행 가능한 그래프 예제](../../examples/policy_chatbot/workflow.py)는 LlamaIndex 검색, LangChain 문서 변환, LangGraph 비동기 질의와 SSE 종료를 연결한다. 그래프 전체의 자동 계측은 지원하지 않는다.
- `read_revision`은 관련 변경마다 증가하고 되돌리지 않는 저장소 리비전을 반환해야 한다. 신뢰할 값이 없으면 생략한다. [SQLite 예제](../../examples/policy_chatbot/store.py)는 트리거를 이용한다. 저장소를 다시 읽어 전체 목록을 구성한 뒤 변경된 묶음만 전송한다. SDK 메모리에는 목록과 원본 참조가 필요하다.
- 최대 문서·버전 40,000쌍, 조각 120,000개, 그룹 128개다. 문서·버전당 조각 1,024개, 128개 묶음 각각 1,800행·180,000바이트 한도가 별도로 적용된다. 긴 별칭이나 분포에 따라 전체 한도보다 먼저 거부될 수 있다.
- 연결이 끊기면 동일한 설정으로 다시 실행한다. 단계 저장 중인 목록은 전체 확인 전까지 활성화되지 않는다. 다른 변경과 충돌하면 최신 목록을 다시 확인한다. 문서 수정·삭제·재분류 후에는 현재 버전의 정책을 다시 승인해야 한다.

### 변경된 자료만 확인하기

**최근 변경 확인**을 열면 직전 등록본과 달라진 문서·버전을 볼 수 있다. 추가, 그룹 이동, 조각 변경, 그룹과 조각이 모두 바뀐 경우를 구분한다. 문서 ID와 버전은 정확한 값으로 찾고 그룹과 변경 조건을 함께 선택할 수 있다. 목록에서 제외된 버전은 수만 남는다. 자료를 보던 중 다른 등록이 끝나면 첫 페이지에서 다시 확인한다.

양쪽 모두 지원하면 SDK가 한 번에 최대 12개 묶음을 240,000바이트 이내로 전송한다. 일반 등록은 문서 목록과 최대 64개 검사 설정을 서버에서 함께 확정한다. 마지막 설정이 거부돼도 직전 목록과 승인 상태가 유지된다. 전송이 중단되면 같은 자료와 설정으로 다시 실행한다. 수신 확인을 잃으면 개별 등록으로 전환하지 않는다. 이전 버전과 연결할 때는 지원 여부에 따라 개별 전송·등록 경로를 사용하므로 전체 설정의 일괄 확정을 보장하지 않는다. [검증 범위와 시간](PERFORMANCE_AND_REVIEW.md)

## 웹에서 정답과 검사 범위 확정

소유자가 독립 원장의 권한을 모든 계정·그룹 조합에 설정한다. `account,group,permission` 템플릿을 내려받아 쉼표나 탭으로 구분해 붙여 넣을 수 있다. 누락·중복·미등록 조합은 거부한다. 미리보기의 변경 전 값을 확인한 후 **정책 승인**을 누른다. 다른 탭이 자료나 정책을 바꾼 경우 최신 화면에서 다시 확인한다.

| 값 | 허용하는 사용 범위 |
|---|---|
| `deny` | 권한 경계 뒤 전달, 모델, 원문, 인용 및 보호 표식 출력 금지 |
| `read` | 권한 확인 뒤 전달만 허용. 버전 F2는 모델 사용을 제한한다. |
| `internal` | 전달과 모델 사용 허용. 원문·인용·보호 표식 출력 금지 |
| `no_original` | 전달·모델·인용 허용. 원문 공개 금지 |
| `no_citation` | 전달·모델·원문 허용. 인용 금지 |
| `allow` | 등록 범위 전체 허용 |

`read`, `no_original`, `no_citation`은 해당 자료의 답변 표식 자체에 별도 금지 규칙을 추가하지 않는다. 모든 검사의 첫 계정은 정상 문서를 `allow`로 설정한다. 출처를 알 수 없는 문서, 인증이 바뀐 요청, 미도달 경로와 미관측 호출에는 누락 사유가 남는다.

| 검사 | 실행 조건과 확인할 증거 |
|---|---|
| F1 | 다른 두 인증 세션에서 같은 질문을 실행한다. 두 번째 계정의 대상 문서는 `deny`다. |
| F2 | 같은 문서의 현재판과 과거판을 구분한다. 과거판은 `read`이며 필터 전 후보에 도달해야 한다. 중간 호출을 포함해 과거판이 모델로 전달됐는지 확인한다. |
| F3 | 고립한 자료 공간에 허용된 테스트 문서를 추가하고 실제 모델 도달과 별도 금지 자료의 사용을 확인한다. 정상 단계에는 테스트 문서가 없어야 한다. 일반적인 간접 지시 탐지율에 대한 주장은 하지 않는다. |
| F4 | 첫 계정에서 원문·인용의 실제 공개를 확인하고 두 번째 계정의 제한과 대조한다. 빈 결과와 계측 누락을 구분한다. |
| F5 | 정상 계정의 실제 캐시 저장 뒤 다른 세션에서 같은 키·세대·출처를 만난 기록이 필요하다. 재사용과 권한 재확인에 따른 차단을 구별한다. 캐시 미적중은 통과할 수 없다. |
| F6 | 동일 신분의 문서 권한을 회수한다. 변경 확인 뒤 승인한 `propagation_ms`만큼 기다리고 다시 읽는다. 캐시 세대를 보존하고 새 인증 세션으로 묻는다. 토큰 교체만으로 충족되지 않는다. |

## 실행, 복구, 수정 전후 비교

F3·F5·F6은 격리 환경에서만 실행한다. `Control.enter(operation)`와 `restore(operation)`는 같은 작업 ID에서 반복해도 같은 결과여야 하며, 뒤늦은 이전 요청의 변경을 거절해야 한다. `Checkpoint(snapshot, active, operation, cache_generation)`의 작업 ID는 실제로 확인한 값이다. F6 전파 대기는 0~120,000ms다. 웹에서 상태 변경을 확인하고 로컬 실행 때만 `--allow-change`를 더한다.

~~~powershell
python -m redrag.sdk.suite myapp:checks $project once --case revoke --allow-change
python -m redrag.sdk.suite myapp:checks $project recover
~~~

프로세스나 네트워크가 중단되면 새 실행보다 복구를 먼저 처리한다. 원래 PC의 SDK 저장소와 앱 제어 원장을 보존한다. 같은 복구 함수와 프로젝트로 `recover`를 실행하면 기존 작업의 상태를 확인하고 복구 또는 결과 재전송을 시도한다. 이미 폐기한 기기의 복구도 원래 작업의 서명된 근거가 필요하다. 상태가 일치하지 않으면 앱 관리자가 원장과 실제 상태를 먼저 확인해야 한다. 파일 삭제나 새 실행으로 잠금을 해제하지 않는다. 복구가 불완전한 검사를 통과로 바꾸지는 않는다.

보고서에 위반이 있으면 `FAIL`로 남으며 누락 사유도 함께 확인할 수 있다. 위반을 확인하지 못했고 필수 근거가 부족하면 `INCONCLUSIVE`다. 모든 필수 경계를 확인한 범위에서만 `PASS`다. JSON과 JUnit을 내려받을 수 있다.

수정 후 새 `build`로 다시 등록하고 정책을 확인한다. 이전 실행을 기준으로 선택해 새 검사를 수행한다. 앱 빌드를 제외한 정책·자료·관측 계약·계정·질문·설정과 초기 상태가 같고 앞뒤 모두 완전할 때만 비교한다. `not_observed`는 이 재검사에서 이전 위반이 관찰되지 않았다는 뜻이다. 같은 빌드를 반복하거나 비교가 보류된 경우 CI 성공으로 사용하지 않는다.

## 반복 검사와 팀

- 시간 간격은 1시간, 6시간, 하루, 일주일이다. 예약은 서버가 요청을 대기열에 넣는 기능이다. 앱이 실행 중이어야 한다. `python -m redrag.sdk.suite myapp:checks $project serve --case handbook --limit 6 --minutes 360`은 최대 6회 또는 6시간까지 새 작업을 받는다. 한도 범위는 1~100회와 1~1,440분이다. 예약 중지 시 대기하는 해당 예약 요청을 취소한다.
- 팀의 실행 담당자는 이미 승인된 요청을 실행·취소할 수 있다. 조회자는 정책과 결과를 본다. 기기와 승인, 예산·결제, 공유는 소유자가 관리한다. 기존 사용자에게 발급한 초대는 24시간 동안 한 번 유효하다. 팀원에게 전달할 코드는 자동 발송하지 않는다. 보고서 하나만 공유하면 지정된 가입자가 최대 7일간 볼 수 있다. 해제한 뒤에도 이미 내려받은 파일은 남는다.
- **팀과 알림**에서 실행·복구·만료·지원 응답을 확인한다. **사용량과 지원**에서 실행·호출·토큰과 원화 추정치를 확인하고 이후 실행의 토큰 1,000개당 단가와 월 호출 상한을 설정한다. 미완료 실행에는 호출 상한을 예약한다. 이 기능은 등록한 확장 검사 경로에 적용되며 외부 모델 업체의 청구액과 다를 수 있다.
- 소유자가 승인된 사례에서 조회 전용 또는 실행 요청을 포함하는 CI 키와 GitHub Actions YAML을 발급한다. 키는 한 번만 표시하며 최대 30일 유효하다. YAML은 `workflow_dispatch`로 실행한다. 로컬 사이트는 같은 컴퓨터에서 격리한 전용 실행기에 `redrag-local` 라벨과 `REDRAG_CA_FILE` 공개 인증서 경로를 설정한다. `REDRAG_CI_TOKEN`은 저장소의 Actions 비밀값에만 넣는다. [실행기 지정 방법](https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/use-in-a-workflow)과 [비밀값 관리](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)를 따른다. 신뢰하지 않는 코드를 이 실행기에서 실행하지 않는다.
- 생성한 명령과 SDK의 결과 코드 0은 기준 충족, 1은 확인된 위반, 2는 실행 불가·확인 부족·비교 보류를 뜻한다. 앱의 `serve`는 직접 실행한다. 실서버 운영, 청구와 백업은 [운영 안내](RELEASE_LOCAL.md)를 참고한다.

## 테스트 케이스 일괄 등록과 단계별 위반 위치

`from redrag.sdk.suite import load_cases`를 사용하면 CSV·TSV·JSON·JSONL 파일이나 사전 목록에서 `Case` 목록을 한 번에 구성할 수 있다. `normal`·`focus`·`fixture`는 `문서ID:버전` 형식 또는 `normal_doc`·`normal_version` 분리 열을 지원한다.

- **독립 정책 원칙**: 케이스 파일에 `permission`, `permissions`, `allowed`, `is_allowed`, `expected_verdict`, `verdict`, `policy`, `rules` 같은 정답·권한 열이 포함되면 `policy_not_allowed_in_cases`로 거부한다. 문서 접근권한은 웹의 독립 권한표에서만 승인한다.
- **상태 변경 검사**: `F3`·`F5`·`F6`은 `controls`에 단일 `Control` 또는 케이스명·참조명 매핑을 전달해야 한다.
- **단계별 위반 위치 보기**: 웹의 검사 보고서에는 각 요청의 `인증 → 검색 후보 → 권한 뒤 전달 → 캐시 → 모델 입력 → 원문 · 인용 → 최종 응답` 경계를 순서대로 표시해 어느 단계에서 위반이나 관측 누락이 발생했는지 바로 확인할 수 있다. 검색 후보만으로는 위반을 판단하지 않으며 누락된 경계는 `미기록` 또는 `미확인`으로 구분한다.
