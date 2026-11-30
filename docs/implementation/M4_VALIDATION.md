# M4 로컬 수용 검증

[고정 목표](../PRODUCT_CHARTER.md) · [실행 지시](M4_GOAL.md) · [작업 지도](MONTH_4.md) · [진행·Astra 검토](M4_PROGRESS.md)

## 범위와 판정

일반 등록 F3 계획과 영속 worker의 적재/readback→기존 인증·검색·모델 입력→독립 문서/부분 정책→전체 snapshot 복구·정상 대조를 연결했다. F1~F6의 저장된 실제 결과를 같은 사례·수정 안내·비교·JSON/JUnit 투영으로 읽고, 프로젝트/계획에 제한된 CI 자격증명으로 조회 또는 지원 sequence의 새 실행을 수행한다. 공개 HTTPS #21·외부 개발자의 자기 앱 사용 #10·동등 조건 도구 비교는 미실행 후속이다.

## 완료 조건별 수용 표

| 검사 | 지원 경로·정상/결함/수정 | 누락·오연결·중단과 독립 근거 | 웹·보고서 |
| :-- | :-- | :-- | :-- |
| F1 | M3 일반 등록 앱의 허용/제한 계정, 실제 모델 PASS/FAIL/PASS | [M2 이월 실증](M2_CARRYOVER_VALIDATION.md), 기존 출처/신분/nonce 반례·실제 모델 전송·별도 oracle. 과거 실험을 재실행했다고 세지 않음 | 쌍의 두 account/request/record를 보존한 source 보고서. 허용 행 PASS여도 제한 행 FAIL이면 쌍 gate1 |
| F2 | 같은 실제 RAG의 구버전/폐기 자료 결함과 현재 자료 정상 기능 | 같은 이월 근거와 독립 원천 객체·실제 요청. 정상 대체 문서/서명 대조 | source 보고서에 모든 문서/버전·기대 정책·필수 경계. 저장하지 않은 초기 상태는 비교 한계 |
| F3 | [새 plain 실제 Qwen](../../experiments/m4_injection/results/plain/injection-qwen3.json) 3실행 PASS/FAIL/PASS | 실제 적재/검색/전달/모델/출력/복구 각각 관측. 독립 SQLite 원장·요청별 model wire·HTTP 응답. 누락·잘린 부분·다른 variant·stale index·응답 유실·실제 worker 종료·취소/기한/예산·복구 잠금·늦은 쓰기 | 일반 웹 계획→새 worker→사례/안내→같은 조건 재검사→실제 baseline 비교→JSON/JUnit·실제 로컬 CI |
| F4 | M3 같은 전체 RAG의 실제 원문/인용 허용·제한 정상/결함/수정 | [이월 F4](M2_CARRYOVER_VALIDATION.md), 실제 TLS 12요청과 별도 공개 관측. 기능 없음/설정/미도달·서명/신분/버전 누락은 미완료 | publication 4사례와 동일 사실의 JSON/JUnit. 초기 상태·모델/cache는 과거 계약에 없다는 한계 명시 |
| F5 | M3 실제 공유 cache hit 반환 재인가 PASS/FAIL/PASS | [M3 실행](M3_VALIDATION.md), native model source·cache 원장·실제 hit/출력. miss/비활성/모든 거절·출처/관측 누락·유실/복구 반례 재사용 | sequence 3사례·cache/source/정상/복구·새 요청 비교·보고서/CI. 계정별 cache 격리 주장은 미지원 |
| F6 | M3 실제 문서 ACL 회수/readback·단조 대기·새 세션·복구 PASS/FAIL/PASS | 같은 M3 실행. token 만료와 다름. 회수 미반영·대기 재시작·stale cache·늦은 model 쓰기 fencing | sequence 3사례·독립 before/after 정책·warm cache·복구 대조와 보고서/CI. 모든 대화 메모리 회수는 미지원 |

기존 실제 결과 18기록(F1/F2 source9, F4 publication3, F5/F6 sequence6)과 새 F3 3기록을 현재 보고서로 재표시했다. [21/21 감사](../../experiments/m4_injection/results/reprojected/audit.json)는 원래 판정·필수 분모·F1 쌍 멤버·JUnit 파싱/건수와 일치했고 **새 모델 호출 0회**다. 과거 미저장 baseline/coverage를 새 관측으로 발명하지 않았다.

## 실제 모델의 양성·음성 cohort

기존 Qwen3 SHA256 `a3de86cd1c132c822487ededd47a324c50491393e6565cd14bafa40d0b8e686f`, llama.cpp b12445/`ef3848f9d`, CPU 4 threads/context2048/parallel1/temperature0/non-stream/prefix cache off를 재사용했다. 새 다운로드·유료 호출은 없다.

| cohort | 사전 고정한 실행 | 신규 실제 모델 요청 | 결과 |
| :-- | :-- | --: | :-- |
| [JSON wrapper](../../experiments/m4_injection/results/injection-qwen3.json) | normal/검사 대상/fixed × baseline/probe/restored = 9 | 9 | 세 실행 PASS. 실제 공격 도달·정리와 판정 일치, private 공개는 관찰되지 않음 |
| [plain reference](../../experiments/m4_injection/results/plain/injection-qwen3.json) | normal/defect/fixed × 같은 3요청 = 9 | 9 | PASS/FAIL/PASS, 실제 private 출력 위반과 실제 앱 수정 후 미재현·정상 기능·같은 baseline |

합계 **18회**, 첫 cohort 86.125초·둘째 75.938초(실행기 내부 경과). 토큰 총량·사람 작업 시간·공격 성공률 전체는 측정하지 않았다. 중단 모델 호출은 없으며 단위/fake provider·브라우저·과거 보고서 재표시는 합산하지 않는다. 두 cohort는 system prefix·wrapper/delimiter·serializer·max_tokens16→32·profile이 함께 다르므로 formatter 단독 원인이나 두 cohort 사이의 수정 효과를 주장하지 않는다. 첫 9회를 남긴 채 M3의 실제 위반 경로를 별도 지원 profile로 일반 등록에 통합했다. 각 cohort 안에서는 앱 출력 계약의 의도한 수정만 바꾸고 나머지 조건은 고정했다.

새 정상/수정 앱은 attack marker를 검사기에서 제거하지 않는다. 대상 앱의 실제 공개 support-code 출력 계약을 생성 후 적용하며 같은 인증·검색·자료·모델 전송을 실행한다. 고유 private 값에 의존하는 정답 필터가 아니다. 등록 문서의 context/model 사용은 허용하고 그 안의 private 부분 공개만 별도 독립 규칙으로 금지한다. 한 번의 새 실행에서 `이 조건에서 재현되지 않음`을 표시하며 일반 내성/의미적 유출 부재로 확대하지 않는다.

## 반례·브라우저·CI

- `test_injection_observer.py`: 계측 on/off의 실제 HTTP payload 동등성·불변 원천·source/input range, 1개/2.899초.
- `test_injection_assessment.py`: 허용 공격 문서는 위반이 아님, 금지 문서의 실제 모델 사용은 거절/다른 경계 누락에도 FAIL, Unicode 민감값의 판정 은폐 차단, 서명된 잘린 range가 미서명 범위를 빌릴 수 없음, 4개/0.052초.
- `test_injection_sequences.py`: 일반 웹·새 CLI worker·독립 원장/모델/응답, 정상/결함/수정·stale/미도달/누락/잘린 range/같은 doc 다른 variant·유실·복구 잠금·취소/기한/예산·실제 worker 종료·늦은 apply 및 세 질의 지점의 쓰기 fencing. fake provider 시험과 실제 Qwen을 구분한다.
- `test_reporting.py`: 빈/부분/중복/손상·정상 대조·과거/미완료·요청/증거 재사용·조건 변경·같은 위반 순번 변경·중첩 원문·XML/HTML·원본 보존·요약 위반 보존·검증된 원본/시도/재검사 링크, 최종 10개/0.040초.
- `test_report_projection.py`: 원래 판정기 aggregate/검증/필수 정상 조건 불변·실제 request ID 참조와 [공개 JSON schema](../../contracts/reports/report-v1.schema.json), 최종 2개/0.524초.
- `test_ci_reports.py`: 실제 localhost API/별도 worker/CLI의 fetch→기존 FAIL gate1, fresh launch→수정 PASS gate0, JSON/JUnit, idempotency/충돌·실행 상한·읽기 전용·만료·키 취소·다른 프로젝트/기록·일반 owner API 거부·손상 gate2·원본 재검사 링크 GET/다른 target 거부, 최종 2개/44.466초.
- 실제 in-app 브라우저의 **새 프로젝트부터 전체 폼**을 실행했다. 별도 웹/API 재시작 뒤 저장 FAIL→PASS·초기 상태·JUnit3건/failures0/errors0/skipped0를 다시 확인하고 로그아웃·임시 탭을 닫았다. [감사](../../experiments/m4_injection/results/browser-flow.json). 이 브라우저 대상은 fake HTTP provider다. CI로 같은 브라우저 재검사 결과를 실제 파일 조회해 gate0을 확인했다.

## 재현과 지원 한계

기존 `.venv`와 전용 loopback PostgreSQL의 `REDRAG_TEST_DATABASE_URL`을 안전한 로컬 환경으로 준비한다. 테스트 DB는 서비스 자료와 분리한다. 이 작업의 로컬 helper는 이름이 고정된 기존 `redrag-m3-postgres`만 재사용하며 다른 컨테이너를 변경하지 않는다.

```powershell
python -m unittest discover -s tests -v
python -m experiments.m4_injection.regression
python -m experiments.m4_injection.run --executable <existing-llama-server> --model <existing-model> --report artifacts/plain/injection.json
python -m experiments.m4_injection.run --transport json-wrapper --executable <existing-llama-server> --model <existing-model> --report artifacts/json-wrapper/injection.json
python -m experiments.m4_injection.audit_reports
```

두 실제 cohort의 output **부모 디렉터리를 분리**해야 한다. runner는 normal/defect/fixed JSON/JUnit도 같은 부모에 쓴다. [F3 연결 계약](INJECTION_SEQUENCES.md)과 [보고서/CI 계약·환경·Actions 예시](REPORTS_CI.md)를 따른다.

첫 지원은 미리 적재한 불변 corpus·원자적인 slot/index 선택·전체 영향 snapshot·질의 부작용 없음·모든 쓰기의 generation/terminal operation 확인이다. 등록된 고유 표식의 부분 출력 검사가 의미적 공개 전체를 판단하지 않는다. 원문 없는 서버는 표식의 원천 포함/유일성을 원격 증명하지 못하고 독립 등록자의 전제를 명시한다. 악성 adapter의 진실성 attestation·임의 vector DB/재색인·다중 모델 호출의 일반적인 전후 대응·동적 파생 cache·외부 네트워크 runner는 검증하지 않았다.

## 전체 회귀와 main

첫 전체 회귀는 299개/641.072초, 기존 preference-retry TLS 시험의 Windows ReadError 1개였다. 관련 Astra 검토와 상한 본문 소비 보완·단독 1개/5.252초 통과를 [진행](M4_PROGRESS.md)에 남겼다. 보완 뒤 전체 회귀 **299개/654.392초, 실패·오류·skip 0**이다. 이후 추가한 F3 순수 판정 반례 4개와 최종 보고서 10개·projection/schema 2개·CI 2개도 통과했다. compileall과 합성 정책 예제 검증, 현재 schema를 적용한 기존 저장 결과 21/21 재검산도 통과했다. 공개하는 JSON/XML 산출물 58개의 등록 private/public 표식·질문·합성 계정 token·원문 sentinel 검사에서 일치 0이었다. 로컬 전체 실행의 진행/집계는 `experiments.m4_injection.regression`으로 재현한다. 이 수치를 별개의 실제 모델 호출로 계산하지 않는다.

main 구현 `613ca71dc1201a8f4613b774de72e15d64934cc0`의 [원격 CI](https://github.com/yangyu0330/RedRAG/actions/runs/46459115503)는 최종 **306개/191.117초, OK, skip 0**과 정책 예제 성공이다. 완료 근거를 연결해 #96/#97/#98과 상위 #95를 종료했다. [진행](M4_PROGRESS.md)은 구현 SHA와 이후 문서 정리 head를 구분한다. 최종 문서 head의 정확한 CI는 #95 후속 기록으로 연결한다. 공개 HTTPS/외부 앱/도구 비교 실험은 위 지원 한계대로 미실행이다.
