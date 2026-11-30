# GUARDIANS 26: RedRAG 적용 재점검과 반영

검토일: 2026-11-30. 코드 기준: `origin/main`의 `611422f9f2cbaa5e5378f77f306e96ea08cce88e`.

## 결론

21개 세션의 활용 제안을 다시 대조한 결과, 지금 필요한 변경은 **저장된 판정에 원인별 확인 방법과 경계별 수정 안내를 연결하는 것**이다. 독립 정책·출처 검증·누락 처리·재검사 비교는 이미 구현돼 있다. 이 기능을 새로 만들거나 토스의 운영 플랫폼 전체를 도입하는 것은 현재의 검증 공백을 해결하지 않는다.

이번에는 F1/F2 출처 검증, 저장 실행, F4 원문·인용 검토 및 비교 화면에 고정 안내를 추가했다. 안내는 기록된 사유 코드와 위반 경계에서 선택한다. 대상 코드의 구체적 원인을 추측하거나 저장 판정을 바꾸지 않는다. LLM 호출이나 새로운 인프라 의존성은 없다.

예를 들어 `receipt_authentication_failed`는 이제 서명 또는 요청 연결 검증 실패라는 설명과 함께, 관측 키 개정·계정·요청·버전을 로컬에서 대조하라는 안내를 제공한다. `model_use`의 확인된 위반에는 실제 전송 직전의 문서 사용 정책과 중간 요약·캐시 입력을 점검하도록 안내한다. 위반과 일부 증거 누락이 함께 있으면 두 정보와 각각의 다음 조치를 모두 보존한다.

이 변경은 [고정 목표](../PRODUCT_CHARTER.md)의 “근거·수정 권고 확인 → 수정 → 재검사”를 보완한다. [검증 계획 H4](../VALIDATION_PLAN.md)의 사용성 가설을 구현으로 지원하지만, 개발자의 수정 시간 단축이나 탐지 성능 향상을 실증한 것은 아니다.

## 자료와 검토 범위

- [토스 공식 행사 페이지](https://toss.im/guardians-26)와 여기서 연결하는 [전체 발표자료 ZIP](https://static.toss.im/GUARDIANS26_session_slides.zip), [공식 다시보기 목록](https://www.youtube.com/playlist?list=PLSlwhZ7xh_jo)을 사용했다.
- 최초 조사에서는 트랙 21편의 PDF 932쪽과 영상의 세션별 한국어 스크립트를 확인했다. 이번에는 공식 ZIP을 다시 받아 21편의 관련 페이지를 확인하고 최신 코드·테스트·이슈에 대조했다. 영상 링크는 최초 조사에서 확인한 공식 챕터 시작점이다. 이번 작업에서 영상을 모두 다시 시청했다고 주장하지 않는다.
- 아래 쪽수는 ZIP 안의 `A-1`~`C-7` PDF 기준이다. 키노트 31쪽은 21편 집계에서 제외한다. 다른 조직의 운영 수치·정확도는 RedRAG의 효과 근거로 전용하지 않는다.
- 현재 구현과 남은 조건은 [M2 작업 지도](../implementation/MONTH_2.md), [진행 기록](../implementation/M2_PROGRESS.md), [추적 이슈 #27](https://github.com/yangyu0330/RedRAG/issues/27)을 확인했다.

## 21편별 최종 판단

`이번 반영`은 아래의 공통 안내 개선으로 반영했다는 뜻이다. 세션마다 별도 기능을 추가했다는 의미가 아니다. `기존 유지`는 관련 부분이 현재 코드에 있으므로 보존한다는 뜻이며, 발표 내용 전체를 구현했다는 의미가 아니다.

| 세션 · 공식 영상 | 다시 확인한 근거 | RedRAG 대조와 판단 |
|---|---|---|
| A1 [Detection as Code](https://www.youtube.com/watch?v=EmUwMH-VJB8&t=0s) | p.16, 31: 규칙 원본·검증·배포 형상과 검토 단계 분리 | **기존 유지.** 독립 정책 개정·계약 검사와 CI가 존재한다. [정책 저장](../../src/redrag/service/web_archive.py), [CI](../../.github/workflows/ci.yml). 고객 정책 자동 배포·롤백은 현재 제품 지원 경로가 아니다. |
| A2 [망분리 규제 환경에서 AI Agent로 SOC를 대체하는 과정](https://www.youtube.com/watch?v=EmUwMH-VJB8&t=1117s) | p.26–27: 조회 실패·0건·권한 오류를 정상으로 읽는 문제; 보고서와 실제 도구 기록 대조 | **이번 반영.** [판정기](../../src/redrag/core/judge.py)의 불확실성 처리를 유지하고, 서명·요청·출처·종료 증거의 부족 원인과 확인 방법을 화면에 연결했다. |
| A3 [AI는 공격자일까, 분석가일까](https://www.youtube.com/watch?v=EmUwMH-VJB8&t=2139s) | p.9, 22: 로컬 LLM은 분석 초안, 사실·추정·미확인은 원본으로 대조 | **기존 유지.** 판정은 [독립 정책과 검증 증거](../../src/redrag/core/judge.py)로 수행한다. 설명을 위해 로컬 모델을 새로 도입할 필요는 확인되지 않았다. |
| A4 [AI 기반 Alert Triage](https://www.youtube.com/watch?v=8mNMOso1kGY&t=0s) | p.19–20, 26: 근거 부족을 사유 있는 보류로 처리하고 코드 조건으로 결정 | **이번 반영.** INCONCLUSIVE의 다음 확인과 확인된 FAIL의 수정 방향을 구분했다. 알람 자동 종결·담당자 통보 기능은 도입하지 않았다. |
| A5 [자율형 보안운영체계 구축기](https://www.youtube.com/watch?v=8mNMOso1kGY&t=1280s) | p.23–27, 46: 정규화한 단계와 근거, 미분석·실패 가시성 | **기존 유지.** [사례 집계](../../src/redrag/core/judge.py), [실행·미실행·후속 시도 화면](../../src/redrag/service/web_runs.py)이 존재한다. SOC 에이전트·오케스트레이터 추가는 필요하지 않다. |
| A6 [First Signal Second LLM](https://www.youtube.com/watch?v=8mNMOso1kGY&t=2319s) | p.14–25: 빈도·엔트로피·신호 대 잡음비를 이용한 관제 우선순위 | **미채택.** 현재 RedRAG의 질문은 개별 요청의 문서 정책 위반이다. 이벤트 빈도 점수는 권한 위반의 증명이 아니며, 현재 처리량·라벨 데이터로 우선순위 효용도 검증되지 않았다. |
| A7 [AI에게 보안 업무를 맡겼더니](https://www.youtube.com/watch?v=8mNMOso1kGY&t=3686s) | p.27–31: 수집에서 빠진 ENI를 정상으로 추정; 자산 연결·기준 정정 | **이번 반영.** [독립 출처 연결](../../src/redrag/core/provenance.py)은 이미 존재한다. 문서 원천 미연결과 관측 범위 부족을 설명하고 실제 전달 부분·모델 입력 연결을 확인하도록 보완했다. |
| B1 [엔드포인트 보안 통제, 데이터로 증명하기](https://www.youtube.com/watch?v=-9kHlHhZERQ&t=0s) | p.16, 40: 데이터 없음은 판단 불가; 필수 통제 누락을 별도로 처리 | **이번 반영.** 필수 범위 집계는 기존 판정기를 유지한다. F4의 기능 없음·설정 미완료·경로 미도달·증거 없음에 서로 다른 안내를 제공한다. 단말 신뢰 등급을 서비스 안전 점수로 도입하지 않는다. |
| B2 [엔드포인트 위험 평가 플랫폼 내재화 과정](https://www.youtube.com/watch?v=-9kHlHhZERQ&t=1082s) | p.14–16: 서버 상태와 실제 단말 상태의 교차 확인 | **기존 유지.** 앱이 주장한 문서 메타데이터와 [독립 출처·전송 관측](../../src/redrag/observer/provenance.py)을 구분한다. 서명 자체가 관측기의 모든 내부 동작을 증명하는 것은 아니며 지원 관측 경계는 유지한다. |
| B3 [토스 맞춤형 ZTNA, Titan 배포 운영기](https://www.youtube.com/watch?v=8yN4vkMsJCo&t=0s) | p.5–8: 같은 URL에서도 요청 본문의 실제 작업에 따라 권한이 다름 | **기존 유지.** [요청·계정 바인딩](../../src/redrag/service/web_identity.py)과 `context_read`, `model_use`, `source_fetch`, `cite`를 분리한다. HTTP 주소가 같다는 이유로 동일 권한으로 취급하지 않는다. ZTNA 프록시 구축은 범위 밖이다. |
| B4 [ZTNA 정책 변경도 배포다](https://www.youtube.com/watch?v=8yN4vkMsJCo&t=1176s) | p.22–28, 31–35: 실제 정책 엔진·기대값·정책 변경 및 평가 경로를 함께 확인 | **기존 유지.** [비교 화면](../../src/redrag/service/web_runs.py)은 정책 완화·문서 삭제·필수 범위 축소를 구분하고, 동일 초기 상태가 미확인인 PASS를 수정 완료로 올리지 않는다. RedRAG에서는 대상 앱의 실제 인증·검색 경로를 실행하되 기대 정답은 별도 정책으로 유지한다. 대상 ACL을 정답으로 재사용하면 안 된다. |
| B5 [ZTNA 정책에도 제로 트러스트를](https://www.youtube.com/watch?v=8yN4vkMsJCo&t=2315s) | p.17–20, 24–30: 로그 0건과 정책 밖의 그룹·경로 변화; 배포 후 기대/실제 대조 | **후속 검토.** 현재 버전·조건 지문과 [서명 상태 조회](../../src/redrag/service/web_runs.py)는 보존한다. 실제 ACL 회수·캐시 상태 변화는 F5/F6의 대상 제어·readback·복구 연동 뒤 검증해야 한다. 주기 감시 스케줄러를 먼저 추가하지 않는다. |
| B6 [SSORBIT, 보안솔루션 관리 안정궤도 안착 시키기](https://www.youtube.com/watch?v=-9kHlHhZERQ&t=2215s) | p.24–31: 버전 있는 기준 설정과 수집한 실제 설정의 차이 | **기존 유지.** [저장 계획과 재검사](../../src/redrag/service/web_source_reviews.py)는 정책·자료·관측기·질문·조건을 보존한다. 범용 설정 수집이나 업로드한 어댑터 실행은 현재 지원 계약에 필요하지 않다. |
| B7 [대딸깍의 시대, AI가 우리를 자유케 하리라](https://www.youtube.com/watch?v=-9kHlHhZERQ&t=3329s) | p.13–16, 27: 초안의 부분 일치와 검수 필요; 문구 존재를 적합으로 오인 | **미채택.** LLM 초안의 일치율을 접근권한 검사 정확도로 사용할 수 없다. 자연어 정책 문구가 있다는 이유로 PASS를 주는 경로를 추가하지 않는다. 설명 자동화는 근거 인용과 오답 평가가 준비된 뒤 별도로 판단한다. |
| C1 [AI Agent Team 활용 취약점 점검 및 관리](https://www.youtube.com/watch?v=uW5SSxwafGs&t=0s) | p.51–55: 기준 없는 에이전트 판단의 변동; 근거를 통한 검증과 재점검 | **미채택.** 다중 에이전트 구조의 필요성은 확인되지 않았다. [결정적 판정·반례 시험](../../tests/test_source_provenance.py)과 기존 검증 프로세스를 유지한다. 에이전트 합의를 독립 정답으로 취급하지 않는다. |
| C2 [인프라 취약점 진단, 실행 자동화를 넘어 운영 체계로](https://www.youtube.com/watch?v=Wof9PM46RRs&t=0s) | p.62–69: 회차·근거·조치 사유와 이력 연결 | **이번 반영.** 기존 결과·재검사 링크에 원인별 다음 확인과 경계별 수정 방향을 연결했다. 운영 조직용 자산 관리·할당 기능은 이번 변경에 필요하지 않다. |
| C3 [AI에게 일을 Toss! feat. VulnOps](https://www.youtube.com/watch?v=uW5SSxwafGs&t=1229s) | p.20–21, 32–34: 발견·판정·조치·이행점검 이력 | **기존 유지.** [위반 비교](../../src/redrag/service/web_runs.py)는 여러 시도의 동일 위반을 연결하고 미실행·증거 만료·미확인을 구분한다. 영구 finding 원장과 업무 할당은 현재 보관 기간·외부 사용자 사용을 검증한 뒤 별도 설계할 일이다. |
| C4 [소규모 보안팀에서 AI로 보안 도구를 직접 만든 이야기](https://www.youtube.com/watch?v=uW5SSxwafGs&t=2328s) | p.60–67: 조사→구현→검증, 도구·환경·결과 대조 | **기존 유지.** 최신 코드에서 부족한 부분을 찾고 격리 DB·판정 반례·실제 HTTP 화면 응답으로 검증한다. 이 개발 절차를 제품의 새 기능으로 계산하지 않는다. |
| C5 [Red Teaming 기반의 AI Security Assessment](https://www.youtube.com/watch?v=Wof9PM46RRs&t=1068s) | p.16–17, 24–26: 변동하는 답변과 계정·도구·데이터 경로의 구조적 근거 구분 | **기존 유지.** [실제 인증 신분](../../src/redrag/service/web_identity.py), [사용 단계 판정](../../src/redrag/core/judge.py), [F4](../../src/redrag/core/f4_review.py)에 이미 반영돼 있다. 고객 앱의 실제 결함 수정 전후 검증은 #27의 남은 수용 조건이다. |
| C6 [토스 AI 보안 2.0](https://www.youtube.com/watch?v=Wof9PM46RRs&t=2240s) | p.69–70, 75, 79: 실행 공간·모델·도구·데이터 접근 경로 통제 | **후속 검토.** 기존 비밀 저장·연결 대상 제약을 유지한다. 배포 격리와 운영 통제는 [HTTPS 배포 #21](https://github.com/yangyu0330/RedRAG/issues/21)에서 실제 구조에 맞춰 검증한다. 대규모 AI/MCP 게이트웨이 도입의 필요성은 없다. |
| C7 [AI로 정보보호 관리체계를 더 단단하게](https://www.youtube.com/watch?v=Wof9PM46RRs&t=3452s) | p.22, 37–45: 선언한 통제와 실제 이행·미흡·재확인 분리 | **기존 유지.** [필수 범위와 실행 결과](../../src/redrag/core/judge.py)를 구분하고 미실행을 분모에 남긴다. 기업 관리체계 성숙도를 RedRAG 전체 안전 점수나 규정 준수 인증으로 확장하지 않는다. |

## 반영한 코드와 완료 조건

| 변경 | 이전 | 이번 반영 |
|---|---|---|
| [공통 안내](../../src/redrag/service/web_guidance.py) | 화면마다 사유 설명이 일부만 존재 | 고정 코드의 원인·다음 확인, 위반 경계별 수정 방향, 동일 조건 재검사 안내 |
| [F1/F2 출처 검증](../../src/redrag/service/web_source_review_views.py) | 대부분의 불확실성을 내부 코드로만 표시 | 원래 사유 코드와 한글 설명·조치 병기, 허용 문서/정상 답변 근거 부족 안내 |
| [저장 실행](../../src/redrag/service/web_runs.py) | 위반 규칙과 불확실성 코드 중심 | 확인된 위반에 수정 방향, 미확인 범위에 별도 확인 방법 |
| [F4 결과·비교](../../src/redrag/service/web_publication_views.py) | 원문·인용 사유 이름만 표시 | 기능 없음·설정 부족·경로 미도달·관측 누락별 조치, 허용 계정이 차단된 정상 기능 실패 안내 |
| [회귀 시험](../../tests/test_web_guidance.py) | 안내와 판정의 일관성을 직접 검증하지 않음 | 실제 판정기 출력의 혼합 FAIL/미확인, 잘못된 서명, 정상/문서 미도달, 새 사유 코드, HTML 이스케이프, 렌더링 전후 원본 보존 검사 |

완료 조건은 ① 알려진 불확실성을 사용자 행동에 연결 ② 확인된 위반과 미확인 범위 동시 보존 ③ 정상 기능 실패를 별도로 안내 ④ 알 수 없는 사유에도 화면이 깨지거나 성공을 추정하지 않음 ⑤ 기존 웹·판정 테스트 유지다. 안내는 수정 성공을 보장하지 않으며 결과의 독립 증거를 대신하지 않는다.

## 검증 결과와 남은 의존성

판정 스키마·정책 규칙·DB 마이그레이션은 변경하지 않았다. 기존 로컬 Python 환경과 이번 작업 전용 PostgreSQL 컨테이너에서 다음을 확인했다.

- `python -m unittest discover -s tests -v`: **243개 실행, 242개 통과, 환경 설정 오류 1개**. 오류는 `run_direct_pair.py`가 테스트 DB·사용자 이름으로 `redrag_test` 또는 `redrag_ci`만 허용하는데 처음에 `redrag_guardians`를 사용했기 때문이다. 판정이나 렌더링 실패가 아니었다. 전체 실행은 271.093초였다.
- 같은 격리 컨테이너에 허용된 `redrag_ci` DB·사용자를 준비한 뒤 `python -m unittest test_m1_validation.MatchedControlTests.test_direct_contract_full_local_api_db_path_with_fake_model -v`를 재실행해 **1개 통과**(22.937초). 따라서 243개 모두에 통과 결과를 확보했다. 테스트 코드를 완화하지 않았다.
- 새 반례 시험 7개 및 기존 PostgreSQL 웹 시험에서 잘못된 서명·문서 미관측·혼합 FAIL/미확인·F4 기록 비교 안내를 확인했다. 원래 판정·증거의 보존과 알 수 없는 사유의 HTML 이스케이프도 검사했다.
- `python examples/python/validate_policy.py examples/integration/policy.example.json` 통과. 조사 문서의 로컬 링크와 21개 세션 행, `git diff --check`도 확인했다.
- 실제 브라우저에서 제품 렌더러·스타일로 만든 F1/F2, 저장 실행, F4의 **합성 미리보기**를 확인했다. 실제 계정·저장·조회 경로는 PostgreSQL HTTP 통합 시험에서 확인했다. 이번 미리보기 자체가 외부 앱의 실제 사용 검증을 의미하지는 않는다.

재현 시 개발 의존성을 준비하고 격리 PostgreSQL의 `REDRAG_TEST_DATABASE_URL`을 설정한다. 별도 worktree에서 기존 가상환경을 재사용하면 `PYTHONPATH`에 해당 worktree의 `src`, 저장소 루트 및 개별 시험 시 `tests`를 지정해야 한다. 테스트 DB에는 사용 중인 서비스 데이터를 넣지 않는다. 로컬 상세 실행 로그는 작업 worktree의 무시 경로 `artifacts/guardians26/tests.log`, `retest.log`에 남겼다.

이번 안내 보완으로 [#27](https://github.com/yangyu0330/RedRAG/issues/27)의 실제 등록 앱 F1/F2·F4 권한 결함 수정 전후 실증을 완료했다고 볼 수 없다. [외부 개발자 자가 연동 #10](https://github.com/yangyu0330/RedRAG/issues/10), [HTTPS 배포 #21](https://github.com/yangyu0330/RedRAG/issues/21)도 별도 의존 작업이다. 모델 호출이나 외부 개발자 실험을 추가로 수행하지 않았다.
