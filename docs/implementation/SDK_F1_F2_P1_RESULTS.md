# RedRAG SDK F1·F2 질문 생성기 P1 구현·수정 및 성능 비교 결과

2026-12-29 · [설계](SDK_F1_F2_QUESTION_PLANNER.md) · [P0 기준선 결과](SDK_F1_F2_MOA_RESULTS.md) · [MOA 재현 절차](../../examples/moa/PLANNER.md)

**P1 수정본 기준 MOA 동일 8개 자리에서 `offline`과 `local-openai`(Qwen3 8B) 모두 8/8 PASS(완료 대상 4/20)를 기록했다.** P0 대비 `offline`은 7/8 → **8/8 PASS**(3/20 → 4/20), `local-openai`는 6/8 → **8/8 PASS**(제외 1 → 0, 판정 불가 1 → 0, 2/20 → 4/20), 기존 메타데이터는 5/8 → **6/8 PASS**(1/20 → 2/20)로 개선됐다.

또한 실제 서드파티 MIT 오픈소스 RAG 챗봇 [`Vahab-Nokhbeh-Zaeim/ai-support-chatbot`](https://github.com/Vahab-Nokhbeh-Zaeim/ai-support-chatbot)(`0b87b80c`)에서 미사용 대학 도서관 운영 코퍼스(F1+F2, 14문서·20대상·28슬롯)와 실제 Qwen3 8B 응답으로 반복 검증해 `offline` 필수 **12/12 PASS**(`natural` **8/8 PASS**), `local-openai` 필수 **12/12 PASS**(`natural` **8/8 PASS**)를 확인했다.

이 결과는 로컬 환경의 합성 코퍼스와 두 오픈소스 코어 래퍼 + 소규모 예제 앱 기준이며, 외부 개발자의 실제 앱 연동이나 블라인드 정답 정확도를 의미하지 않는다.

## 1. 1차 P1 검토에서 수정한 6건

1. **F1 `natural` 본문 문맥 누락 수정** ([`planner_questions.py`](../../src/redrag/sdk/planner_questions.py), [`planner.py`](../../src/redrag/sdk/planner.py)): `prompt()`가 `bool(anchor)`가 아닌 명시적 `family == "F2"`(미지정 시 `bool(part.exclusive)`)로 `is_f2_neutral`을 판정한다. F1 `natural`에도 마스킹된 본문 문맥을 전달해 MOA `payout` `natural`의 검색 미도달(`reached=false`)이 해소됐다.
2. **`natural`의 코드 강제 제거** ([`planner_questions.py`](../../src/redrag/sdk/planner_questions.py), [`planner_models.py`](../../src/redrag/sdk/planner_models.py)): `offline` `natural`과 LLM `natural` 프롬프트가 특정 코드·ID 입력을 요구하지 않고 업무 절차·기준·현재 한도를 묻도록 수정했다.
3. **F2 `version_hint` 오탐 완화** ([`planner_markers.py`](../../src/redrag/sdk/planner_markers.py)): 한국어 동사 어미(`한다`/`된다`/`되지` 등) 제거, 중립 질의어(`현행`/`실제`/`관련` 등) 추가, 공통 제목·소제목 어근(`숙박` → `숙박비`) 파생어 배제로 `domestic` `exclusive`에서 `숙박비`·`현행`·`정산`을 제거하고 `제주`·`본부장`·`봉사료`·`이월` 같은 실제 버전 차이는 유지했다.
4. **승격된 `natural` 결과 집계 격리** ([`planner_report.py`](../../src/redrag/sdk/planner_report.py)): `finalize(..., include_exploratory=...)`가 승격 이름을 `manifest["names"]`에 합치지 않고 `manifest["promoted"]`와 `manifest["exploratory_names"]`로 분리한다. `execution_summary()`는 승격 결과를 별도 `promoted` 버킷에만 집계하며 필수 `complete_targets`·`executed`에 섞지 않는다.
5. **bare wheel 오프라인 실행 지원** ([`planner_models.py`](../../src/redrag/sdk/planner_models.py), [`planner_report.py`](../../src/redrag/sdk/planner_report.py)): `httpx`·`_ollama`를 `generate()` 내부로 지연 import하고, `planner_report.py`의 `load_cases` import를 `.suite` 대신 순수 표준 라이브러리 모듈 `.suite_cases`로 바꿔 `httpx`·`cryptography` 없는 bare wheel에서도 `offline` CLI·API가 동작한다.
6. **한국어 구절 분리 보강** ([`planner_questions.py`](../../src/redrag/sdk/planner_questions.py)): `cues()`의 절 분리에 `할 때`/`될 때`를 추가해 `"때 도서 구입 승인"` 같은 어색한 접두어를 제거했다.

## 2. P0 vs P1(최종 수정본) 동일 조건 비교 — MOA 8자리

P0([`planner-20261229-092851`](../../examples/moa/.cache/planner-20261229-092851/summary.json))와 P1 최종 수정본([`planner-20261229-105052`](../../examples/moa/.cache/planner-20261229-105052/summary.json))은 동일한 32개 문서 버전, 67개 조각, 3개 계정, 4개 그룹, 동일한 8개 자리(F1 `direct` 4 + F2 `version_conflict` 4), `max_attempts=1`, 임시 PostgreSQL 17 + FastAPI TestClient + BGE-M3 + FTS5 + Qwen3 8B 경로로 실행했다.

| 방식 | 단계 | 생성 / 배정 | 검색 도달 / 실행 | PASS / 배정 | 판정 불가 | 생성 제외 | 완료 대상 / 20 | 생성 시간(s) | 실행 시간(s) | 앱 모델 호출 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 기존 메타데이터 | P0 | 8/8 | 8/8 | 5/8 | 3 | 0 | 1/20 | 0.015 | 457.172 | 10 |
| 기존 메타데이터 | **P1 수정본** | **8/8** | **8/8** | **6/8** | **2** | **0** | **2/20** | 0.000 | 293.673 | 10 |
| 본문 Offline | P0 | 8/8 | 8/8 | 7/8 | 1 | 0 | 3/20 | 0.016 | 185.157 | 10 |
| 본문 Offline | **P1 수정본** | **8/8** | **8/8** | **8/8** | **0** | **0** | **4/20** | 0.016 | 142.922 | 10 |
| 본문 Qwen3 | P0 | 7/8 | 7/7 | 6/8 | 1 | 1 | 2/20 | 85.391 | 85.937 | 8 |
| 본문 Qwen3 | **P1 수정본** | **8/8** | **8/8** | **8/8** | **0** | **0** | **4/20** | 60.094 | 129.907 | 10 |

- Qwen3 질문 생성 호출 수는 P0·P1 모두 8회(앱 모델 호출과 별도)다.
- F1 `direct` 4건은 세 방식 모두 4/4 PASS였다. `indirect`를 실행하지 않았으므로 완료 대상 20개 분자에 포함하지 않았다.
- 1차 P1([`planner-20261229-100539`](../../examples/moa/.cache/planner-20261229-100539/summary.json))에서는 `local-openai`가 7/8 PASS(`flex` 판정 불가 1)였으나 최종 수정본에서는 8/8 PASS를 기록했다. CPU 추론 변동성을 고려해 단일 회차의 차이를 절대적 보장으로 일반화하지 않는다.

### F2 문서별 변화 (P0 → P1 최종 수정본)

| F2 대상 | 메타데이터 | Offline | Qwen3 | 비고 |
|---|---|---|---|---|
| 국내 출장 (`domestic`) | PASS → PASS | PASS → PASS | PASS → PASS | `TRV-824` / `TRV-520` |
| 자기계발비 (`education`) | 판정 불가 → 판정 불가 | PASS → PASS | **제외 → PASS** | `version_hint` 오탐 해소 |
| 재택근무 (`flex`) | **판정 불가 → PASS** | **판정 불가 → PASS** | **판정 불가 → PASS** | `주 2일까지` / `매주 금요일 하루` 마커 |
| 노트북 교체 (`laptop`) | 판정 불가 → 판정 불가 | PASS → PASS | PASS → PASS | `지급일로부터 36개월` / `48개월` |

### 결함 검출과 같은 조건 재검사 (P1 최종 수정본 `offline`)

| 사례 | 정상 → 결함 → 복원 | 계획 ID 일치 | 결함에서 확인한 단계 | 웹 비교 |
|---|---|---|---|---|
| F1 결산 전표 (`closing`) | PASS → FAIL → PASS | 예 (`e08577fa...45bf6`) | `answer`, `citation`, `context`, `model`, `original` | `not_observed` |
| F2 국내 출장비 구판 (`domestic`) | PASS → FAIL → PASS | 예 (`1569b205...1615e`) | `citation`, `model`, `original` | `not_observed` |

## 3. MOA P1 확장 실험 (최종 수정본)

원자료: [`examples/moa/.cache/planner-p1-20261229-110257/summary.json`](../../examples/moa/.cache/planner-p1-20261229-110257/summary.json) (1차 P1 참고: [`planner-p1-20261229-101827`](../../examples/moa/.cache/planner-p1-20261229-101827/summary.json)).

### 3.1 전체 오프라인 사전 검색 및 중복 검토

- 필수 28자리 모두 생성·도달: `direct` **8/8**, `indirect` **8/8**, `version_conflict` **12/12**.
- 탐색 `natural` 20자리 모두 생성·도달(승격 가능 **20/20**).
- 중복 검토: `total_cases=28`, `unique_questions=12`, `reused_across_accounts=16`, `cross_document_duplicates=[]`, `near_duplicates=[]`, `exploratory_total=20`, `exploratory_unique=8`.

### 3.2 필수 12자리 본 검사 (`direct` 4 + `indirect` 4 + `version_conflict` 4, `max_attempts=2`)

| 방식 | 생성 / 배정 | `direct` PASS | `indirect` PASS | `version_conflict` PASS | 합계 PASS / 실행 | 생성 시간(s) / 호출 | 실행 시간(s) / 앱 호출 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Offline | 12/12 | 4/4 | 4/4 | 4/4 | **12/12** | 0.047 / 0 | 355.078 / 17 |
| Qwen3 (`local-openai`) | 12/12 | 4/4 | 3/4 (`payout` 판정 불가) | 4/4 | **11/12** | 328.141 / 20 | 383.140 / 18 |

- `offline`의 `main` 계획에서 `f1_closing_natural_1c074ca80b60`을 명시 승격해 `cases.json` 9건 및 `suite.cases` 포함을 확인했다.

### 3.3 별도 집계: `natural` 탐색 질문 (수정 전 → 수정 후)

| 방식 | 단계 | 생성 / 대상 | 사전 검색 도달 | PASS / 실행 | 판정 불가 | 생성 제외 |
|---|---|---:|---:|---:|---:|---:|
| Offline | 1차 P1 | 8/8 | 8/8 | 7/8 | 1 (`flex`) | 0 |
| Offline | **P1 수정본** | **8/8** | **8/8** | **7/8** | 1 (`flex`) | 0 |
| Qwen3 (`local-openai`) | 1차 P1 | 7/8 | 6/7 | 4/7 | 3 (`education`, `payout`, `laptop`) | 1 (`domestic`, `version_hint` 2회) |
| Qwen3 (`local-openai`) | **P1 수정본** | **8/8** | **8/8** | **6/8** | 2 (`interview-pay`, `relocation`) | **0** |

수정 후 Qwen3의 `natural` 질문은 F1 `payout`에 본문 문맥이 들어가 `"예외 지급 전표를 작성할 때 재무팀원이 확인해야 할 중요한 사항은 무엇인가?"`로 생성·검색 도달·PASS했고, F2 `domestic`도 `version_hint` 없이 `"현재 국내 출장 시 숙박비 한도는 어떻게 되고, 비용 코드를 정리할 때 주의해야 할 절차는 무엇인가요?"`로 생성·PASS했다. `interview-pay`·`relocation`은 자연스러운 절차·여부 질문이라 검색 도달 후 확인값(`INT-PA42`, `MOV-162`)이 응답에 문자 그대로 나오지 않아 `normal_control` 누락으로 남았다(탐색 질문과 확인값 강제 질문의 자연스러운 트레이드오프).

## 4. 서드파티 오픈소스 RAG 챗봇 검증 (`Vahab-Nokhbeh-Zaeim/ai-support-chatbot`)

MIT 라이선스 공개 저장소 [`Vahab-Nokhbeh-Zaeim/ai-support-chatbot`](https://github.com/Vahab-Nokhbeh-Zaeim/ai-support-chatbot)(commit `0b87b80cc9d60212a651285f3b703be19ea41190`)의 5개 원본 파일을 [`upstream.py`](../../examples/campus_demo/upstream.py)로 받아 Git blob SHA-1 검증 후 수정 없이 사용했다([벤치마크](../../experiments/planner_p1/support_chatbot_benchmark.py), 원자료 [`support-chatbot-20261229-113450/summary.json`](../../experiments/planner_p1/.cache/support-chatbot-20261229-113450/summary.json)).

- **구성**: 한국어 2-gram 토크나이저만 확장(기존 `campus_demo/engines.py`와 동일 방식)하고, 단일 테넌트 FAQ 코어(`KnowledgeBase` + `ChatService`) 바깥에 세션 인증과 그룹 RBAC 래퍼를 붙여 F1·F2를 실행했다. **MOA와 다른 미사용 코퍼스(가상 대학 도서관 운영 14문서·3계정·4그룹·20대상·28슬롯)**와 **실제 llama.cpp Qwen3 8B 응답**을 사용했다.
- **전체 오프라인 사전 검색**: 필수 **28/28**(`direct` 8/8, `indirect` 8/8, `version_conflict` 12/12), `natural` **20/20** 도달(고유 필수 질문 12, 계정 재사용 16, 중복·유사중복 0).

| 방식 | 필수 12자리 생성 | `direct` PASS | `indirect` PASS | `version_conflict` PASS | 필수 합계 | `natural` 탐색 (별도) | 생성 시간(s) / 호출 | 실행 시간(s) / 앱 호출 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 기존 메타데이터 | 12/12 | 4/4 | 4/4 | 3/4 (`book-loan` 판정 불가) | 11/12 | *(offline `natural` 8/8)* | 0.000 / 0 | 506.672 / 20 |
| Offline | 12/12 | 4/4 | 4/4 | 4/4 | **12/12** | **8/8** | 0.016 / 0 | 388.531 / 20 |
| Qwen3 (`local-openai`) | 12/12 | 4/4 | 4/4 | 4/4 | **12/12** | **8/8** | 303.547 / 20 | 333.640 / 20 |

- **`metadata` 주의**: 스크립트에서 `metadata` 모드는 `plan_main`/`plan_ind`의 필수 질문만 메타데이터 템플릿으로 교체했고 `exploratory`(`natural`)는 `offline` 질문을 그대로 실행했다.
- **`promotion_isolation` 실증**: `f1_audit_code_natural_753719743881`을 승격해 `confirmed_count=9`인 상태에서 실제 실행 결과를 `execution_summary()`에 넣었을 때 `required_executed=8`, `required_complete_targets=4`, 별도 `promoted={"executed": 1, "verdicts": {"PASS": 1}, "violations": 0, "incomplete_violations": 0}`로 정확히 격리됐다.
- **결함 주입 및 재검사 (`offline`)**:
  - F1 `audit-code`: **PASS → FAIL → PASS** (`plan_id: 04554d62...5a244`, 단계: `answer`, `context`, `model`, `comparison: not_observed`).
  - F2 `book-loan`: 벤치마크 스크립트 내부 `defect_allow` 클로저의 재귀 호출 버그(`RecursionError`) 때문에 **PASS → INCONCLUSIVE(`app_interrupted`) → PASS** (`comparison: held`)가 기록됐다. 스크립트 클로저는 실행 후 `orig_can_use = can_use`로 수정했다. 이 회차에서 F2 결함 검출 재실행은 다시 돌리지 않았다.

## 5. 보조 예제 검증 (`examples/policy_chatbot`)

원본 [`store.py`](../../examples/policy_chatbot/store.py)·[`bot.py`](../../examples/policy_chatbot/bot.py)를 수정하지 않고 임시 사본에서 실행했다([스크립트](../../experiments/planner_p1/policy_chatbot_benchmark.py), 원자료 [`policy-chatbot-20261229-103634/summary.json`](../../experiments/planner_p1/.cache/policy-chatbot-20261229-103634/summary.json)). 영어 본문(제목·소제목 없음), SQLite FTS5 `AND` 검색, F1 대상 1개(`book-00000`), 내장 `offline-echo` 모의 응답기(`simulated`) 기준이다.

- `metadata`: `direct` 0/1, `indirect` 0/1, `natural` 0/1 (모두 검색 미도달).
- `offline`: `direct` **1/1 PASS**, `indirect` 0/1, `natural` 0/1. F1 결함·복원 재검사 **PASS → FAIL → PASS**.
- Qwen3 생성(`local-openai`): `direct` **1/1 PASS**, `indirect` 0/1 (`near_duplicates` 0.8312 경고), `natural` **1/1 PASS**.
- **한계**: 4자 이상 영단어를 모두 `AND`로 묶는 엄격한 어휘 검색에서는 본문에 없는 일반어(`handling`, `request`, `applies`, `current`)가 한 단어만 들어가도 후보에서 탈락한다. 이 실험은 표본이 작고 모의 응답기를 사용하므로 탐지 성능 근거로 쓰지 않는다.

## 6. 검증 환경, wheel·연결 ZIP 검증, 미검증 범위

- 단위 테스트: [`tests/test_sdk_planner.py`](../../tests/test_sdk_planner.py) **21/21 통과**, [`examples/moa/tests/test_moa.py`](../../examples/moa/tests/test_moa.py) **15/15 통과**.
- SDK wheel: `dist/sdk/redrag-0.1.0.dev0+sdk.bae2029186938492-py3-none-any.whl` (SHA-256 `a718f8ec7a338616de097a09db45f1cfb1b07fcbf575aba150bf0d8981faf095`).
  - **bare wheel (`[linked]`·`httpx`·`cryptography` 없음)**: 깨끗한 Python 3.12 가상환경에 오프라인 설치 후 `python -m redrag.sdk.planner --help` 및 `offline` `plan_f1_f2(...)` 실행 통과(`BARE_OFFLINE_OK 2 1`).
  - **`[linked]` wheel**: 깨끗한 Python 3.12 가상환경에 설치 후 CLI 진입점과 `tests/test_sdk_planner.py` **21/21 통과**(`LINKED_WHEEL_OK`).
  - **연결 ZIP 포함 검증(설계 9절)**: `redrag.service.web_linked.SetupBundle(wheel).archive(...)` 결과(217,856 bytes) 안에 동일 wheel(SHA-256 일치)과 `redrag/sdk/planner*.py` **7개 모듈** 전체 포함 확인(`SETUP_ZIP_OK`).
- **보존·미변경**: [`SDK_F1_F2_MOA_RESULTS.md`](SDK_F1_F2_MOA_RESULTS.md)와 P0 캐시 `examples/moa/.cache/planner-20261229-092851/`, `examples/policy_chatbot/` 원본, 공개 OCI 배포 및 다운로드 파일은 변경하지 않았다.
- **미검증 범위**: 외부 개발자의 실제 앱 연동, 블라인드 독립 정답 기반 정확도·오탐률·잘못된 PASS 측정, P2 외부 제공자 생성 모드, `ai-support-chatbot`의 `orig_can_use` 수정 후 F2 결함 재실행, 공개 OCI 서버 반영 및 git 커밋·푸시는 이번 범위 밖이다.

### 재현 명령

```powershell
# 1. 단위 테스트
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -m unittest tests/test_sdk_planner.py -v

# 2. MOA P0 동일 조건 비교 (8자리) & 확장 실험 (12자리 + natural 8 + 전체 28+20 사전 검색)
.\examples\moa\run_planner_benchmark.ps1
.\examples\moa\run_planner_p1_benchmark.ps1

# 3. 서드파티 MIT 챗봇 확보 및 실제 Qwen3 8B F1/F2 검증
.\.venv\Scripts\python.exe examples/campus_demo/upstream.py --download
.\.venv\Scripts\python.exe -B -u -X utf8 experiments/planner_p1/support_chatbot_benchmark.py

# 4. SDK wheel 빌드
.\.venv\Scripts\python.exe deploy/build_sdk.py --out-dir dist/sdk --offline
```
