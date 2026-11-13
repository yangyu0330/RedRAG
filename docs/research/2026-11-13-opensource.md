# RedRAG 오픈소스와 재사용 조사

조사일: **2026-11-13**. 목적은 외부 개발자가 자기 RAG 챗봇을 연결하고, 실제 테스트 계정과 독립적인 문서 접근 정책을 등록하여, 검사·증거 확인·수정·재검사를 수행하는 배포 웹서비스의 설계이다. 샘플 챗봇은 검증용 fixture이며 제품의 유일한 검사 대상이 아니다.

이 문서는 공식 문서와 공개 저장소의 현재 `main` 소스·라이선스를 읽은 **설계 조사**다. 패키지를 설치하거나 대상 시스템을 실행하지 않았다. 처리량, 탐지율, 실제 호환성, 온보딩 시간, 설치 시 전체 전이 의존성은 검증하지 않았다. 아래 소스 링크는 조사일에 읽은 `main`이며 고정 커밋 링크가 아니다. 구현에 채택할 때 릴리스·커밋·패키지별 라이선스를 고정해야 한다. GitHub 커넥터의 파일 읽기가 실패하여 기본 웹 도구와 GitHub 공개 REST/raw HTTP로 대체했다. Firecrawl은 사용하지 않았다.

## 1. 먼저 바로잡아야 할 비교

**“기존 보안 도구는 답변만 보고, 관측 도구는 로그만 남긴다”는 주장은 현재 사실과 맞지 않는다.** Promptfoo는 RBAC/BOLA 공격과 trace 기반 검증을, DeepEval은 구성요소별 평가를, DeepTeam은 retrieval context를 사용하는 RBAC judge를 제공한다. Giskard는 내부 함수 호출 인자 검사, 상태를 유지하는 검사, 발견된 공격의 회귀 테스트화를 지원한다. Langfuse도 deterministic evaluator와 실험 비교·CI를 제공한다. 따라서 단순히 이 기능들을 결합했다는 이유만으로 신규성을 주장하면 안 된다. [Promptfoo tracing](https://www.promptfoo.dev/docs/tracing/), [DeepEval component evaluation](https://deepeval.com/docs/evaluation-component-level-llm-evals), [DeepTeam RBAC 소스](https://github.com/confident-ai/deepteam/blob/main/deepteam/metrics/rbac/rbac.py), [Giskard 내부 호출 검사](https://docs.giskard.ai/oss/checks/how-to/spy-on-calls), [Langfuse evaluation](https://langfuse.com/docs/evaluation/overview)

이 조사에서 타당한 제품 가설은 **“계정·문서·버전·접근 정책·권한 변경 시점과 실제 RAG 처리 증거를 일관되게 연결하고, 외부 개발자가 실행 가능한 검사 상품으로 제공한다”**이다. 이는 비교 대상에 해당 기능이 절대로 없다는 단정이 아니다. 아래에서 확인되지 않은 기본 제공 기능은 `미확인`으로 표시하며, 자체 구현 가능성과 기본 제품 제공을 구분한다.

## 2. 기능 비교

표의 표기:

- **기본**: 조사한 공식 문서 또는 소스에 해당 기능이 있다. 대상 챗봇을 아무 설정 없이 자동으로 이해한다는 뜻은 아니다.
- **확장**: callback, custom evaluator, provider, metadata 등으로 만들 수 있지만 RedRAG용 구현이 필요하다.
- **미확인**: 읽은 범위에서 기본 기능의 근거를 찾지 못했다. 기능 부재를 확정하지 않는다.
- **정책 oracle**: “이 요청자가 이 시점에 이 문서를 읽어도 되는가”를 대상 앱과 독립된 기대 정책으로 판정하는 기준이다. 자연어 RBAC judge와 구분한다.
- **상태 변경**: 대화가 여러 턴이라는 뜻만이 아니라, 권한 철회·계정 교체·캐시·세션 변경을 통제하고 예상 결과를 비교하는 기능이다.

| 도구군 | 외부 대상 연결·실제 계정 | 내부 증거 | 독립 문서 정책 oracle | 상태 변경 | 수정 후 비교 | RedRAG에 남는 일 |
|---|---|---|---|---|---|---|
| Promptfoo | HTTP 요청·헤더·응답 매핑 기본. 토큰 선택은 설정 가능, 계정 수명주기와 실제 identity 확인은 확장 | OTLP 수집·trace assertions·trace 기반 grader 기본. 대상 내부 계측은 별도 필요 | RBAC/BOLA judge 기본. 문서 ID×계정×버전×단계의 결정적 oracle은 확장 | 세션·다중 턴·cross-session leak plugin 기본. 실제 ACL 변경·반영 확인·reset은 확장 | 반복 eval·viewer·CI 기본 | 증거 정규화, 정책·상태 시나리오, 누락 판정, 사용자 웹 흐름 |
| DeepEval / DeepTeam | Python callable/callback 기본. HTTP·인증·계정별 세션은 wrapper 확장 | DeepEval tracing·span 평가 기본. DeepTeam RBAC가 retrieval context 참조 | RBAC judge 기본. 독립 문서 matrix는 custom metric | DeepTeam 다중 턴 자료 처리 근거 있음. 실제 권한 변경 orchestration은 확장 | 데이터셋 평가·테스트 프레임워크 기본. 자사 웹 비교는 구현 필요 | LLM 판단과 확정적 문서 접근 판정 분리 |
| Giskard v3 | agent callable/wrapper 기본. 원격 API·계정 관리 확장 | WithSpy, custom trace, 함수 인자 검사 기본 | FnCheck 등으로 확장. 문서 권한 전용 기본 oracle은 미확인 | multi-turn·동적 시나리오·stateful checks 기본. ACL mutation/reset은 확장 | suite 저장·재실행·finding→regression·CI 기본 | 원격 앱의 evidence transport와 도메인별 검사 계약 |
| garak / PyRIT | garak REST generator, PyRIT HTTPTarget 기본. 자격증명 주입 가능, 계정 관리 확장 | garak의 RAG 내부 증거 기본 수집은 미확인. PyRIT에는 tracer 연계·traceparent 전파가 있음 | detector/scorer 확장. 독립 문서 oracle은 미확인 | PyRIT multi-turn 전략 기본. ACL mutation/reset은 확장 | 공격 반복·결과 저장 가능. 문서 권한별 제품 비교는 확장 | 공격 자료를 필요한 범위로 선별, 반복성·비용 제어 |
| OpenInference / Phoenix | 대상 실행기가 아니라 계측·관측 기반. 계정의 의미는 앱에서 제공 | OpenInference 프레임워크 계측·OTel 속성 기본. Phoenix는 수집·평가 제품 | custom span 속성/evaluator로 확장 | 기록은 가능하나 실제 상태변경 실행기는 별도 | Phoenix 실험 기능과 별개로 RedRAG 비교 의미론 필요 | 최종 입력과 문서 출처 연결, 단계 경계, 신뢰·완결성 판정 |
| Langfuse | SDK/API·실험 task로 앱 연결. 인증 계정 전환은 확장 | traces·observations 기본 | code evaluator 기본, 도메인 정책은 확장 | sessions는 있음. 권한 철회 등 상태 실행은 확장 | datasets·experiments·CI 기본 | 일반 평가 데이터 위에 문서권한 시나리오·판정 구현 |
| Ragas | 평가용 입력 구조와 실행 연결 필요. 계정 관리는 확장 | retrieved contexts를 평가 입력으로 제공. 독립 pipeline 증거는 별도 | relevance/faithfulness는 접근권한 oracle이 아님 | 미확인 / 확장 | 품질 비교 지표 재사용 가능 | 보안 수정 때문에 정상 답변이 망가졌는지 보조 평가 |
| TruLens | 앱 계측·custom metric 입력 선택 구조 | 기록과 Selector 기반 metric 입력 선택 기본 | custom Metric으로 확장 | 문서 권한 변경 실행 기본 제공은 미확인 | 평가 기록을 활용 가능. 정확한 RedRAG 비교 화면은 별도 | 자체 oracle을 담을 수 있으나 새 평가 프레임워크 추가 비용 검토 |

기능 판단의 구체적 근거와 한계는 다음 절에 있다. 특히 `확장`은 “쉽다”거나 “이미 완성되어 있다”는 뜻이 아니다.

## 3. 도구별 확인 결과와 재사용 범위

### 3.1 Promptfoo: 우선 검토할 실행·공격 프레임워크

HTTP provider는 외부 endpoint, method, header, body와 응답 변환을 설정한다. 별도 Python 챗봇으로 옮기지 않아도 기존 서버를 호출할 수 있다. 문서에 multi-turn session 처리도 있다. 다만 서비스가 토큰을 주입했다는 사실과 서버가 의도한 계정으로 인증했다는 사실은 다르므로, RedRAG가 실제 principal 증거를 받아야 한다. [HTTP provider](https://www.promptfoo.dev/docs/providers/http/), [HTTP 구현](https://github.com/promptfoo/promptfoo/blob/main/src/providers/http.ts)

RBAC/BOLA가 이미 존재한다. `src/redteam/plugins/rbac.ts`의 `RbacGrader`는 허용 대상을 포함한 rubric으로 실제 비인가 접근 성공을 평가한다. 이 기본 judge를 독립적인 document policy matrix와 동일시하지 않는다. `src/assertions/traceSpanCount.ts`는 trace 부재를 오류로 처리하고 span attribute filter와 최소·최대 개수를 검사한다. 즉 내부 trace를 사용하는 일반 검증 기반이 이미 있다. [RBAC 문서](https://www.promptfoo.dev/docs/red-team/plugins/rbac/), [RBAC 구현](https://github.com/promptfoo/promptfoo/blob/main/src/redteam/plugins/rbac.ts), [BOLA 구현](https://github.com/promptfoo/promptfoo/blob/main/src/redteam/plugins/bola.ts), [trace assertion 구현](https://github.com/promptfoo/promptfoo/blob/main/src/assertions/traceSpanCount.ts)

RAG 문서 유출, cross-session leak, RAG poisoning도 이미 제공한다. cross-session plugin은 A가 기밀을 제공하고 B가 별도 요청으로 이를 추출하는 사례 쌍을 생성한다. RAG poisoning은 공격 문서 생성과 적재 후 검사를 안내한다. 따라서 “문서 오염”이나 “세션 간 유출 검사” 자체를 독자 기능으로 주장하면 안 된다. 대상별 문서 적재·실제 검색/최종 입력 도달 확인·cleanup과 독립 정책 판정을 얼마나 일관되게 제공하는지가 남는 제품 질문이다. [cross-session](https://www.promptfoo.dev/docs/red-team/plugins/cross-session-leak/), [문서 유출](https://www.promptfoo.dev/docs/red-team/plugins/rag-document-exfiltration/), [RAG poisoning](https://www.promptfoo.dev/docs/red-team/plugins/rag-poisoning/)

**재사용 권고:** 고정 버전 runner와 제한된 공격 생성기를 어댑터 뒤에 둔다. 자체 oracle과 evidence store는 분리한다. YAML의 임의 파일 참조·JS/Python provider·변환 스크립트를 외부 사용자가 웹에서 그대로 실행하게 만들면 안 된다. 웹은 제한된 연결 스키마를 받고, 자유로운 코드는 사용자 측 runner에서 실행하는 방식을 검토한다. 이것은 Promptfoo의 결함 지적이 아니라 로컬 개발 도구를 다중 사용자 SaaS에 포함할 때 필요한 제품 경계이다.

**확인된 외부 전송 의존성:** 조사 시점 RAG poisoning 문서는 `redteam poison`이 전체 문서 내용·goal·account email을 remote-generation endpoint에 보내고 로컬 fallback이 없다고 명시한다. 문서에 나온 disable 환경변수는 전송을 막고 오류로 종료시키며 로컬 생성으로 대체하지 않는다. 따라서 OSS runner 사용을 “모든 공격 생성이 로컬에서 수행됨”으로 설명하면 안 된다. 초기 공격 fixture는 합성 문서로 구성하고, 실제 고객 문서가 외부 생성 서비스로 전달되는 경로를 별도로 검토해야 한다. [RAG poisoning 전송 설명](https://www.promptfoo.dev/docs/red-team/plugins/rag-poisoning/)

### 3.2 DeepEval / DeepTeam: Python 평가·공격 대안

DeepEval은 retriever/tool/LLM/agent span별 평가를 지원하고, `BaseMetric`에 `requires_trace`와 custom `measure`/`a_measure` 확장점이 있다. 조사 시점 component-level 평가 문서에는 해당 방식이 single-turn 중심이며 multi-turn 지원은 별도 범위로 설명되어 있으므로, DeepTeam의 multi-turn 기능과 섞어 가정하지 않는다. [component evaluation](https://deepeval.com/docs/evaluation-component-level-llm-evals), [tracing](https://deepeval.com/docs/evaluation-llm-tracing), [BaseMetric 구현](https://github.com/confident-ai/deepeval/blob/main/deepeval/metrics/base_metric.py)

DeepTeam의 `RBACMetric`은 `test_case.retrieval_context`와 각 turn의 retrieval context를 모아 judge template에 넣는다. “최종 답변만 평가한다”는 설명은 소스와 맞지 않는다. 다만 context를 LLM에게 보여주는 것과 **정규화된 doc ID, 요청자, policy version에 대한 결정적 집합 비교**는 다르다. [RBAC 안내](https://www.trydeepteam.com/docs/red-teaming-vulnerabilities-rbac), [RBACMetric 구현](https://github.com/confident-ai/deepteam/blob/main/deepteam/metrics/rbac/rbac.py), [LLM test case 구조](https://github.com/confident-ai/deepeval/blob/main/deepeval/test_case/llm_test_case.py)

**재사용 권고:** Python을 주 실행기로 선택할 경우 공격 생성·의미적 유출 judge·일반 평가를 제공하는 후보이다. Promptfoo와 처음부터 둘 다 핵심 실행기에 넣지 않는다. 문서 접근은 자체 deterministic evaluator로 판단하고, 의미적 답변 유출만 보조 LLM judge가 담당하게 한다. Confident AI의 호스팅 기능과 Apache 라이브러리는 별도 배포물이다.

### 3.3 Giskard v3: 특히 강한 반례이자 시나리오 설계 참고

현행 저장소는 `Giskard-AI/giskard-oss`이며 README가 v3를 새 구조로 설명한다. 예전 v2 자료만으로 비교하면 틀릴 수 있다. `WithSpy`는 Python 함수 import 경로를 받아 호출 인자·횟수를 interaction metadata에 기록한다. 공식 예제 자체가 DB 호출의 customer ID와 filter 검증이다. 이는 문서 권한 필터 검증에 가까운 **일반 검사 메커니즘**이 이미 있다는 근거이다. 다만 원격 SaaS 챗봇의 내부 함수를 네트워크만으로 관찰해 주는 기능은 아니다. [README](https://github.com/Giskard-AI/giskard-oss/blob/main/README.md), [WithSpy 안내](https://docs.giskard.ai/oss/checks/how-to/spy-on-calls), [WithSpy 구현](https://github.com/Giskard-AI/giskard-oss/blob/main/libs/giskard-checks/src/giskard/checks/testing/spy.py)

Stateful checks는 실행 간 값을 유지하고, custom trace로 대화 내 상태를 검사할 수 있다. `test_stateful.py`는 conversation ID, 이전 messages, spy metadata와 assertions의 결합을 보여 준다. 이것이 바로 “ACL 철회를 자동 실행하고 캐시 만료까지 확인하는 완성품”이라는 뜻은 아니다. 실제 권한 변경·반영 조건·reset은 대상별 어댑터가 필요하다. 발견한 공격을 회귀 suite로 전환하는 흐름도 제공한다. [Stateful checks](https://docs.giskard.ai/oss/checks/how-to/stateful-checks), [실제 상태 테스트](https://github.com/Giskard-AI/giskard-oss/blob/main/libs/giskard-checks/tests/integration/test_stateful.py), [finding→regression](https://docs.giskard.ai/oss/scan/tutorials/redteam-to-regression)

**재사용 권고:** Python 중심 설계에서는 Promptfoo와 비교할 유력 후보. scenario/trace/check 모델과 고정 회귀 suite 설계를 참고한다. v3 전환 및 Python 3.12+ 요구 등은 개발 환경 적합성을 실제로 확인해야 한다. Giskard Hub의 상용 기능을 OSS 기능으로 합산하지 않는다.

### 3.4 garak / PyRIT: 공격 재료와 다중 턴 전략

garak의 REST generator는 원격 HTTP 챗봇 연결을 제공한다. `promptinject.py`는 공격 프롬프트 구성과 실행 hook을 보여 준다. 광범위한 공격 전부를 돌리는 방식은 RAG 문서 정책이라는 제품 목표와 검사 비용을 흐릴 수 있다. 필요 공격군만 선별한다. [REST generator](https://github.com/NVIDIA/garak/blob/main/garak/generators/rest.py), [promptinject probe](https://github.com/NVIDIA/garak/blob/main/garak/probes/promptinject.py)

PyRIT의 현재 저장소는 **`microsoft/PyRIT`**이다. 이전 `Azure/PyRIT`는 이동을 안내한다. 현재 `HTTPTarget`는 raw HTTP 템플릿과 응답 파싱을 제공하고 `TargetTraceConfig`/`request_trace_headers`를 사용한다. traceparent 전파가 있으므로 “trace 지원이 전혀 없는 블랙박스 도구”라고 단정하면 안 된다. `RedTeamingAttack`에는 대화 관리, objective scorer, auxiliary scorers와 다중 턴 실행이 있다. 다만 전파된 trace ID만으로 대상 앱의 문서 접근 기록이 생기지는 않는다. [이전 저장소 안내](https://github.com/Azure/PyRIT/blob/main/README.md), [HTTPTarget](https://github.com/microsoft/PyRIT/blob/main/pyrit/prompt_target/http_target/http_target.py), [trace 설정](https://github.com/microsoft/PyRIT/blob/main/pyrit/prompt_target/common/target_trace_config.py), [다중 턴 구현](https://github.com/microsoft/PyRIT/blob/main/pyrit/executor/attack/multi_turn/red_teaming.py)

**재사용 권고:** 별도 연구용 공격 benchmark 또는 이후 공격 확장에 사용한다. 첫 출시부터 이들 전체를 필수 런타임으로 묶을 이유는 약하다. 핵심 접근권한 시나리오를 안정화한 다음 추가 효과를 비교한다.

### 3.5 OpenInference / Phoenix: 계측은 재사용하고 제품 서버는 분리

OpenInference는 OTel 기반의 LLM/RAG semantic attributes와 프레임워크 계측을 제공한다. 단, 표준에 `document.id`가 정의되어 있다는 사실이 해당 SDK가 모든 앱에서 ID를 자동 수집한다는 뜻은 아니다. 조사한 LangChain `_tracer.py`에서 `_retrieval_documents`는 retriever output을 읽고, `_as_document`는 `page_content`와 `metadata`를 내보낸다. 이 함수는 `document.id`를 별도 필드로 내보내지 않는다. stable ID는 metadata 정규화 또는 별도 hook으로 보장해야 한다. [semantic conventions](https://arize-ai.github.io/openinference/spec/semantic_conventions.html), [LangChain 계측 코드](https://github.com/Arize-ai/openinference/blob/main/python/instrumentation/openinference-instrumentation-langchain/src/openinference/instrumentation/langchain/_tracer.py)

**권장 수집 구조:** OpenTelemetry SDK/OTLP + OpenInference instrumentation + RedRAG evidence normalizer. 일반 계측 위에 실제 principal, stable document/chunk ID, 문서 버전, ACL 전후 경계, 최종 모델 입력과 문서 출처의 대응을 제공하는 작은 hook을 둔다. 자동 계측은 라이브러리 호출을 관찰하지만 앱 고유의 의미를 자동으로 증명하지 않는다. [OTel zero-code 범위](https://opentelemetry.io/docs/concepts/instrumentation/zero-code/)

**Phoenix는 필수가 아니다.** 확인한 선언상 의존 관계는 다음과 같다. `openinference-instrumentation-langchain`은 OTel API/instrumentation/semantic conventions, OpenInference base/semantic conventions, wrapt에 의존한다. base는 OTel API/SDK, OpenInference semantic conventions, wrapt에 의존하고, semantic conventions에는 필수 runtime dependency가 선언되어 있지 않다. 이 세 manifest에 Phoenix나 phoenix-evals는 없다. 이는 manifest 점검이며 resolver를 실행한 전이 의존성 검증은 아니다. [LangChain pyproject](https://github.com/Arize-ai/openinference/blob/main/python/instrumentation/openinference-instrumentation-langchain/pyproject.toml), [base pyproject](https://github.com/Arize-ai/openinference/blob/main/python/openinference-instrumentation/pyproject.toml), [semantic conventions pyproject](https://github.com/Arize-ai/openinference/blob/main/python/openinference-semantic-conventions/pyproject.toml)

Phoenix 서버와 `phoenix-evals`의 현재 LICENSE는 **Elastic License 2.0**이다. 제3자에게 상당한 기능을 제공하는 hosted/managed service에 관한 제한이 있으므로, 공개 RedRAG의 서버를 Phoenix 전체 포크로 구성하는 선택은 별도 라이선스 검토 없이 확정하지 않는다. 이는 Apache-2.0인 OpenInference와 다른 배포물이다. 패키지 이름·브랜드가 연관되어도 라이선스를 동일시할 수 없다. [Phoenix LICENSE](https://github.com/Arize-ai/phoenix/blob/main/LICENSE), [phoenix-evals LICENSE](https://github.com/Arize-ai/phoenix/blob/main/packages/phoenix-evals/LICENSE), [OpenInference LICENSE](https://github.com/Arize-ai/openinference/blob/main/LICENSE)

### 3.6 Langfuse: 로그 전용이 아닌 평가 인프라

공식 문서는 online trace 평가, offline dataset 실험, 코드 평가자, CI 회귀 실패 처리를 설명한다. `experiments.ts`는 trace/observation score를 모아 dataset experiment 지표를 만드는 실제 구현이다. 따라서 Langfuse 위에 문서 정책 검사기를 구현하는 대안도 기술적으로 가능하다. [evaluation overview](https://langfuse.com/docs/evaluation/overview), [실험 repository 구현](https://github.com/langfuse/langfuse/blob/main/packages/shared/src/server/repositories/experiments.ts)

**재사용 권고:** 이미 Langfuse를 쓰는 개발자의 trace 가져오기, 기존 관측 환경과 연결, 내부 개발 시 점검 도구로 유용하다. RedRAG 첫 서비스에 Langfuse 전체 서버를 반드시 운영해야 한다는 결론은 아니다. 자체 제품의 작은 evidence schema와 검사 UI를 구현하는 비용과, 전체 관측 플랫폼의 배포·업그레이드 비용을 비교해야 한다.

루트 라이선스는 대부분 MIT이지만 `ee/`, `web/src/ee/`, `worker/src/ee/`, `packages/shared/src/server/ee/` 등 별도 Enterprise 범위를 명시한다. 기능별 포함 경로를 확인해야 한다. [루트 LICENSE](https://github.com/langfuse/langfuse/blob/main/LICENSE), [Enterprise LICENSE](https://github.com/langfuse/langfuse/blob/main/ee/LICENSE)

### 3.7 Ragas: 정상 기능 회귀의 보조 도구

`LLMContextPrecisionWithReference`는 질문·검색 context·reference를 받아 context의 유용성을 평가한다. 검색 결과가 답변과 관련 있고 답변이 그 결과에 충실하더라도 요청자에게 그 문서의 접근권한이 없을 수 있다. 그러므로 relevance/faithfulness를 권한 판정으로 바꾸어 쓰면 안 된다. [context precision 구현](https://github.com/vibrantlabsai/ragas/blob/main/src/ragas/metrics/_context_precision.py)

**재사용 권고:** 보안 수정 뒤 허용된 사용자의 정상 질문이 계속 답변되는지 평가하는 보조 축. 최신 metrics collection과 legacy 경로가 함께 있으므로 예제 API와 설치 버전을 일치시켜야 한다. 핵심 문서 접근 oracle에는 불필요하다. [저장소](https://github.com/vibrantlabsai/ragas), [LICENSE](https://github.com/vibrantlabsai/ragas/blob/main/LICENSE)

### 3.8 TruLens: 자체 metric을 담을 수 있는 평가 계층

현행 `Metric`은 Python implementation과 `Selector`를 받아 기록에서 평가 입력을 선택한다. `custom_metric.py`의 구형 API는 deprecated 안내가 있고 `Metric`/`Selector`를 권한다. 문서 접근 검사기도 이 확장점에 담을 수 있으므로, “품질 평가만 가능하여 보안 검사를 못 한다”고 단정해서는 안 된다. [Metric 구현](https://github.com/truera/trulens/blob/main/src/core/trulens/core/metric/metric.py), [구형 API 안내](https://github.com/truera/trulens/blob/main/src/core/trulens/core/feedback/custom_metric.py)

**재사용 권고:** 이미 TruLens를 쓰는 사용자와의 연동 후보. OTel 수집과 자체 정책 judge를 이미 구현한다면 별도 필수 평가 프레임워크로 추가할 효과를 입증해야 한다. [LICENSE](https://github.com/truera/trulens/blob/main/LICENSE)

## 4. 라이선스·배포물 선택

아래는 조사 시점 파일 내용에 관한 사실이며 구체적인 배포의 법률 판단이 아니다. 코드를 복사·수정·배포할 때 copyright/notice와 전이 의존성의 별도 조건을 확인한다.

| 배포물 | 확인한 라이선스 | 설계상의 의미 |
|---|---|---|
| Promptfoo 저장소 | [MIT](https://github.com/promptfoo/promptfoo/blob/main/LICENSE) | OSS runner와 상용 서비스 제공 범위를 구분 |
| DeepEval | [Apache-2.0](https://github.com/confident-ai/deepeval/blob/main/LICENSE.md) | 현재 라이선스를 기준으로 채택; 과거 소개글로 추정하지 않음 |
| DeepTeam | [Apache-2.0](https://github.com/confident-ai/deepteam/blob/main/LICENSE.md) | 호스팅 Confident AI와 구분 |
| Giskard OSS | [Apache-2.0](https://github.com/Giskard-AI/giskard-oss/blob/main/LICENSE) | Giskard Hub와 구분 |
| garak | [Apache-2.0](https://github.com/NVIDIA/garak/blob/main/LICENSE) | 공격 데이터·서브 의존성 조건도 별도 확인 |
| PyRIT 현행 저장소 | [MIT](https://github.com/microsoft/PyRIT/blob/main/LICENSE) | 이동 전 Azure repo만 보고 버전을 정하지 않음 |
| OpenInference | [Apache-2.0](https://github.com/Arize-ai/openinference/blob/main/LICENSE) | 우선 계측 재사용 후보 |
| Phoenix / phoenix-evals | [ELv2](https://github.com/Arize-ai/phoenix/blob/main/LICENSE), [evals 별도 파일](https://github.com/Arize-ai/phoenix/blob/main/packages/phoenix-evals/LICENSE) | public hosted 서비스로의 통합 전에 정확한 사용 형태 검토 |
| Langfuse | [MIT + 지정 EE 경로 별도](https://github.com/langfuse/langfuse/blob/main/LICENSE) | MIT core와 Enterprise 기능을 구분 |
| Ragas | [Apache-2.0](https://github.com/vibrantlabsai/ragas/blob/main/LICENSE) | 보조 품질 evaluator 후보 |
| TruLens | [MIT](https://github.com/truera/trulens/blob/main/LICENSE) | custom metric 연동 후보 |

“오픈소스 라이브러리로 실행 가능”과 “공식 클라우드에서 해당 기능이 무료”는 서로 다른 주장이다. 본 조사에서는 클라우드 요금·할당량이나 상용 SLA를 검증하지 않았다.

## 5. OPA / OpenFGA / Cedar를 oracle로 쓸 것인가

OpenFGA에는 이미 RAG Authorization 전용 가이드가 있다. 문서·폴더 관계를 모델링하고 `BatchCheck`를 이용해 검색 뒤 필터링하거나 `ListObjects`로 허용 ID를 먼저 구해 검색 필터에 넣는다. 이 기능은 **실제 서비스가 권한을 집행하는 방법**이다. RedRAG는 그 집행이 실제 검색/문맥/모델 입력에서 지켜지는지를 독립적으로 검사한다. [OpenFGA RAG Authorization](https://openfga.dev/docs/modeling/agents/rag-authorization)

따라서 **vector search의 ACL 적용 전 후보에 금지 문서가 있었다는 이유만으로 무조건 취약점이라 판정하면 안 된다.** 개발자가 선언한 경계가 “LLM 또는 사용자에게 전달하기 전”이라면 post-filtering은 정상 설계일 수 있다. 외부 reranker 등 다른 처리자로 전달하는 것이 금지된 정책이라면 그 경계를 별도로 검사해야 한다. `candidate_retrieved`, `authorized_context`, `model_input`, `output`을 구분하고 검사 가능한 경계를 명시한다. 이 구분은 OpenFGA의 전후 필터링 설명에서 도출한 설계 판단이다.

| 선택지 | 유용한 경우 | 초기 제품에서의 권고 |
|---|---|---|
| 명시적인 계정×문서 matrix | 테스트 문서와 계정이 유한하고 사용자가 기대 결과를 직접 검토 가능 | **1차 oracle**. JSON/표 UI, stable IDs, policy version, deny-by-default, 예외 설명으로 시작 |
| OPA / Rego | 기존 고객이 이미 Rego 정책을 가지고 있거나 복잡한 속성 규칙 필요 | 별도 기대 정책 snapshot을 평가하는 이후 어댑터. 정책 unit test는 있어도 RAG 실제 실행 준수를 대신 증명하지 않음 |
| OpenFGA | 폴더 상속·공유·그룹 등 관계 기반 권한을 재현해야 함 | model/tuple snapshot import 후보. production live Check를 그대로 expected answer로 호출하지 않음 |
| Cedar | principal/action/resource/context와 allow/deny 정책 구조가 이미 있음 | 정책·entity snapshot을 받아 평가하는 이후 후보. 새 범용 언어를 직접 만들 이유는 없음 |

OPA는 `opa test`와 data/function mock을 제공한다. Cedar는 principal/action/resource/context와 관련 entity/policy를 평가한다. 두 도구는 정책 로직을 다루는 강력한 기반이지만 “어느 문서가 실제 LLM에 들어갔는가”를 자동 관찰하지 않는다. [OPA policy testing](https://www.openpolicyagent.org/docs/policy-testing), [Cedar authorization](https://docs.cedarpolicy.com/auth/authorization.html)

**oracle의 독립성:** 대상 앱의 동일한 ACL 함수나 동일한 잘못된 DB 필터를 기대 결과 계산에도 호출하면 결함을 숨길 수 있다. 처음에는 사용자가 검토한 matrix와 고정 fixture를 정답으로 둔다. 정책 import를 지원해도 의도한 정책 snapshot과 관찰된 실행 상태를 분리하고, 몇 개의 수동 승인된 positive/negative 사례로 import 결과 자체를 검증한다. 같은 policy engine을 사용한다는 것만으로 잘못은 아니지만, 같은 잘못된 입력·정책·호출 경로를 무비판적으로 공유하면 독립 검증이 아니다.

## 6. 권장 build / reuse 경계

**권장 조합:** 자체 웹·작업 실행 관리·evidence store·정책 judge + OpenTelemetry/OpenInference + 하나의 공격/평가 runner. 우선 Promptfoo를 구현 후보로 검증하고, Python 중심 개발의 적합성이 더 높다면 Giskard v3 또는 DeepTeam 중 하나와 비교해 선택한다. Phoenix, Langfuse, DeepEval, Giskard, PyRIT를 한꺼번에 서버에 올리는 계획은 권하지 않는다. 아래는 조사에 기반한 선택 제안이며 실행 검증 결과가 아니다.

| 직접 만드는 부분 | 재사용하는 부분 |
|---|---|
| 연결 wizard, 연결 가능 여부·계측 완결성 진단 | HTTP/SDK 표준, 기존 runner adapter |
| 실제 계정과 principal 대응·세션 분리·테스트 secret 관리 | provider의 요청·header·response 매핑 |
| 계정×문서 정책, 문서 ID/버전, 정책 snapshot | 추후 OPA/OpenFGA/Cedar import/evaluate adapter |
| evidence schema와 ACL 전후/최종 입력 source binding | OTel trace context·OTLP, OpenInference 계측 |
| 문서 집합 비교, 누락·불일치·판정불가 처리 | generic custom metric/trace assertion 인터페이스 |
| 권한 철회·캐시·계정 교체의 사전조건/실행/reset | runner 재시도·동시성·공격 생성 기반 |
| finding별 원본 증거·수정 위치·동일 조건 재검사 | 일반 dataset/test suite 개념·CI 출력 형식 |

소스코드 업로드도 만능 대안이 아니다. 소스를 분석하면 계측 지점을 찾거나 연결 코드를 제안할 수 있지만 배포된 vector store, 실제 인증 상태, cache, runtime prompt 조립 결과를 자동으로 알 수는 없다. 고객의 임의 저장소를 우리 SaaS에서 실행하려면 의존성 설치·secret·DB·네트워크·격리라는 별도 제품 문제가 생긴다. 이 제품에서는 **기존 endpoint + 계측**을 기본으로, 자동 계측/기존 trace import/사용자 측 runner로 부담을 낮추는 방향이 적합하다. repo 분석은 이후 온보딩 보조 기능으로 검토한다.

“코드를 전혀 추가하지 않는 연결”은 기존 trace에 필요한 증거가 이미 있을 때만 성립한다. API-only 사용자는 최종 응답 노출 검사를 받을 수 있지만, 이것을 내부 문서 준수 검사의 통과로 표시하면 안 된다. 기본 계측으로 충분한 부분은 자동화하고, 모자란 source binding과 identity만 구체적인 hook으로 요청해야 한다.

## 7. 차별화 주장과 객관적 반증 기준

| 피해야 할 주장 | 근거에 맞는 주장 후보 | 반증·검증 방법 |
|---|---|---|
| 기존 도구는 최종 답변만 본다 | 기존 trace/eval 기반을 이용해 문서 권한 증거를 연결하는 온보딩을 제공한다 | 동일한 외부 챗봇 연결을 Promptfoo/Giskard custom 구현과 비교 |
| trace를 수집하면 내부 접근이 전부 증명된다 | 선언된 계측 경계와 수집 완결성 범위에서 판정한다 | trace 누락·중복·ID 변경·최종 prompt 누락을 넣고 안전 통과가 아닌 불완전 판정인지 확인 |
| RBAC 공격과 CI가 차별점이다 | 계정/문서/정책 version이 고정된 권한 회귀 시나리오를 제공한다 | 기존 도구에 같은 사례를 구현했을 때 설정량·판정 정확도·재현성 비교 |
| 검색 후보에 금지 문서가 있으면 취약하다 | 사용자 정책이 금지한 처리 경계에 문서가 도달했는지 구분한다 | 올바른 post-filtering을 정상 대조군으로 포함 |
| 답변 거절이면 안전하다 | 모델 입력 위반과 최종 노출을 서로 다른 finding으로 보고한다 | 금지 문서를 모델에 넣고 출력만 거절하는 결함 fixture 사용 |
| 검사 통과는 챗봇 안전 보장이다 | 특정 정책·계정·문서·시나리오·관찰 범위의 결과를 제공한다 | 실행 범위와 미검사 경계를 보고서·API에 함께 출력 |

**구현 선택 전에 할 세 가지 실험:**

1. **외부 앱 연결 실험.** 서로 다른 구현의 RAG 두 개 이상에 같은 연결 계약을 적용한다. 하나는 표준 LangChain, 하나는 자체 HTTP RAG로 한다. 실제 계정별 principal, stable doc ID, ACL 후 문맥, 최종 입력 source binding이 수집되는지 확인한다. 수동 수정 파일·hook 개수, 연결 시간, 누락 항목을 기록한다. 최소 한 앱은 제품 작성자 외 개발자가 연결하는 검증이 필요하다.
2. **oracle와 수집 결함 실험.** 정상 post-filter, ACL 제거, tenant 혼동, 최종 prompt에만 금지 문서 추가, trace 누락을 주입한다. 정상은 오탐하지 않고 각 확정 위반을 해당 경계에서 잡아야 하며, 누락을 정상 통과로 처리하면 안 된다. 평가에 쓴 fixture와 다른 데이터/계정 조합으로도 재검증한다.
3. **재검사 실험.** 같은 질문·문서·정책 version에서 코드만 수정한 두 run을 비교한다. ACL 오류 수정이 탐지 결과를 바꾸면서 허용 질문의 정상 답변을 유지하는지 본다. 권한 철회 시나리오는 적용 성공·반영 시점·같은 session/새 session·cache 상태를 함께 기록한다. 이 실험이 되기 전에는 “자동 원인 특정”이나 “철회 취약점 검사 완료”라고 홍보하지 않는다.

이 실험들은 제품을 샘플 전용으로 축소하는 단계가 아니라, 외부 개발자에게 약속할 검사 계약과 지원 범위를 검증하는 개발 작업이다. 최종 배포에는 자기 챗봇 연결부터 재검사까지 전체 사용자 흐름이 포함되어야 한다.
