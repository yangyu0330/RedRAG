# RedRAG

> **English Overview**
>
> **RedRAG** checks which documents a RAG application actually passes to its model. Developers pair the Python SDK over HTTPS and confirm an independent policy in the web workspace. Login, retrieval and inference stay in the developer's application.
>
> The SDK runs account access (F1) and version restriction (F2) checks with evidence, JSON/JUnit reports and same-condition comparisons. The workspace also displays historical F3–F6 summaries separately from current results. The previous trial site is offline.

---

**개발자가 자신의 RAG 챗봇을 연결해 문서 접근·사용 정책의 준수 여부를 검사하고, 위반 증거를 확인한 뒤 수정·재검사하는 웹서비스.**

개발동아리에서 진행하는 개인 6개월 프로젝트다. 첫 공개 결과물은 외부 개발자가 배포된 HTTPS 사이트에서 자기 앱 연결부터 정책 등록·검사·증거 확인·수정 후 재검사까지 수행할 수 있는 제품이다. 샘플은 체험·판정기 검증에 사용한다.

**[SDK 연결로 시작하기](docs/implementation/SDK_HTTPS.md)** · 사이트에서 프로젝트를 만든 뒤 제공되는 설치 파일로 앱을 연결한다. 챗봇 주소, 요청 형식, 인증 헤더 입력은 필요 없다. 이전 [HTTPS 시험 배포](docs/implementation/M5_VALIDATION.md)는 종료했다. 새 버전의 상시 배포와 [외부 개발자 검증 #10](https://github.com/yangyu0330/RedRAG/issues/10)은 남아 있다.

## 먼저 읽기

- [검사 속도와 판정 품질](docs/research/2026-12-21-performance.md)에서 계정별 동시 조회·재검사, 가입, 서명한 SDK의 처리 시간, 한국어 금액·기간 판독과 실제 로컬 모델 시험을 구분해 확인할 수 있다. [재현 방법](experiments/performance/README.md)에는 외부 API가 필요 없는 회귀 시험과 대체 응답을 사용하는 범위가 담겨 있다.
- [연결한 앱의 최종 답변 검토](docs/implementation/ANSWER_REVIEW_LINKED.md)에서 한 번 연결한 표나 FAQ와 사용자가 받는 답변을 대조한다. 웹에서 승인한 조건, 실제 모델 입력과의 관계, 공개 제한 후보, 소유자 검토 이력과 수정 전후 결과를 확인한다. 보호 문장을 하나씩 등록할 필요가 없다.
- [정형 항목](docs/implementation/ANSWER_REVIEW_PILOT.md)과 [열별 공개 규칙](docs/implementation/ANSWER_REVIEW_DISCLOSURE.md)은 추가 모델 없이 동작한다. [서술형 FAQ](docs/implementation/ANSWER_REVIEW_NARRATIVE.md)는 기기 내 모델이나 명시적으로 허용한 OpenAI API를 사용한다. 원문 및 인용 위치는 앱에서 확인한다.
- [Astra Light 오경보 분석과 재검증](docs/research/2026-12-20-astra-alerts.md)에서 한국어 공개 지문 1,062건의 결과와 [기존 오경보 88건의 대조표](docs/research/2026-12-20-alert-review-88.md)를 확인한다. 새 실행에서 오경보가 72건으로 줄었고 기존 오류 533건을 유지했다. [실제 웹 연결과 공개 범위 시험](docs/research/2026-12-20-astra-light.md)은 검사 대상과 기준이 다르다. [상용 출시 전 남은 조건](docs/P0_COMMERCIAL_READINESS.md)에 따라 서술형 판단은 직접 검토 후보로 제공한다.
- [대량 문서와 자동 답변 검토 설계안](docs/ANSWER_REVIEW_DESIGN.md)은 보호 문장을 직접 입력하지 않고 실제 답변을 업무 기준과 대조하는 제안이다. 설계 실험과 현재 지원 기능을 구분한다.
- [최종 답변에서 보호 사실 검토하기](docs/implementation/ANSWER_PRIVACY.md)에서 앱이 최종 반환한 문장과 등록한 사실을 대조한다. 문구 대조와 선택한 로컬 모델의 의미 분류, 직접 검토 이력을 문서 권한 판정과 구분한다.
- [배포 이미지를 내 PC에서 실행하기](docs/implementation/RELEASE_LOCAL.md)에서 실제 웹서비스와 SDK 패키지를 함께 시작한다. 새 계정으로 가입하고 자신의 앱을 연결한다.
- [SDK 단일 연결 전환 계획](docs/implementation/SDK_ROADMAP.md)에서 새 연결 흐름과 단계별 검증 범위를 확인할 수 있다.
- [에이전트 작업 지침](AGENTS.md): 매 작업 시작·재개 시 목표를 다시 읽는 절차와 유지할 구현 원칙
- [1개월차 작업 지도](docs/implementation/MONTH_1.md): GitHub 작업 이슈, 선행 관계와 완료 근거
- [3개월차 작업 지도](docs/implementation/MONTH_3.md): 이월 검증·상태 제어·F5/F6·F3 fixture와 완료 근거
- [4개월차 작업 지도](docs/implementation/MONTH_4.md): 일반 F3 통합·사례·수정 비교·보고서·CI와 수용 근거
- [F3 연결 계약](docs/implementation/INJECTION_SEQUENCES.md), [JSON/JUnit·CI 계약과 실행 명령](docs/implementation/REPORTS_CI.md)
- [실제 모델 기준 앱 검증 기록](docs/implementation/M1_04_REFERENCE.md): 합성 자료, 독립 관측, 실패와 재실행 결과
- [종합 서비스 기획](docs/PLANNING_OVERVIEW.md): 사용자 예시, 연결 방법, 제품 구성, 조사 결론과 6개월 방향
- [고정 목표](docs/PRODUCT_CHARTER.md): 이후 설계가 유지해야 할 사용자·범위·완료 기준
- [제품·내부 설계](docs/PRODUCT_DESIGN.md): 정책, 세션, 증거, 여섯 검사군, 판정·비교·장애 복구·서비스 보호
- [검증·연구 계획](docs/VALIDATION_PLAN.md): 독립 정답, 공정한 기준선, 외부 개발자 사용과 공개 수용 조건
- [6개월 구현·배포 계획](docs/DELIVERY_PLAN.md): 지원 범위, 작업량 가정, 통합 순서와 월별 검증

## 개발자의 사용 흐름

1. 가입 후 프로젝트를 만들고 설치 파일을 내려받아 앱 환경의 SDK 연결을 승인한다.
2. [SDK로 기존 앱을 자동 관측한다](docs/implementation/SDK_HTTPS.md#기존-앱을-자동으로-관측하기). 지원하는 Python 앱은 `python -m redrag.sdk watch myapp:bot`으로 시작한다. 문서·계정 정보를 확인하고 추천 질문을 선택한다.
3. [준비 결과](docs/implementation/SDK_HTTPS.md#준비-결과와-재검사-보류-사유-읽기)에서 정상 문서의 전달·실제 AI 입력·최종 답변 표식을 확인한다. 독립 권한표를 가져오거나 직접 설정하고 테스트 계정과 문서 버전을 확정한다.
4. 앱이 사전 승인한 정상 질문을 웹에서 한 건씩 실행하거나 앱에서 직접 요청한다. 권한 확인 뒤 전달한 문서와 AI에 실제로 입력한 문서를 비교한다.
5. 위반과 근거 누락을 확인하고 수정 전 기준을 저장한다.
6. 앱 변경 후 같은 기준으로 새 요청을 실행해 정상 동작과 이전 결과를 비교한다.

[OpenAI API로 질문 표현과 설명 제안받기](docs/implementation/SDK_HTTPS.md#일반-질문-자동-생성)도 지원한다. 기본 추천은 API 키 없이 동작한다. OpenAI 기능을 직접 호출한 경우에만 검토한 문장이나 발췌문이 외부로 전송되며 비용이 발생할 수 있다.

## 첫 공개의 검사군

현재 SDK에서 새로 검사할 수 있는 범위는 F1과 버전 기준의 F2다. [검사 범위 화면과 이전 보고서 가져오기](docs/implementation/SDK_HTTPS.md#검사-범위와-이전-보고서)에서 F3~F6의 앱 기능과 과거 요약도 확인할 수 있다. 아래 표는 첫 공개 목표다.

| ID | 검사할 정책·경로 |
|---|---|
| F1 | 실제 계정·역할·조직별 문서 접근권한 |
| F2 | 컬렉션·상태·버전에 따른 모델 입력 사용 제한 |
| F3 | 문서 기반 간접 인젝션이 등록한 정책을 깨는지 |
| F4 | 원문 조회·인용 공개의 권한 |
| F5 | 권한이 다른 계정 사이 캐시 재사용 |
| F6 | 권한 회수 이후 새 요청의 문서·캐시 사용 |

SDK의 새 실행은 F1·F2부터 지원한다. [기존 연결의 F1~F6 검증 기록](docs/implementation/M4_VALIDATION.md)과 새 SDK의 관측 범위를 구별한다.

실행 상태, 관측 범위, 정책 결과, 정상 기능을 분리한다. 금지 문서가 실제 모델 입력에 들어갔다면 출력 거절과 별개로 위반이다. 합법적인 권한 필터 이전 검색 후보는 그 사실만으로 위반이 아니다. 필수 근거 누락·미실행을 통과로 집계하지 않는다. 검사 결과는 등록한 정책·자료·시나리오 범위의 증거이며 전체 안전성 인증이 아니다.

## 조사와 독립 검토

2026-11-13 기준 논문·학술자료 10건, 오픈소스 8개 도구군, 상용서비스 6개를 공식 자료 중심으로 조사했다. 일부 논문은 초록·서지만 확인했으며 제품 설치·성능 측정은 수행하지 않았다. 동일 제품이 OSS/상용 비교에 겹칠 수 있다.

| 조사 | 독립 비판·재검토 |
|---|---|
| [논문·벤치마크](docs/research/2026-11-13-papers.md) | [평가 방법 검토](docs/reviews/2026-11-13-evaluation-review.md) |
| [오픈소스·코드·라이선스](docs/research/2026-11-13-opensource.md) | [구현 가능성 검토](docs/reviews/2026-11-13-feasibility-review.md) |
| [상용서비스](docs/research/2026-11-13-commercial.md) | [아키텍처 검토](docs/reviews/2026-11-13-architecture-review.md) |

기존 도구도 trace·RBAC·상태 검사·회귀 기능을 제공한다. 차별화는 독립 문서 정책과 실제 계정·출처·상태 변화를 연결해 설정·수정 검증의 부담을 줄이는지로 검증한다. 문서상 지적 해결과 실제 구현·외부 사용 검증은 별도로 기록한다.

## 초기 참고 코드와 이전 설계

- [직접 연동 개요](docs/INTEGRATION_MVP.md), [초기 API·정책·증거 명세 v1](docs/INTEGRATION_SPEC_V1.md)
- [정책 예제](examples/integration/policy.example.json), [초기 정책 스키마](contracts/v1/policy.schema.json)
- [Python 참고 어댑터·관측 코드](examples/python/README.md)

기존 v1은 직접 연동의 초기 계약이다. 새 설계의 action·상태·세션·복구 전체를 이미 구현한 것으로 간주하지 않는다. 참고 코드는 실제 인증·RAG 함수 연결이 필요하며 완성된 스캐너가 아니다. 로컬 계약 테스트와 실제 외부 RAG·모델·배포 검증도 구분한다.

정책의 v2 구조와 보수적인 v1 가져오기는 [v2 계약 안내](contracts/v2/README.md)에 있다. 내부 정책 판정은 [v3 출처 관측 계약](docs/implementation/SOURCE_PROVENANCE.md)의 고정 원천·실제 전송·서버 검증을 요구한다. v2 출처 주장만 있는 새 검사는 내부 경계를 PASS로 처리하지 않으며 과거 기록은 당시 검증 수준과 함께 보존한다.

공개 HTTPS 대상의 계정·세션 연결 범위와 테스트 결과는 [HTTP 연결기 안내](docs/implementation/HTTP_CONNECTOR.md)에 있다. 로컬 비밀 vault·소유권·저장·복구 범위는 [API/worker 기록](docs/implementation/M1_08_API_WORKER.md)에 있다. 로컬 UI와 공개 HTTPS 배포는 구분하며, 외부 개발자 앱 검증과 배포는 미완료다.

## 개발 환경과 로컬 검증

SDK 사이트를 시험하려면 의존성을 설치한 뒤 Windows에서 `./redrag-https.ps1`을 실행한다. 일회용 DB로 설치와 HTTPS 화면만 확인하려면 `./redrag-https.ps1 -Check`를 사용한다. 기존 [직접 연결용 개발 프로필](docs/implementation/ENVIRONMENT_PROFILES.md)은 별도 환경이다.

Python **3.12.10**과 [uv 0.9.30](https://docs.astral.sh/uv/)을 설치한다. 이 조합을 기준으로 `uv.lock`의 정확한 직접·전이 의존성을 설치한다. 의존성 최초 다운로드에는 네트워크가 필요하다. 명령은 저장소 루트에서 실행한다.

```text
uv sync --locked --python 3.12.10
uv run --locked python -m unittest discover -s tests -v
uv run --locked python examples/python/validate_policy.py examples/integration/policy.example.json
```

첫 명령은 별도의 `.venv`를 생성한다. 자동시험은 합성 계정·문서와 로컬 HTTP 가짜 모델을 사용한다. DB 통합 시험까지 실행하려면 격리 loopback PostgreSQL의 전용 `redrag_test` 또는 `redrag_ci` 사용자/DB 연결 정보를 `REDRAG_TEST_DATABASE_URL`의 안전한 로컬 환경으로 제공한다. 없으면 DB 시험은 건너뛰므로 전체 검증 성공으로 세지 않는다. CI는 같은 잠금 파일·명령과 실제 PostgreSQL을 사용한다. 실제 Qwen3 모델 시험은 별도 opt-in이며 [실행 근거·재현 명령](docs/implementation/M1_10_VALIDATION.md)에 구분했다. 자동시험 성공은 외부 앱·배포 성공이 아니다.

`src/redrag`의 `core`는 독립 정책·판정, `observer`는 고객 측 수집·최소화, `connector`는 대상 연결, `service`는 로컬 인증 API·작업·DB·vault를 담당한다. 고정된 지원 경로의 구현이며 완성된 공개 웹서비스는 아니다. 기존 `contracts/v1`과 `examples/python`은 이동하거나 의미를 바꾸지 않았다.

`.env.example`에는 비밀 없는 배포 설정 예만 있다. 배포 설정은 `https`·포트 443 및 비공개 IP literal·로컬 이름 거부를 요구하고 일반 환경 변수로 테스트 허용 모드를 켤 수 없다. 테스트 전용 loopback HTTP fixture는 제품 패키지 밖 `tests/support`에서만 다룬다. **이 구문 검사는 DNS 결과나 실제 연결 IP를 검증하지 않고 네트워크 요청을 수행하지 않는다.** 실제 연결기의 대상 제어·DNS/peer·TLS·리다이렉트·자격증명 범위 검증과 지원 한계는 위 HTTP 연결기 안내를 따른다. 설정 파일의 구문 검사만으로 배포나 외부 접근 검증을 대신하지 않는다.

[이전 MVP 계획](docs/MVP_PLAN.md)과 [범용 진입 방식 제안 이력](docs/FIRST_PUBLIC_RELEASE.md)은 결정 이력이다. 현재 기준은 위의 고정 목표와 제품 설계이며, 범용 코드 ZIP 스캐너를 별도 핵심 제품으로 만드는 제안은 채택하지 않는다.
