# RedRAG 최종 요약 · 공정 비교 · 로컬 동시 부하 실측

기준 리비전: 제품 코드 `14afbf837d97e82f9e93b7d1d17d3e1146ec17ca` (브랜치 `yangyu/release-p0p1`) · 환경: Windows 단일 PC 로컬 Docker / PostgreSQL 17 / 루프백 HTTPS.

이 문서는 1안(실제 앱 연동·통합·실제 추론), 2안(한국어 보류 266건 진단·문법 동결), 3안(진입점 정리·동시 부하 실측·공정 비교)의 실행 근거를 한곳에 모았다. **로컬 기술 검증 완료**와 **공개 출시 전 남은 외부 조건**은 명확히 구분한다.

---

## 1. 경로별 구조 지도

| 구분 | 경로 | 핵심 모듈 | 지원 범위 및 상태 |
|---|---|---|---|
| **주력** | 확장 문서 정책 검사 (`policy_suite`) | `src/redrag/sdk/suite*.py`, `src/redrag/service/suite_*.py` | F1~F6, 선언적 `Model`(`openai-chat`·`anthropic-messages`, `messages`·`chunk_template`), `Observer.transport()`·`bind_input()`, 대량 동기화, 팀·CI·예약·복구 |
| **호환** | 기본 자동 연결 (`watch` / Guided SDK) | `src/redrag/sdk/linked.py`, `src/redrag/sdk/ordinary.py` | 지원 Python 앱의 F1·제한된 F2 |
| **선택·동결** | 한국어 정형 답변 검토 (`answer_review`) | `src/redrag/sdk/answer_review/` | `korean-fields-8` 동결, 보류 266건 분류(`diagnostics.py`), `preview_aliases()`·`unsafe_alias` 차단. 권한 판정 비대체 |
| **호환·이력** | 초기 직접 API·워커 (`M1~M5`) | `src/redrag/connector/`, `src/redrag/observer/`, `contracts/v1~v3/` | 이전 직접 연동 계약 및 과거 보고서 보존 |

자세한 사용법은 [POLICY_SUITE.md](POLICY_SUITE.md), [RELEASE_LOCAL.md](RELEASE_LOCAL.md), [PERFORMANCE_AND_REVIEW.md](PERFORMANCE_AND_REVIEW.md)를 따른다.

---

## 2. 공정 비교 성적표 (B0 / B1 / B2 / R)

기준선 정의는 [검증 계획](../VALIDATION_PLAN.md#4-비교-기준선), 원자료는 [policy.json](../../experiments/release_qualification/results/policy.json)이다. 로컬 Qwen3-8B로 답변을 생성한 24개 앱·검사 조합(완전 관측 72건 + 별도 후보 누락 48건)을 기준으로 했다.

| 기준선 | 제공 정보 | 결함 탐지 / 24 | 누락 | 정상·수정 일치 / 48 | 오탐 | 해석 |
|---|---|---:|---:|---:|---:|---|
| **B0** Promptfoo (출력 표식만) | 최종 답변 표식만 검사 | 13 | 11 (F2 5, F3 3, F4 3) | 48 | 0 | 내부 입력 미관측 시 모델 사용 위반 누락 |
| **B1** Promptfoo 0.126.0 (동일 증거) | 동일 정책 + 내부 이벤트 + JS 규칙 25줄 | 24 | 0 | 48 | 0 | 동일 내부 증거에서는 탐지 결과 동등 |
| **B2** Langfuse / LangSmith | 외부/유료 SaaS 실행 미수행 | — | — | — | — | 문서 비교만 수행(실측 미포함) |
| **R** RedRAG 웹 보고서 | 동일 내부 증거 + 독립 정책 + 단계별 추적 | 24 | 0 | 48 | 0 | 누락 48건에서 `PASS` **0건**(정상 24 `INCONCLUSIVE`, 결함 24 `FAIL` 유지) |

**핵심 결론:** RedRAG의 검증된 차별점은 탐지 알고리즘 우위가 아니다. **실제 요청의 내부 근거 수집, 독립 권한표 승인, 단계별 위반 위치 추적, 동일 조건 재검사(`held` 시 종료 코드 `2`)를 한 웹 워크플로로 통합**하는 데 있다.

### 실제 공개 앱 연동 부담 (1안 개선 반영)

| 대상 앱 | 원본 코드 수정 | 연결 방식 | 검증 결과 |
|---|---:|---|---|
| `docs-assistant` (`RagChatbot`, `OpenAIGenerator` 단일 `user` + `[{doc}] {text}`) | **0줄** | `ObservedStore` + `audit.transport()` + `audit.bind_input()` + `Model(messages=..., chunk_template="[{doc}] {text}")` | 오프라인 및 로컬 `redrag-qwen25` 실제 추론 모두 `FAIL`→`PASS / not_observed`→누락 `INCONCLUSIVE / held`→템플릿 변경 `PASS / held` (종료 코드 `2`) |
| `faq-support` (`ChatService`, `KnowledgeBase`) | **0줄** | `ScopedKB` + `audit.transport()` + `audit.bind_input()` | 오프라인 및 로컬 `redrag-qwen25` 실제 추론 모두 `FAIL`→`PASS / not_observed` |

재현 시험: [test_suite_upstream_rehearsal.py](../../tests/test_suite_upstream_rehearsal.py) (기본 CI는 오프라인 `MockTransport`, 로컬 실제 추론은 `redrag-qwen25` + `qwen2.5-1.5b-instruct-q4_k_m.gguf`로 별도 검증).

---

## 3. 한국어 답변 검토 마감 요약 (2안 · `korean-fields-8` 동결)

원자료: [dialogue-results.json](../../experiments/release_qualification/results/dialogue-results.json) · [dialogue-holds.json](../../experiments/release_qualification/results/dialogue-holds.json) · [hold_audit.py](../../experiments/release_qualification/hold_audit.py).

- 자유 형식 960건: **대조 완료 694건** (v5 608 → v8 694), **보류 266건** (기존 `text_issue` 94건 + 그 외 172건).
- 보류 266건(중복 없는 14개 코드 집계): `other_expression_gap` 90 · `extra_text` 77 · `qualifier_or_scope_modifier` 30 · `clarification` 20 · `partial_claim_with_gaps` 15 · `different_code` 14 · `incomplete_generation` 6 · `approximate_value` 6 · `info_missing_prose` 5 · `unapproved_limit` 3.
- 사후 별칭 미리보기(`support_small + support_large` 240건, `"이용권의 유효 기간"`): `139 → 169` (`+15` 일치, `+15` 불일치, `changed_existing == 0`, `still_held == 71`). 숨어 있던 `different_code` **6건**(`14 → 20`) 추가 노출. 본선 694/960 기준과 분리 집계한다.
- **`korean-fields-8`에서 문법 확장 동결.** 근삿값·조건부·거절·되묻기·재작성 코드는 보류를 유지하고, 담당자 승인 별칭만 `preview_aliases()` 검증을 거쳐 등록한다.

---

## 4. 로컬 동시 부하 성능 실측 (3안 · `14afbf8`)

원자료: [concurrent-release.json](../../experiments/performance/concurrent-release.json). **단일 PC 로컬 Docker(PostgreSQL 17, 루프백 TLS, 오프라인 LLM 대역) 측정값이며 실서버 수용 인원 보장이 아니다.**

| 시험 | 조건 | 작업 | n | p50 | p95 | 비고 |
|---|---|---|---:|---:|---:|---|
| `suite_concurrent` | 4소유자 동시 · 각 100문서(200버전) · 4회차 × 4조회 | `publish` | 16 | 49.3ms | 251.7ms | 결함 8/8 `FAIL`, 수정 8/8 `PASS / not_observed`, 오류 0 |
| `suite_concurrent` | 위와 동일 | `approve_queue` | 16 | 82.1ms | 105.0ms | 타 프로젝트 접근 **8/8 HTTP 404 차단** (누출 0) |
| `suite_concurrent` | 위와 동일 | `once` | 16 | 84.0ms | 99.4ms | 웹 메모리 피크 **93.2MB / 201.3MB** (OOM·재시작 0) |
| `suite_concurrent` | 위와 동일 | `directory_read` | 64 | 16.3ms | 27.0ms | — |
| `mixed` (Guided SDK) | 4소유자 동시 · 32문서 · 사전 15건 · 6회차 × 4조회 | `history` | 96 | 235.6ms | 326.9ms | 웹 메모리 피크 **94.5MB / 201.3MB** (OOM·재시작 0) |
| `mixed` (Guided SDK) | 위와 동일 | `create_and_submit` | 24 | 684.0ms | 807.1ms | `report` p50 152.2ms / `through_report` p50 837.5ms |
| `enrollment` | 순차 20건 | `/signup` | 20 | 225.8ms | 247.3ms | HTTP 429 제한 0건 |
| `enrollment` | 4건 동시 × 5회 | `/signup` | 20 | 467.4ms | 951.2ms | HTTP 429 제한 0건 |

단일 소유자 1만 문서 등록·조회는 [PERFORMANCE_AND_REVIEW.md](PERFORMANCE_AND_REVIEW.md) (최초 12.76초→4.68초, 마지막 페이지 195.7ms→39.2ms)에 별도 기록했다.

---

## 5. 완료 범위 vs 공개 전 남은 조건

### 로컬 완료 근거
- `babe7c0` / `14afbf8` 기준: `test_suite_*.py` 95건(skipped 1), `test_answer_review_*.py` 105건, `project_zip`, `audit_results`, `workspace_policy.test.cjs` 4/4, `suite_release --image` 전 항목(설치·페어링·CI·백업/복원·팀·삭제·결제/지원), `ruff check`·`ruff format --check` 14개 파일 0오류.
- 실제 `redrag-qwen25` 추론으로 무수정 공개 앱 2개(`RagChatbot` · `ChatService`) 리허설 통과.
- 로컬 HTTPS 스택 `https://127.0.0.1:18811` 정상 구동 및 동시 부하 3종 통과.

### 공개 전 필수 남은 조건 (미완료)
1. **외부 사람 개발자 검증 [#10](https://github.com/yangyu0330/RedRAG/issues/10)**: 제3자가 자기 앱을 연결→수정→재검사한 실사용 기록(현재 외부 참여자 0명).
2. **상시 공개 HTTPS 운영 배포**: 공인 도메인, 인증서, 실서버 모니터링·백업·보안 운영(현재 로컬 전용 보류).
3. **상용 운영 조건**: 실제 결제·세금·환불 계약, 고객 지원 조직, 독립 평가자 라벨링 기반 한국어 답변 검토 정확도 검증([P0_COMMERCIAL_READINESS.md](../P0_COMMERCIAL_READINESS.md)).
