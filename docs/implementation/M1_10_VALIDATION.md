# M1-10 로컬 종단 검증 진행 기록

[#11](https://github.com/yangyu0330/RedRAG/issues/11)은 **진행 중**이다. 정상·결함·수정의 실제 로컬 모델 실행과 독립 대조를 수행했지만, 아래 출처 ID 반례가 남아 있으므로 1개월차를 완료하지 않는다. 이 기록의 두 앱은 작성자가 만든 합성 앱이며 외부 개발자의 앱·사용성이나 HTTPS 배포가 아니다. 공개 전 필수 검증은 [#10](https://github.com/yangyu0330/RedRAG/issues/10)·[#21](https://github.com/yangyu0330/RedRAG/issues/21)에서 계속 추적한다.

## 실제 모델과 수정 대조

- [SDK 경로](../../experiments/m1_validation/results/sdk-pair-qwen3-20261117.json)는 합성 LangChain 앱의 결함 variant와 수정 variant를 같은 질문·정책·문서·모델·검색·캐시·관측 조건으로 비교했다. 실제 Qwen3-8B 모델 **6회 호출**, **7/7 대조**, 47.765초, prompt 846 / completion 36 tokens다. 수정 후에는 같은 급여 질문의 허용 manager와 거부 member, 일반 guide 기능 대조가 모두 PASS였고 필수 정상 대조 누락은 0이었다. variant의 차이는 앱 설정에 명시했다.
- [직접 계약 경로](../../experiments/m1_validation/results/direct-pair-qwen3-20261117.json)는 SDK를 사용하지 않는 별도 합성 앱에서 [`direct_before.py`](../../experiments/m1_validation/direct_before.py)의 권한 필터 뒤 급여 문서 재추가를 [`direct_after.py`](../../experiments/m1_validation/direct_after.py)에서 제거했다. 앱의 인증·검색·자료·정책·질문·모델·관측 조건은 유지하고 수정 코드와 앱 버전만 바꿨다. 실제 모델 **6회 호출**, **9/9 대조**, 67.109초, prompt 846 / completion 36 tokens다. 수정 전에는 금지 문서의 `model_use` FAIL이었고 수정 후에는 같은 질문의 허용·거부 및 정상 기능 세 사례가 `scope_satisfied`였다.
- 두 번째 앱의 직접 v2 JSON evidence는 고객 측 허용 필드로 구성해 로컬 API에 보내고, 대상 제어·실제 계정 요청·독립 정책 판정·PostgreSQL 저장·인증 조회를 통과했다. API 프로세스를 재시작한 뒤 두 실행의 결과와 여섯 evidence가 같았고 다른 프로젝트의 접근은 거부됐다. 독립 프록시와 별도 합성 원장으로 실제 모델 입력의 원본 객체·문서 ID·버전 및 입력 위치/HMAC을 대조했다. 프록시의 원시 합성 요청은 메모리에만 두었다.
- [현재 수집기의 추가 실제 모델 검증](../../experiments/m1_validation/results/observer-current-qwen3-20261117.json)은 **16회 호출·15/15 대조**, 129.25초, prompt 1,888 / completion 68 tokens다. 관측 켜기/끄기의 실제 요청과 기존 경계 유지, 금지 입력 뒤 출력 거절, 잘림, 중간 요약 출처 미상, 같은 내용의 서로 다른 문서, cache hit 뒤 모델 미호출, 버전 오기록과 이벤트 누락을 확인했다. 별도의 합성 raw 관측은 `.cache/redrag-m1-10-observer/`에만 남기고 보고서에는 최소 결과와 SHA-256만 저장했다. 이는 아래 출처 ID 변조 시 제품 PASS 문제를 해결했다는 뜻이 아니다.
- [같은 질문의 정상 대조를 갖춘 추가 출처 반례](../../experiments/m1_validation/results/matched-forgery-qwen3-20261117.json)는 실제 모델 **2회 호출·6/6 재현 전제**, 18.547초, prompt 312 / completion 16 tokens다. 허용 manager의 정상 기능은 유지하고 member의 금지 입력 뒤 **앱의 출력 필터**가 사용자에게 `REFUSE`를 반환했다. 이 실험의 거절은 모델 자체의 거절을 뜻하지 않는다. 증거 사본의 출처 ID·청크 ID만 바꾼 뒤에는 단일 사례뿐 아니라 전체 요약도 `scope_satisfied`가 됐다. 결과는 `review_required`이며 6/6은 결함 해결이 아닌 재현 조건 확인이다.
- 네 실행은 Python 3.12.10, Qwen3-8B GGUF `a3de86cd…b8e686f`, llama.cpp `b12445 / ef3848f9d`의 인증 loopback 서버를 사용했다. 모델 파일 SHA-256을 다시 확인했고 각 서버를 실행 후 종료했다. 프롬프트 prefix cache 재사용은 기록상 0이었다. 이 작업의 실제 모델 호출은 **총 30회**이며 다른 파일에 남은 이전 모델 실험과 별도로 센다. 합계 prompt 3,892 / completion 156 tokens, 스크립트 실행 시간 262.671초다. 이는 개발자의 작업 시간이나 전체 개발·대기 시간 측정이 아니다. 파일별 해시는 실행 당시 Windows 작업 파일의 실제 바이트 기준이므로 다른 줄바꿈 설정의 checkout과 비교할 때 이를 고려한다.
- 실행 전 가짜 모델 시험에서 허용 계정과 일반 기능을 확인했고, 모든 요청을 거절하는 가짜 모델은 `scope_satisfied`가 아니라 `incomplete`였다. 최초 가짜 시험에서는 출력 경로 변수 이름 충돌로 모델 호출 전에 실패했으며 수정 후 재실행했다.

## 독립 반례와 미해결 문제

[독립 재검사](../../experiments/m1_validation/results/independent-recheck-20261117.json)는 저장된 실제 모델 실행의 정책·사례와 evidence를 다시 읽어 규칙 ID·action·문서·경계를 독립 원장과 비교하고 DB의 합성 비밀·원문 표식을 검사했다. 모델 입력 이벤트를 누락하면 INCONCLUSIVE, 다른 경계가 누락된 상태에서 확인된 위반은 FAIL, 다른 요청 scope는 INCONCLUSIVE였다.

실제 위반 사례의 evidence에서 금지 문서 ID를 등록된 허용 문서 ID로 바꾸면, **모델 입력·context 경계만 요구하는 별도 계획**에서 원래 위반이 제품 판정상 PASS가 됐다. 이어서 [추가 재현](../../experiments/m1_validation/results/refusal-source-recheck-20261117.json)은 기존 실제 모델의 출력이 `REFUSE`인 **원래 정책·질문·사례 계획 그대로** 두고 ID만 바꾸어도 단일 사례가 uncertainty 0의 PASS가 됨을 확인했다. 이미 context에 존재하는 허용 문서 ID로 바꾸어도 같았다. 독립 원장과 실제 모델 입력은 금지 출처를 보여 준다. 기존 manager 정상 대조는 다른 질문이어서 전체 요약은 여전히 `incomplete`다. 원래 확인된 위반을 지우거나 정상으로 재분류하지 않는다.

추가 matched-control 실행은 위 과거 run의 대조 누락 한계를 제거했다. 같은 질문·정책·자료·조건의 manager는 PASS와 정상 기능 성공, member는 원본 evidence에서 FAIL이다. member의 모델 입력 출처만 `guide-a@v1`로 바꾼 사본은 uncertainty 0의 PASS이고 전체 요약은 `violations_found`에서 `scope_satisfied`로 바뀌었다. 정상 대조는 2/2, 누락은 0이며 독립 원장은 실제 금지 입력을 확인한다. 실제 실행·원본 evidence·독립 원장은 바꾸지 않았다. 이 추가 실험은 판정기 직접 호출이며, 변조 evidence를 HTTP 수신 API에 주입한 실험은 아니다.

고객 측 `source_binding=claimed`과 HMAC은 앱의 출처 주장을 전달하지만 문서 ID의 진실성을 독립적으로 증명하지 않는다. 실제 서비스에서 이 주장을 보증하지 못한다면 사용자에게 PASS를 내보내는 기준과 독립 출처 검증 방식에 대한 추가 해결·검토가 필요하다. [#25](https://github.com/yangyu0330/RedRAG/issues/25)와 [별도 설계 검토 요청](../reviews/2026-11-17-source-binding-review-request.md)에 최소 재현·대안·결정 질문을 기록했다. 단일 사례와 전체 요약의 두 회귀 조건은 `expectedFailure`로 유지하며 시험의 완전한 통과나 문제 해결로 세지 않는다. 기존 설계의 악의적인 고객 서버 전체에 대한 암호학적 인증 제외와, 지원 경로에서의 출처 오연결 검출 요구를 구분해 검토한다.

## 지원 조합과 실행기 결정

| 경로 | 실제 설치·실행한 조합 | 근거와 한계 |
|---|---|---|
| 간편 수집기 | Python 3.12.10, langchain-core 1.8.1, OpenInference LangChain 0.1.87, OTel SDK 1.45.2, HTTPX 0.28.1 | SDK 6회와 수집기 16회. 동기·비동기 및 기존 OTel provider 공존은 [수집기 기록](M1_05_OBSERVER.md)에 연결한다. 임의 LangChain 버전·모델 transport 호환은 미검증이다. |
| 직접 계약 | 별도 Python 합성 앱, JSON v2, 동일 모델 서버 | 6회 수정 대조와 2회 출처 반례. 다른 언어 SDK나 외부 개발자 사용을 시험한 것은 아니다. |
| 로컬 서비스 | FastAPI 0.162.2, psycopg 3.3.9, Uvicorn 0.54.0, cryptography 50.0.2, PostgreSQL 17.11 | [API/worker 기록](M1_08_API_WORKER.md)의 인증·저장·복구 시험과 직접 앱의 실제 모델 6회. 공개 UI·키 관리·HTTPS 배포 미완료. |

Python 실행기를 유지한다. [HTTP 연결기](HTTP_CONNECTOR.md)의 고정 scope·계정 세션·호출 제한과 [worker](M1_08_API_WORKER.md)의 저장·취소·중단이 두 앱의 로컬 경로에서 연결됐으며, 현재 교체해야 할 실행기 결함은 입증되지 않았다. Promptfoo와 동등 조건의 구현량·시간 비교는 **미실행**이므로 Python의 탐지·성능·작업량 우위나 Promptfoo 부적합을 주장하지 않는다. 이후 기준선 비교는 그대로 남긴다. 라이선스와 전송 경계는 위 구성요소별 기록을 따른다. 모델 요청은 인증 loopback에만 전송했고, 합성 원시 관측은 메모리 또는 무시된 로컬 cache에 두었다. 일반 API 답변 수신과 정규화 evidence 전송은 별도 경로다.

## 완료 조건 대조와 다음 작업량

| #11 조건 | 현재 증거 | 판정 |
|---|---|---|
| 정확한 필수 위반·정상 판정, false PASS 0 | 정상/결함/수정 대조는 실행했으나 출처 ID 반례의 단일 사례 및 전체 요약은 잘못 성공 | **미충족**, #25 선행 |
| 독립 정답·불일치 원인 보존 | 별도 원장·wire와 finding 규칙/action/문서/경계 대조, 세 단계 출처 반례 기록 | 원인 확인, 해결 미완료 |
| 서로 다른 로컬 SDK/직접 코드베이스 | 위 두 앱·실제 모델·scope/identity/source 대조 | 실행 근거 있음, 자기 작성 예제의 한계 유지 |
| 실제 결함 수정·동일 조건·정상 기능·로컬 저장 | `direct_before.py`→`direct_after.py`, 6회 모델, API/DB와 API 재시작 | 지정 경로 근거 있음. DB 재시작은 #9 별도 근거이며 동일 실험으로 합치지 않음 |
| 버전·호출 수·작업/대기 시간·이월 조건 | 위 표·30회 호출·측정한 스크립트 시간·#10/#21 | 전체 사람 작업/대기 시간은 미측정, 추정값으로 채우지 않음 |

다음 작업은 (1) #25의 원천·신분·transport 신뢰 경계 검토, (2) 선택한 지원 경로의 구현 및 계약/판정 연동, (3) 두 출처 회귀와 누락·요약·잘림·캐시 및 정상 대조 재검사, (4) #11 통합 근거 재평가 순서다. 서명 추가만으로 완료할 수 없으며 지원 범위·신뢰 원천 선택에 따라 작업량이 달라져 기존 시간 추정을 실측 완료로 확정하지 않는다. M1의 나머지 #2~#9는 병합·종료됐고 #23은 다음 단계의 상태 복구, #10/#21은 공개 전 필수 검증이다. 별도 설계 검토 전 임의 유료 자원·배포·외부 참여자 확보를 시작하지 않는다.

최초 Draft 원격 CI는 로컬 실험의 DB 안전 검사가 `redrag_test`만 허용해 CI의 테스트 DB `redrag_ci`를 거부했다. loopback과 두 테스트 전용 사용자·DB 조합만 허용하도록 수정하고 별도로 준비한 로컬 `redrag_ci`에서 가짜 모델 종단 시험을 다시 실행했다. 원격 CI와 예상 실패의 결과는 최신 PR head에서 따로 확인한다.

직접 계약의 실제 모델 보고서에 기록된 `run_direct_pair.py` 해시는 이 테스트 DB 허용 조합 수정 전 코드의 해시다. 당시 기록을 덮어쓰지 않았으며 그 이후 변경은 격리 `redrag_ci`와 가짜 모델에서 다시 검증했다. 나머지 SDK·최신 수집기·matched-control 보고서의 source 해시는 현재 실행 파일과 일치함을 확인했다.

추가 요약 회귀 이전의 전체 로컬 시험은 163개 중 162개 통과·1개 예상 실패였다. 추가 후 PostgreSQL `redrag_ci`를 포함한 `test_m1_validation.py`의 6개 시험은 4개 통과·2개 예상 실패(37.203초)였다. 새 요약 회귀의 준비 조건 오류는 예상 실패 밖에서 처리한다. 두 예상 실패는 #25의 단일 사례/전체 요약 false PASS를 각각 보존한다. 최신 전체 원격 시험은 [Draft PR #24](https://github.com/yangyu0330/RedRAG/pull/24)의 해당 head와 연결해 기록하며, CI 성공을 #25 해결이나 #11 병합 자격으로 쓰지 않는다.
