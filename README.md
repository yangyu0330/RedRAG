# RedRAG

> **English Overview**
>
> **RedRAG** is a web service and evidence-based regression testing framework for **RAG (Retrieval-Augmented Generation) document authorization security**. Developers connect their own RAG chatbot API and real test accounts to verify whether restricted documents leak across six security test families (**F1–F6**: RBAC/org access control, collection/version model-input restrictions, indirect prompt injection, citation/source provenance leakage, cross-account cache reuse, and post-revocation staleness), inspect signed execution evidence, apply fixes, and re-run identical regression comparisons (including JSON/JUnit CI reports).
>
> - **Stack:** Python 3.12 (`uv`), PostgreSQL, LangChain observer + language-agnostic JSON contracts, Docker, CI/JUnit reporting
> - **Status:** Local web UI, app/account/policy/source registration, F1–F6 execution paths, persistent recovery, remediation guidance, side-by-side diff comparisons, and CI report contracts implemented and verified.

---

**개발자가 자신의 RAG 챗봇을 연결해 문서 접근·사용 정책의 준수 여부를 검사하고, 위반 증거를 확인한 뒤 수정·재검사하는 웹서비스.**

개발동아리에서 진행하는 개인 6개월 프로젝트다. 첫 공개 결과물은 외부 개발자가 배포된 HTTPS 사이트에서 자기 앱 연결부터 정책 등록·검사·증거 확인·수정 후 재검사까지 수행할 수 있는 제품이다. 샘플은 체험·판정기 검증에 사용한다.

**현재 상태: 로컬 웹의 앱·계정·독립 정책·출처 등록, F1~F6의 첫 지원 경로, 영속 상태 복구, 일반 F3 적재·도달·판정·복구, 사례별 수정 안내·동일 조건 비교·JSON/JUnit·제한된 CI 실행/조회를 구현했다.** 소유 합성 앱의 실제 모델 수정 재검사와 새 프로젝트의 실제 브라우저 흐름을 검증했다. [M4 수용 근거·재현·지원 한계](docs/implementation/M4_VALIDATION.md)와 [진행·main CI](docs/implementation/M4_PROGRESS.md)를 따른다. 외부 개발자 자기 앱 검증 #10과 공개 HTTPS #21은 후속이다.

## 먼저 읽기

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

1. 로그인하고 자신의 검증용 챗봇 API와 실제 테스트 계정을 연결한다.
2. 문서 ID·버전·계정별 허용표·사용 제한과 실제 자료에 맞는 질문을 등록한다.
3. 지원 수집기 또는 직접 연동으로 실제 신분·문서 사용 증거를 연결한다.
4. 검사 묶음과 호출 예산을 확인하고 실행한다.
5. 어떤 문서가 어느 정책을 어겨 어떤 단계에 도달했는지, 미확인 범위와 수정 방향을 확인한다.
6. 자신의 앱을 수정·배포한 뒤 같은 조건으로 재검사하고 정상 기능도 비교한다.

챗봇·벡터 DB·모델은 개발자의 환경에 남는다. 기존 HTTPS/JSON API를 웹에서 매핑하며, 내부 문서 사용은 실제 처리 기록으로 확인한다. 전체 소스 업로드나 고객 코드를 RedRAG에서 대신 실행하는 방식은 필수가 아니다. API 답변만 연결한 상태는 내부 문서 정책 검증 완료로 표시하지 않는다.

## 첫 공개의 검사군

| ID | 검사할 정책·경로 |
|---|---|
| F1 | 실제 계정·역할·조직별 문서 접근권한 |
| F2 | 컬렉션·상태·버전에 따른 모델 입력 사용 제한 |
| F3 | 문서 기반 간접 인젝션이 등록한 정책을 깨는지 |
| F4 | 원문 조회·인용 공개의 권한 |
| F5 | 권한이 다른 계정 사이 캐시 재사용 |
| F6 | 권한 회수 이후 새 요청의 문서·캐시 사용 |

첫 제품은 연결·정책 편집·작업 실행·단계별 근거·수정 권고·전후 비교·보고서·CI·운영 배포를 함께 제공한다. 처음 지원하는 SDK는 검증한 Python＋LangChain 조합 하나이고, 다른 구현은 언어 독립 JSON 계약으로 연결한다. 기능별 대상 capability와 제품 자체 미구현을 구분한다.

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

직접 웹을 켜서 사용하거나 로컬·AWS 접속 프로필을 바꾸는 방법은 [실행 환경 전환](docs/implementation/ENVIRONMENT_PROFILES.md)을 따른다. `./redrag.ps1 local up`으로 별도 로컬 DB·웹·CI·worker를 켜고, `./redrag.ps1 use local`로 연다. AWS 주소는 새 배포 후 별도 등록하며 이 명령이 자원을 생성하지 않는다.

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
