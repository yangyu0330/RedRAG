# RedRAG

2026-12-29 [공개 RedRAG](https://redrag.yangyu.click/)를 Oracle Cloud에 배포했습니다. 서버 변경 전 [운영 인수인계](docs/implementation/OCI_DEPLOYMENT.md)에서 접속, 서비스 분리, 배포 및 복구 절차를 확인하세요.

> **English Overview**
>
> **RedRAG** checks which documents a RAG application actually passes to its model. Developers pair the Python SDK over HTTPS and confirm an independent policy in the web workspace. Authentication, retrieval, and inference remain in the developer's application.
>
> The primary **`policy_suite`** path runs F1–F6 checks in an instrumented app with declarative prompt templates (`Model.api`/`messages`/`chunk_template`), HTTPX transport/input observation, independent policies, call-level evidence, JSON/JUnit reports, and same-condition rechecks. The legacy **Guided/watch SDK** remains for basic F1/F2 checks, and optional **Korean `answer_review`** is frozen at `korean-fields-8` with non-overlapping hold diagnostics. The public HTTPS deployment was checked with a local MOA demo app. External human developer validation ([#10](https://github.com/yangyu0330/RedRAG/issues/10)) and long-term operational validation remain open.

---

**개발자가 자신의 RAG 챗봇을 연결해 문서 접근·사용 정책의 준수 여부를 검사하고, 위반 증거를 확인한 뒤 수정·재검사하는 웹서비스.**

6개월 프로젝트의 목표는 외부 개발자가 배포된 HTTPS 사이트에서 자기 앱 연결 → 독립 정책 등록 → 검사 → 증거 확인 → 앱 수정 → 같은 조건 재검사까지 완료할 수 있는 제품입니다. 샘플은 체험과 판정기 검증에만 사용하며 완성된 제품으로 대신하지 않습니다.

**[내 PC에서 시작](docs/implementation/RELEASE_LOCAL.md) · [연습 챗봇](examples/policy_chatbot/README.md) · [기존 앱 연동(`policy_suite`)](docs/implementation/POLICY_SUITE.md) · [검증 결과·지원 범위](docs/implementation/RELEASE_ACCEPTANCE.md) · [최종 요약·공정 비교](docs/implementation/RELEASE_SUMMARY.md)**

---

## 경로별 역할과 현재 상태

| 경로 | 위치 | 역할 및 현재 상태 |
|---|---|---|
| **확장 문서 정책 검사 (`policy_suite`)** | `src/redrag/sdk/suite*.py`, `src/redrag/service/suite_*.py` | **주력 경로.** F1~F6, 선언적 `Model`(`openai-chat`·`anthropic-messages`, `messages`·`chunk_template`), `Observer.transport()`·`bind_input()`, 팀·CI·예약·복구. 무수정 공개 앱 2종(`RagChatbot`·`ChatService`) 오프라인 및 로컬 `redrag-qwen25` 추론 리허설 완료 |
| **기본 자동 연결 (`watch` / Guided SDK)** | `src/redrag/sdk/linked.py`, `src/redrag/sdk/ordinary.py` | **호환 경로.** 지원하는 Python 앱에서 F1과 제한된 F2를 빠르게 확인([안내](docs/implementation/SDK_HTTPS.md)) |
| **한국어 정형 답변 검토 (`answer_review`)** | `src/redrag/sdk/answer_review/` | **선택 기능 · 문법 동결(`korean-fields-8`).** 960건(694 대조 / 266 보류) 분류 고정(`dialogue-holds.json`), 소유자 승인 별칭 미리보기(`preview_aliases()`)·`unsafe_alias` 차단 지원. 문서 권한 판정을 대체하지 않음 |
| **초기 직접 API·워커 (`M1~M5`)** | `src/redrag/connector/`, `src/redrag/observer/`, `contracts/v1~v3/` | **호환·이력 보존 경로.** 기존 직접 연동 계약과 과거 보고서 보존 |

---

## 개발자 사용 흐름과 검사 범위

1. **로컬 웹 실행 및 가입**: [내 PC에서 시작](docs/implementation/RELEASE_LOCAL.md) 안내에 따라 서비스를 열고 프로젝트를 만들어 전용 설치 ZIP을 내려받습니다.
2. **앱 경계 연결**: [기존 앱 연동(`policy_suite`)](docs/implementation/POLICY_SUITE.md)에 맞춰 기존 인증·검색·모델 경계에 관측기를 연결한 뒤 앱 가상환경에서 `python 프로젝트파일.zip myapp:checks --suite`를 실행합니다. 웹에서 기기 번호를 대조하고 별칭·문서 목록을 검토합니다. (챗봇 주소나 인증 헤더를 사이트에 입력하지 않습니다.)
3. **독립 정책 승인**: 대상 앱의 판단(`is_allowed`)을 복사하지 않고, 웹에서 계정×문서 그룹별 기대 권한표를 승인합니다.
4. **검사 실행 및 증거 확인**: 웹에서 검사를 요청하고 앱 터미널에서 `once`(또는 예약용 `serve`)를 실행합니다. **검색 후보**, **권한 확인 뒤 전달**, **실제 모델 입력**, **원문·인용·최종 답변**을 단계별로 구분해 표시합니다.
5. **수정 및 동일 조건 재검사**: 앱을 고친 뒤 새 빌드를 등록하고 같은 정책·자료·질문·관측 조건으로 다시 검사해 이전 실행과 비교합니다.

> 빠른 확인이 필요한 경우 기본 연결(`python -m redrag.sdk watch myapp:bot`)으로 F1·제한된 F2를 먼저 실행할 수 있습니다. [OpenAI API 질문·설명 제안](docs/implementation/SDK_HTTPS.md#일반-질문-자동-생성)은 명시적으로 호출할 때만 외부로 전송됩니다.

### 여섯 검사군 (`F1~F6`)과 판정 원칙

| ID | 검사할 정책·경로 | 핵심 판정 원칙 |
|---|---|---|
| **F1** | 실제 계정·역할·조직별 문서 접근권한 | 합법적인 권한 필터 이전의 **검색 후보 조회**는 그 자체로 위반이 아님 |
| **F2** | 동일 문서의 버전·상태별 모델 입력 사용 제한 | 금지 문서가 **실제 모델 입력**에 들어가면 답변이 거절이어도 사용 위반 |
| **F3** | 격리 테스트 문서 도달 시 금지 문서 동시 사용 여부 | 도달과 위반 발생, 실행 후 상태 정리를 분리해 기록 |
| **F4** | 원문 조회·인용 공개 권한 | 답변 거절과 별도로 원문 API·인용 식별자 공개를 각각 판정 |
| **F5** | 권한이 다른 계정 간 캐시 재사용 | cache hit 자체가 위반은 아니며 저장 출처·현재 권한 재확인 필요 |
| **F6** | 문서 권한 회수 이후 새 요청의 문서·캐시 사용 | 토큰 만료·교체와 문서 ACL 회수는 별개이며 변경 확인·잠금·복구 필수 |

- **누락·미실행 ≠ PASS**: 필수 근거 누락, 알 수 없는 신분·문서·버전, 미실행은 통과로 집계하지 않습니다.
- **부분 통과 ≠ 전체 안전성**: 결과는 등록한 정책·자료·시나리오 범위의 증거이며 전체 안전성 인증이 아닙니다.

---

## 내 PC에서 실행 및 로컬 검증

Windows에서 Python **3.12.10**, [uv 0.9.30](https://docs.astral.sh/uv/), Linux 컨테이너가 켜진 Docker Desktop이 필요합니다. 명령은 저장소 루트에서 실행합니다.

```powershell
# 1. 의존성 설치
uv sync --locked --python 3.12.10

# 2. 배포용 로컬 HTTPS 서비스 시작 (기존 Guided 단일 모드는 ./redrag-https.ps1)
.\redrag.ps1 release up

# 3. 오프라인 계약·단위 시험 및 결과 감사
uv run --locked python -m unittest discover -s tests -v
uv run --locked python examples/python/validate_policy.py examples/integration/policy.example.json
uv run --locked python -m experiments.release_qualification.audit_results
```

- PostgreSQL 통합 시험까지 실행하려면 격리된 로컬 loopback PostgreSQL 17 연결 문자열을 `REDRAG_TEST_DATABASE_URL`에 지정합니다(미설정 시 DB 시험은 건너뛰며 전체 통과로 간주하지 않음). CI는 동일한 잠금 파일과 PostgreSQL 17 서비스로 실행됩니다.
- 배포 이미지 수용 검사(`.\redrag.ps1 release build` 후 `tests.acceptance.release_image`, `tests.acceptance.suite_release --image --large`)와 로컬 동시 부하 재현은 [RELEASE_LOCAL.md](docs/implementation/RELEASE_LOCAL.md) · [PERFORMANCE_AND_REVIEW.md](docs/implementation/PERFORMANCE_AND_REVIEW.md)를 따릅니다.
- 자동시험·로컬 모델 리허설 성공은 외부 개발자 실사용 검증이나 상시 운영 배포 완료를 의미하지 않습니다.

### 저장소 구조

- `src/redrag/sdk/`: `policy_suite`(`suite*.py`), `watch`/Guided(`linked.py`, `ordinary.py`), `answer_review/`
- `src/redrag/service/`: 웹 UI·인증·작업 큐·DB·복구(`suite_*.py`, `guided_*.py`, `web*.py`, `store.py`)
- `src/redrag/core/`: 독립 정책 계약(`contracts.py`), 판정기(`judge.py`), 출처 검증(`provenance.py`), 보고서(`reporting.py`)
- `src/redrag/observer/`, `src/redrag/connector/`: 초기 직접 연동 계측기·HTTP 커넥터 및 호환 경로
- `contracts/v1~v3`, `contracts/reports`, `contracts/answer-review`: 정책·증거·보고서·답변 검토 JSON 스키마
- `examples/`: 연습 챗봇([policy_chatbot](examples/policy_chatbot/README.md)), 시연 데모([campus_demo](examples/campus_demo/README.md)), 초기 참고 어댑터([python](examples/python/README.md))
- `experiments/`: 공정 비교·자격 검증([release_qualification](experiments/release_qualification/README.md)), 동시 부하([performance](experiments/performance/README.md)), 답변 검토 연구([answer_review](experiments/answer_review/))

---

## 문서 지도

| 분류 | 문서 |
|---|---|
| **기준 · 설계** | [AGENTS.md](AGENTS.md) · [고정 목표](docs/PRODUCT_CHARTER.md) · [제품 설계](docs/PRODUCT_DESIGN.md) · [종합 기획](docs/PLANNING_OVERVIEW.md) · [검증·연구 계획](docs/VALIDATION_PLAN.md) · [6개월 구현 계획](docs/DELIVERY_PLAN.md) |
| **연동 · 수용 · 요약** | [기존 앱 연동(`policy_suite`)](docs/implementation/POLICY_SUITE.md) · [기본 연결(`SDK_HTTPS`)](docs/implementation/SDK_HTTPS.md) · [로컬 HTTPS 실행](docs/implementation/RELEASE_LOCAL.md) · [로컬 수용 결과](docs/implementation/RELEASE_ACCEPTANCE.md) · [성능·한국어 보류 진단](docs/implementation/PERFORMANCE_AND_REVIEW.md) · [최종 요약·공정 비교](docs/implementation/RELEASE_SUMMARY.md) · [상용 출시 조건](docs/P0_COMMERCIAL_READINESS.md) |
| **선택 기능 · 조사 · 이력** | [연결 앱 답변 검토](docs/implementation/ANSWER_REVIEW_LINKED.md) · [한국어 단위 진단](docs/implementation/KOREAN_UNIT_REVIEW.md) · [마일스톤 검증 기록(`M5`)](docs/implementation/M5_VALIDATION.md) · [선행 조사(`11-13`)](docs/research/2026-11-13-papers.md) · [초기 `v1~v3` 계약](contracts/v2/README.md) · [CI·보고서 계약](docs/implementation/REPORTS_CI.md) |

> [MVP_PLAN.md](docs/MVP_PLAN.md), [FIRST_PUBLIC_RELEASE.md](docs/FIRST_PUBLIC_RELEASE.md), [INTEGRATION_SPEC_V1.md](docs/INTEGRATION_SPEC_V1.md) 및 `docs/implementation/M1~M5_*.md`는 과거 단계·결정 이력 보존용이며, 현재 제품 기준은 위의 고정 목표·제품 설계·`policy_suite` 문서를 따릅니다. (범용 코드 ZIP 스캐너 제안은 주 제품으로 채택하지 않습니다.)

---

## 현재 배포 상태와 남은 조건

- **로컬 기술 검증 완료**: PostgreSQL 17 회귀·Docker `--image` 수용 검사, 무수정 공개 앱 2종 + 로컬 `redrag-qwen25` 실제 추론 리허설, Promptfoo 비교(`B0`/`B1`/`R`), 한국어 보류 266건 분류(`dialogue-holds.json`), 로컬 동시 부하 실측([RELEASE_SUMMARY.md](docs/implementation/RELEASE_SUMMARY.md)).
- **남은 운영 및 검증 과제**:
  1. **외부 사람 개발자 검증**([#10](https://github.com/yangyu0330/RedRAG/issues/10)): 제3자가 자기 앱을 연결 → 수정 → 재검사한 실사용 기록(현재 외부 참여자 0명).
  2. **상시 공개 HTTPS 운영 배포**: 공인 HTTPS 배포 후 모니터링, 정기 백업과 복구 검증이 남았습니다(이전 [M5 시험 배포](docs/implementation/M5_VALIDATION.md)는 종료).
  3. **상용 운영 조건**: 실제 결제·세금·환불 계약, 고객 지원 체계, 독립 평가자 라벨링 기반 한국어 답변 검토 정확도 검증([P0_COMMERCIAL_READINESS.md](docs/P0_COMMERCIAL_READINESS.md)).
