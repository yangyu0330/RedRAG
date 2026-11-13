# RAG 정책 검증 서비스: 상용서비스 조사와 비판 검토

조사 기준일: 2026-11-13. 담당 관점: 상용 제품 비교 및 독립 비판. 공식 제품 문서·API 문서를 읽은 조사이며, 유료 계정에 로그인하거나 제품을 설치·실행하여 비교한 실험은 아니다. 가격·시장 규모·탐지 성능 우위는 추정하지 않았다.

## 1. 비교 기준과 해석 원칙

고정된 제품 목표는 외부 개발자가 자기 RAG 챗봇의 문서 접근권한·문서 사용 정책을 검증하고, 위반 증거를 확인한 뒤 수정·재검사하는 배포 웹서비스다. 플랫폼 자체의 팀 RBAC와 검사 대상 RAG의 문서 읽기 권한은 다른 기능이다. 일반적인 콘텐츠 안전 정책, 문서의 사실성 평가, 사용자별 문서 접근 정책도 구분한다.

아래의 `확인`은 공개 공식 문서에 사용 절차나 인터페이스가 있다는 뜻이다. `사용자 정의`는 일반 확장 지점에서 구현할 수 있다는 뜻이며, 완성된 정책 검사 기능을 기본 제공한다는 뜻은 아니다. `미확인`은 조사한 공개 자료에서 확인하지 못했다는 뜻이다. 기능 부재, 기술적 불가능, 상용 계약 옵션의 부재를 뜻하지 않는다.

## 2. 직접적인 비교 대상 6개

| 서비스 | 외부 앱과 연결하는 방법 | 실행 기록·판정 | 공격·반복 검사 | RedRAG에 대한 의미 |
|---|---|---|---|---|
| Promptfoo Enterprise | UI에서 타깃·접속 정보·플러그인·전략을 구성하고 문서상 CLI로 실행·결과 업로드 | OpenTelemetry 수집, 기존 추적 서비스 연동, trace 기반 assertion·grading 확인 | RBAC 플러그인 및 red-team 전략 확인 | 가장 직접적인 비교 기준. trace와 권한 공격의 조합 자체를 신규 기능이라고 할 수 없음 |
| LangSmith | 계정·키, SDK/추적 연동, 애플리케이션 평가 함수와 데이터셋 | 코드·LLM·사람·pairwise evaluator, RAG 검색 문맥 평가, 실제 trace→dataset 확인 | 온라인/오프라인 평가와 반복·버전 비교 확인 | 정책 판정기와 시나리오를 사용자 정의하면 상당 부분을 대체 가능 |
| Langfuse Cloud | SDK/관측 연결, 데이터셋과 애플리케이션 실험 | 실제 trace 점수화, 코드 evaluator, 사용자 정의 score 확인 | 실험·CI 회귀 검사 확인 | 로그 저장만 하는 서비스가 아님. 기존 기록을 재사용할 후보이자 평가 UX 경쟁 대상 |
| Giskard Hub | API endpoint, 인증 헤더, Chat/Structured JSON Schema 및 대화 상태 필드 매핑 | 사용자 정의 체크, 검사 대화 기록, 사례 검토·수정 | 자동 adversarial scan, cross-session leak probe, evaluation 비교 확인 | 연결 화면·시나리오·수정 후 반복까지 이미 제품화. 단순 API 검사 사이트만으로는 약한 차별성 |
| Braintrust | SDK task/scorer, 사용자 인프라의 remote eval 서버, 문서상 sandbox 선택지 | 데이터셋·trace·코드 scorer 및 불변 experiment 결과 | CI/CD, 온라인 점수화, 실험 비교 확인 | 정책 evaluator를 이 위에 구성할 수 있어 대체 가능성이 높음. 독립 웹서비스 가치에는 별도 증명이 필요 |
| Cisco AI Defense | 외부 endpoint를 target으로, 테스트 설정을 profile로 저장하여 validation job 실행 | 개별 공격 결과와 runtime 보호 이벤트 확인 | 자동 validation, custom goals, multi-turn API 확인 | 타깃/프로필/실행 분리가 이미 상용 설계. runtime 콘텐츠 정책과 RAG 문서 ACL oracle을 혼동하면 안 됨 |

위 표의 근거와 제품별 미확인 범위는 아래 절에 명시한다. 이 표는 기능 수나 마케팅 등급으로 순위를 매긴 결과가 아니다.

## 3. 제품별 확인 근거와 설계 시사점

### C01. Promptfoo Enterprise

공식 Enterprise 안내는 타깃을 등록하여 접속·요청·응답 해석 정보를 설정하고, 공격 플러그인·전략을 고른 뒤 CLI 명령 또는 YAML로 실행하고 결과를 공유하는 흐름을 설명한다. 따라서 해당 문서만으로 모든 평가가 클라우드 UI 안에서 실행된다고 단정하지 않는다. [Running Red Teams](https://www.promptfoo.dev/docs/enterprise/red-teams/)

Tracing 문서는 OTLP receiver, 테스트별 trace 연결, trace-aware assertion, 내부 실행을 참고하는 grading·공격을 명시한다. `traceparent`로 실제 앱의 trace를 대응시키고 기존 tracing 서비스에서 가져오는 방법도 있다. 따라서 “Promptfoo는 최종 답변만 본다”는 비교는 틀리다. [Tracing](https://www.promptfoo.dev/docs/tracing/)

RBAC 플러그인은 역할에 따른 데이터·행동·권한 경계를 시험한다. 이것만으로 고객의 인증된 subject와 문서별 ACL 버전, 캐시 출처, 권한 회수 완료 시점을 독립 명세로 자동 대조하는 기능이 확인되는 것은 아니다. 그 묶음은 본 조사에서 기본 제공 여부 미확인이다. [RBAC Plugin](https://www.promptfoo.dev/docs/red-team/plugins/rbac/)

교차 세션 유출 플러그인과 RAG 문서 유출·오염 기능도 있다. 오염 문서는 생성 후 대상 지식베이스에 넣어야 하며, 실제 적재 방법은 대상 시스템에 달려 있다고 문서가 설명한다. 따라서 공격 문서 생성·다른 세션으로 재질문만으로도 독자성을 주장하기 어렵다. 실제 적재·검색·최종 입력 도달·상태 복구까지 증거로 연결하는 사용자 경험을 평가해야 한다. [Cross-Session Leak](https://www.promptfoo.dev/docs/red-team/plugins/cross-session-leak/), [RAG Document Exfiltration](https://www.promptfoo.dev/docs/red-team/plugins/rag-document-exfiltration/), [RAG Poisoning](https://www.promptfoo.dev/docs/red-team/plugins/rag-poisoning/)

설계 시사점: RedRAG는 충분히 설정한 Promptfoo와 비교해야 한다. 같은 계정·문서·질문·trace를 주고 사용자 정의 assertion과 상태 준비 코드를 허용한 기준선도 포함한다. 비교할 값은 기능 유무뿐 아니라 설정 시간, 추가 코드, 누락 증거 처리, 재현 가능한 수정 전후 비교다.

### C02. LangSmith

문서상 계정·API 키를 만든 뒤 데이터셋과 evaluator를 정의하고 애플리케이션을 실행하여 실험을 만든다. 코드 규칙, 사람 검토, LLM judge, pairwise 비교와 온라인·오프라인 평가가 있다. 실패한 실제 trace를 데이터셋에 추가하고 수정 버전을 평가하는 흐름도 설명한다. [Evaluation](https://docs.langchain.com/langsmith/evaluation)

RAG 평가 튜토리얼은 답변·검색 자료를 함께 평가하는 방법을 제공한다. 따라서 “로그만 수집한다”거나 “검색 과정을 평가할 수 없다”고 주장하지 않는다. [Evaluate a RAG application](https://docs.langchain.com/langsmith/evaluate-rag-tutorial)

사용자별 문서 정책이나 캐시·회수의 상태 전이는 사용자 정의 task/evaluator로 작성할 여지가 크다. 계정×문서 정책표와 final-context 출처의 완전성, 회수 시점까지 묶은 바로 사용 가능한 기본 workflow는 조사 범위에서 미확인이다. RedRAG가 그 작업을 대신 구성한다면 가치가 있을 수 있지만, 별도 서비스가 반드시 더 편하다는 증거는 아직 없다.

### C03. Langfuse Cloud

공식 문서는 실제 trace를 점수화하고 이를 데이터셋으로 옮겨 실험·회귀 검사를 수행하는 온라인·오프라인 흐름을 제공한다. CI 실험도 안내하므로 관측 전용 서비스로 축소해서 비교하면 안 된다. [Evaluation Overview](https://langfuse.com/docs/evaluation/overview)

코드 evaluator도 제공된다. 문서 정책이 구조화돼 있고 필요한 실행 자료가 있다면 결정적인 비교 규칙을 올리는 대안이 된다. [Code evaluators](https://langfuse.com/docs/evaluation/evaluation-methods/code-evaluators)

문서 접근 정책의 정답을 자동으로 알아내거나 캐시 출처·권한 회수 반영을 무설정으로 관찰한다는 근거는 본 조사에서 확인하지 못했다. 이 부재를 제품 미지원으로 일반화하지 않는다. RedRAG는 원본 trace와 독립 정책을 연결하는 부분에 집중하고, 이미 있는 관측 플랫폼을 처음부터 복제하지 않는 편이 합리적이다.

### C04. Giskard Hub

Setup 문서는 API endpoint·인증 헤더·연결 테스트, Chat/Structured 모드의 JSON Schema, 이전 응답에서 세션 값을 다음 요청으로 옮기는 매핑을 설명한다. 비표준 API는 별도 어댑터를 사용하며 온보딩 지원도 언급한다. “모든 API 무설정 연결”이 아니라, 표준 형식·설정·일부 어댑터 작업을 결합한 구조다. [Setup agents](https://docs.giskard.ai/hub/ui/setup/agents)

스캔은 공격 대화 기록과 카테고리별 결과를 제공하며 실패를 데이터셋 사례로 옮기는 흐름이 있다. [Vulnerability Scan](https://docs.giskard.ai/hub/ui/scan) 다른 세션에 넣은 민감 정보를 새 세션에서 요청하는 Cross Session Leak probe도 문서화돼 있다. 다만 이것을 인증된 다른 사용자·조직 사이의 문서 ACL 검사와 동일시하지 않는다. [Data Privacy Exfiltration](https://docs.giskard.ai/hub/ui/scan/vulnerability-categories/data-privacy-exfiltration)

여러 실행과 사례별 결과를 비교하는 UI가 있다. [Compare evaluations](https://docs.giskard.ai/hub/ui/evaluations/compare) 검색 후 ACL 경계와 실제 모델 입력 출처를 독립 문서 정책으로 판정하는 기본 기능, 고객 앱의 캐시 무효화·권한 회수 상태 제어의 기본 제공은 조사한 페이지에서 미확인이다.

설계 시사점: API 매핑·공격·결과·재검사만으로 제품의 독자성을 주장하기 어렵다. RedRAG의 연결 마법사는 단순 입력 폼을 넘어서 어떤 보안 주장까지 판정 가능한지를 확인해야 한다.

### C05. Braintrust

평가는 data, task, evaluator로 구성되고, 코드 scorer 또는 LLM judge를 사용하며, 실험을 비교하고 CI/CD에서 재실행하는 흐름이 문서화돼 있다. 실험은 비교 가능한 불변 결과로 관리된다. [Evaluate systematically](https://docs.braintrust.dev/evaluate)

Remote eval은 사용자의 인프라에서 평가 코드를 실행하면서 웹에서 호출·결과를 다루는 방식이다. Sandbox는 실행 artifact를 올려 별도 환경에서 실행하는 선택지이며, 조사 시점 공식 문서가 public preview로 표기했다. 이를 단순 소스 ZIP 업로드만으로 임의 서비스가 원래 운영환경과 동일하게 재현된다는 뜻으로 해석하지 않는다. [Remote evals and sandboxes](https://docs.braintrust.dev/evaluate/remote-evals)

RedRAG의 상태 변화 시나리오와 정책 evaluator를 task/scorer로 구현하는 대체안이 가능하다. 문서 정책표·계정·출처·기록 누락 규칙의 완성된 기본 제공은 본 조사에서 미확인이다. 기능이 같은 사용자 정의 구현을 허용한 뒤 연동 부담·판정 설명력으로 비교해야 한다.

### C06. Cisco AI Defense

Management API는 외부 AI 인프라·애플리케이션에 대한 validation job 생성·결과 조회와 runtime 보호 정책·이벤트 관리를 구분한다. 마케팅의 광범위한 보호 표현을 RAG 문서 접근 통제의 완전성 증명으로 사용하지 않는다. [Management API introduction](https://developer.cisco.com/docs/ai-defense-management/)

공식 API 변경 기록은 target(연결·자격증명), profile(시험 설정), job(실행)을 분리하고 custom attack goals와 개별 공격 결과를 추가했다고 설명한다. 이는 RedRAG에서도 참고할 재사용 가능한 설정과 실행 분리 구조다. [API Changelog](https://developer.cisco.com/docs/ai-defense-management/api-changelog/)

Inspection API의 정책은 사용자 프롬프트·모델 응답 검사와 runtime 보호에 관한 것이다. 이 정책이라는 단어를 곧바로 고객 RAG의 문서별 읽기 ACL이라고 해석하지 않는다. [Inspection API](https://developer.cisco.com/docs/ai-defense-inspection/)

검색 문서·최종 입력의 provenance와 독립 계정별 문서 명세를 대조하는 공개 절차, 캐시·회수 시나리오의 자동 상태 제어는 조사한 자료에서 미확인이다. API 스펙 파일의 라이선스 표기를 상용 서비스 전체의 오픈소스 라이선스로 오해해서도 안 된다.

## 4. 이미 존재하는 가치와 아직 검증해야 할 제품 가설

다음은 이미 비교 제품에서 확인돼 차별성 단독 근거로 삼기 어렵다.

- 다른 개발자의 API를 등록하여 자동 보안 시험을 실행하는 웹서비스
- 내부 trace를 사용한 평가, 사용자 정의 코드 판정
- 프롬프트 인젝션·역할 경계·정보 유출 시험
- 데이터셋·실험 비교·CI 연동·수정 후 반복
- 사용자 인프라의 실행 코드와 웹 결과를 연결하는 방식

RedRAG의 유효한 후보 가설은 다음 묶음이다. 이 묶음의 시장 독점성이나 연구 신규성은 아직 입증되지 않았다.

1. 실제 테스트 계정과 별도의 문서 권한 명세를 사용자가 이해할 수 있는 형태로 등록한다.
2. 검색 경계·최종 모델 입력·캐시·원문·응답의 증거를 서로 다른 보안 주장으로 판정한다.
3. 캐시 준비·계정 변경·권한 회수·재요청을 반복 가능한 상태 전이 시험으로 제공한다.
4. 필수 기록 누락·미등록 문서·요청/신분 불일치가 통과로 바뀌지 않게 한다.
5. 설정부터 수정 후 재검사까지의 부담을 충분히 설정한 기존 도구보다 실제로 줄인다.

## 5. 비교 실험 제안

기준선은 적어도 Promptfoo와 범용 평가 플랫폼 하나를 둔다. 같은 대상 앱·실제 계정·독립 정책·질문·원문·최종 입력 기록에 접근하게 한다. 기존 도구에 사용자 정의 판정과 상태 제어를 허용한 조건도 포함한다. RedRAG만 상세 기록을 받고 비교 도구에는 답변만 주는 실험으로 탐지 우위를 주장하지 않는다.

측정값은 최초 성공적인 연결까지의 시간, 사용자 작성 코드·설정량, 수정 위치를 찾는 데 든 작업, 알려진 결함별 결과, 정상 사례 오탐, 증거 부족 사례의 잘못된 통과, 반복 시 상태 복구 성공이다. 기능별 데이터가 적다면 전체 RAG 보안 탐지율로 일반화하지 않는다. 외부 개발자가 자기 앱으로 안내만 따라 사용하는 실험과 저자가 만든 테스트 앱 실험을 분리한다.

## 6. 현재 설계에 대한 초기 독립 비판

검토 대상: `docs/FIRST_PUBLIC_RELEASE.md`, `docs/INTEGRATION_SPEC_V1.md`의 2026-11-13 조사 시작 시점 내용. 아래는 코드 감사 결과가 아니라 기획의 논리·범위 검토다.

| 지적 | 심각도 | 필요한 수정 또는 검증 |
|---|---|---|
| 첫 공개 필수 기능을 범용 ZIP 정적검사·API 공격·RAG trace 판정으로 확장하면 제품 목표와 개발 자원이 분산됨 | 높음 | 정적검사는 연결 위치 안내·원인 분석 보조로 제한하고 RAG 정책 검증을 중심으로 고정 |
| HTTP 200, 거절 답변, 역할 이름만으로 실제 계정과 안전성을 판단할 위험 | 높음 | 실제 인증 신분과 요청 대응을 확인하고, 불가하면 확인하지 못한 증거 차원을 표시 |
| trace가 존재한다는 사실과 모든 실행 경로를 관찰했다는 사실은 다름 | 높음 | 예상 단계·호출 수/완료·누락을 별도 검증. 일부 이벤트의 존재만으로 전체 PASS 금지 |
| 조회한 문서가 모델 입력에 실제로 들어갔다는 출처 연결이 사용자에게 부담 | 높음 | 한 프레임워크의 실제 입력 조립·잘라내기·다중 호출까지 검증한 수집기를 제공. 지원 범위를 수치와 예제로 명시 |
| 캐시 미적중·공격 문서 미검색을 무조건 PASS나 FAIL로 처리할 가능성 | 높음 | 실행 도달/커버리지, 보안 관찰, 정상 기능 결과를 분리. 목적 경로 미도달은 그 경로 안전성 증명이 아님 |
| 앱 스스로 보낸 기록을 암호학적 원격 증명처럼 이해할 위험 | 중간 | 협조적 개발자의 회귀 검증이라는 신뢰 모델을 명시. 악의적 대상 위조 탐지·인증 제품으로 과장하지 않음 |
| 코드·문서·정책 버전이 바뀌었는데 결과 차이만 보고 수정 완료로 판단 | 높음 | 실행 조건 manifest와 변경 내용을 비교. 자료나 관찰 지점이 사라진 경우 해결로 처리하지 않음 |
| 언어·수집기·원문 API·상태 제어·운영 기능을 모두 범용으로 만들려는 범위 | 높음 | 외부 자기 앱 연결을 유지하면서 지원 조합·명시적 확장점으로 범위를 고정. 범용 호스팅·자동 코드 분석기는 별도 목표로 두지 않음 |
| “별도 구현 두 개”가 실제 외부 사용성 검증을 대신할 위험 | 중간 | 코드베이스 차이와 작성자 독립성·사용자 스스로 등록 성공을 각각 기록 |

## 7. 설계 검토에서 계속 물어야 할 질문

- 이 결과의 정답은 대상 앱 구현에서 독립적으로 얻었는가?
- 이 이벤트는 ACL 이전 후보인가, 사용자에게 사용할 수 있는 자료가 넘어가는 경계인가?
- 모델에 보낸 실제 텍스트를 문서 ID·버전과 어떻게 연결했는가?
- 누락·샘플링·시간 초과·미도달을 통과로 잘못 표현하지 않았는가?
- 상태 변화 시나리오에서 회수 전에 만든 캐시를 검사기가 먼저 지워 결함을 숨기지 않았는가?
- 같은 증거·커스텀 확장 권한을 준 기존 도구보다 어떤 작업이 실제로 줄었는가?
- 다른 개발자가 운영자의 대상별 코드 수정 없이 자기 앱을 연결했는가?

후속 설계 초안의 독립 검토는 위 질문으로 수행하며, 조사 문서의 존재 자체를 제품 구현 또는 보안 검증 완료로 보지 않는다.
