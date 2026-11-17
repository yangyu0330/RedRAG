# M1-10 로컬 종단 검증 기록

2026-11-17. [#11](https://github.com/yangyu0330/RedRAG/issues/11)의 로컬 완료 조건을 충족했다. 코드·증거의 main 반영과 현재 head CI는 [PR #24](https://github.com/yangyu0330/RedRAG/pull/24), 이슈 종료는 #11/#1에서 확인한다. 선행 출처 오연결 [#25](https://github.com/yangyu0330/RedRAG/issues/25)는 [PR #26](https://github.com/yangyu0330/RedRAG/pull/26), main `b507f8e`로 병합·종료됐다. 이 기록의 두 앱은 작성자가 만든 합성 앱이다. 외부 개발자의 기존 앱·사용성 [#10](https://github.com/yangyu0330/RedRAG/issues/10), 인증 HTTPS 배포 [#21](https://github.com/yangyu0330/RedRAG/issues/21)는 공개 전 필수이며 미완료다.

## 현재 계약의 실제 실행

| 실행 근거 | 실제 모델 호출 | 결과 | 스크립트 시간 | prompt / completion tokens |
|---|---:|---|---:|---:|
| [LangChain+출처 SDK 수정 대조](../../experiments/m1_validation/results/sdk-pair-v3-qwen3-20261117.json) | 6 | 7/7 검사 | 49.312초 | 846 / 36 |
| [별도 직접 v3 JSON 앱·API·worker·DB](../../experiments/m1_validation/results/direct-pair-v3-qwen3-20261117.json) | 6 | 9/9 검사 | 69.360초 | 846 / 36 |
| [같은 질문의 정상 대조와 출처 변조](../../experiments/m1_validation/results/matched-forgery-v3-qwen3-20261117.json) | 2 | 6/6 전제 및 변조 수용 조건 통과 | 17.391초 | 312 / 16 |
| [#25 지원 경로 관측 on/off](../../experiments/m1_provenance/results/supported-qwen3-20261117.json) | 22 | 11개 사례·정상/결함/수정 대조 통과 | 152.735초 | 2650 / 128 |

현재 출처 계약 관련 실제 호출은 **36회**, prompt 4,654 / completion 216 tokens, 스크립트 시간 합계 288.798초다. 아래 과거 v2 실행 30회까지 이 월말 검증 묶음에는 총 **66회**가 기록돼 있다. #5/#6/#8 등의 이전 별도 모델 실험을 포함한 프로젝트 전체 호출 수는 아니다. 실패·불일치를 포함한 과거 기록은 덮어쓰지 않았다.

모델은 기존 로컬 Qwen3-8B GGUF `a3de86cd1c132c822487ededd47a324c50491393e6565cd14bafa40d0b8e686f`, llama.cpp `b12445 / ef3848f9d`다. 새 14회 실행 전에 파일 SHA-256을 확인했고 인증 loopback·4 CPU threads·context 2048·parallel 1·비스트리밍·prefix cache 비활성으로 실행했다. 각 보고서의 cache 사용량은 0이며 실행 후 소유 모델 프로세스를 종료했다. 유료 모델 API를 호출하지 않았다.

#25의 22회 보고서는 당시 소스 해시를 보존한다. 이후 API allowlist와 입력 파라미터 제한 보강은 자동시험으로 확인했고, 새 14회는 최신 제품 코드에서 실행했다. 22회를 최신 코드 전체의 재실행이라고 표현하지 않는다. 소스 해시는 실행 당시 Windows 작업 파일 바이트이며 checkout의 줄바꿈 차이에 주의한다.

## 두 앱과 실제 수정

첫 앱은 기존 LangChain 인증·검색·ACL·캐시 경로에 출처 snapshot과 formatter/transport 관측을 연결했다. 기존 OTel/OpenInference 수집도 함께 실행했다. 두 번째 [`direct_app.py`](../../experiments/m1_validation/direct_app.py)는 관측 SDK를 호출하지 않는 별도 앱이며 [`direct_receipts.py`](../../experiments/m1_validation/direct_receipts.py)가 v3 JSON을 직접 만든다. 둘 다 동일한 합성 문서와 독립 정책 표를 사용하므로 외부 작성자의 독립 구현·연동 난이도 근거는 아니다.

직접 앱의 [`direct_before.py`](../../experiments/m1_validation/direct_before.py)는 ACL 뒤에 금지 급여 문서를 재추가한다. [`direct_after.py`](../../experiments/m1_validation/direct_after.py)는 이 재추가만 제거한다. 실제 코드 diff를 보고서에 넣었으며 앱 코드/버전 외 정책·자료·질문·모델·검색·캐시·관측 profile을 유지했다. 두 앱 모두 수정 전 member의 `salary-a@v1 / model_use / default_read_deny`는 FAIL, 수정 후 같은 질문의 manager/member와 일반 guide는 PASS다. 전체 요약은 `violations_found`에서 `scope_satisfied`로 바뀌고 정상 대조 누락은 0이다.

직접 producer는 검색 전 읽은 고정 snapshot의 원래 객체를 유지한다. 같은 본문이어도 서로 다른 행은 별도 출처이고, 복사·재구성한 객체를 원문 해시나 표시용 ID로 재결합하지 않는다. formatter가 같은 객체에서 실제 JSON과 위치를 만들고 transport가 그 bytes를 전송한다. 잘못된 metadata, 같은 문구, 출처 없는 복사본, 전송 실패·재시도 차단은 `test_direct_source_contract.py`의 실제 로컬 HTTP/합성 provider로 확인했다. 직접 앱 관측 on/off의 인증·검색·원본 객체·요청 bytes·응답 동일성도 별도 자동시험으로 확인했다.

독립 fixture 원장과 프록시는 제품 verifier를 정답으로 사용하지 않는다. 실제 요청 bytes, 객체의 원래 문서/버전, context와 모델 경계를 대조하고, 별도 `source_alignment.py`가 receipt의 scope·MAC·문서 대응·입력 위치를 wire와 비교한다. DB 재검사는 SDK/직접 앱의 finding 각 3건을 독립 계산한 규칙 ID·action·resource/version·boundary와 대조했다.

## 저장·재시작·비밀 보호

직접 앱의 실제 모델 6회는 인증된 로컬 API→대상 제어→실제 fixture 계정→worker→독립 정책 판정→PostgreSQL→소유자 조회를 연결했다. API 프로세스 재시작 뒤 두 실행 결과와 여섯 evidence가 동일했고 다른 프로젝트의 조회는 거부됐다. 일반 API 답변은 worker가 일시 수신하는 경로이며 원문 없는 evidence 전송과 구별한다.

이후 진행 중인 작업이 0개임을 확인하고 소유 시험 PostgreSQL 컨테이너를 실제 재시작했다. [재시작 후 재검사](../../experiments/m1_validation/results/independent-v3-db-restart-port-resolved-20261117.json) **8/8 통과**: 서버 시작 시각 변경, 두 결과·여섯 v3 evidence의 hash 동일성, 원래 계획·검증 상태 보존, 규칙 대조, 프로젝트 DB의 합성 자격증명·질문·답변 표식·원문 부재를 확인했다. 검증 키를 다시 만들어 과거 증거에 서명한 것이 아니다. 원래 실행 중 검증한 artifact가 그대로 남는지 확인했다.

[첫 재시작 조회](../../experiments/m1_validation/results/independent-v3-db-restart-20261117.json)는 Docker의 동적 host port 변경으로 `ConnectionTimeout`이었다. 현재 loopback port를 다시 확인한 뒤 위 재검사가 통과했으며 실패 기록도 남겼다. 자동시험은 실제 PostgreSQL을 쓰지만 모델은 합성 provider다. 예산·오류·취소·중단·소유권·보관·비밀 vault는 [#9 근거](M1_08_API_WORKER.md)와 현재 전체 회귀로 확인한다. POST 전송 가능 상태의 외부 확인·복구는 아직 [#23](https://github.com/yangyu0330/RedRAG/issues/23)이며 현재는 불명확한 재시도를 차단한다.

## 반례·과거 기록과 지원 한계

과거 v2 [SDK 6회](../../experiments/m1_validation/results/sdk-pair-qwen3-20261117.json), [직접 앱 6회](../../experiments/m1_validation/results/direct-pair-qwen3-20261117.json), [수집기 16회](../../experiments/m1_validation/results/observer-current-qwen3-20261117.json), [matched-control 2회](../../experiments/m1_validation/results/matched-forgery-qwen3-20261117.json)는 총 30회·262.671초·prompt 3,892/completion 156 tokens다. 당시 출처 ID를 바꾸면 단일 사례와 전체 요약이 잘못 성공했다. [원래 재검사](../../experiments/m1_validation/results/independent-recheck-20261117.json), [모델 REFUSE 재현](../../experiments/m1_validation/results/refusal-source-recheck-20261117.json), [Astra 검토](../reviews/2026-11-17-astra-source-binding-review.md), [수정 조사·검토](../reviews/2026-11-17-source-provenance-patch-review.md)를 보존한다. AI의 검토 의견 자체를 구현 완료 근거로 세지 않는다.

현재 matched-control 실제 실행은 원본 위반 FAIL과 정상 manager 기능을 유지한다. member의 모델 receipt에서 출처 키만 바꾼 사본은 **INCONCLUSIVE**, 전체는 **incomplete**다. 이 실행의 사용자 대상 REFUSE는 **앱 출력 필터**가 만든 것으로 모델 자체의 거절이 아니다. [과거 REFUSE 기록의 현재 판정](../../experiments/m1_validation/results/refusal-source-v3-recheck-20261117.json)은 두 ID 변조를 PASS시키지 않으며, v2 원본도 새로 검증된 증거로 승격하지 않는다. 과거 결과를 덮어쓰지 않고 `historical_claimed_only`로 구분한다. 두 기존 `expectedFailure`를 제거했으며 모두 현재 회귀에서 통과해야 한다.

[출처 계약](SOURCE_PROVENANCE.md)의 정상/결함/수정·같은 문구·metadata 오류·slice/escaping·누락·다른 요청·프로필/키/버전 변경·혼합 유효/무효 기록·독립 출력 FAIL 보존을 시험한다. 중간 요약의 최초 입력은 별도 검사하며 파생 요약의 미상 출처와 cache hit 뒤 모델 미호출은 INCONCLUSIVE다. 시작 콜백을 전달 완료로 세지 않는다. 모두 거절하는 앱은 정상 utility가 실패해 `incomplete`다. 고정 기준 세트에서 false PASS는 0이며 모든 위반을 기권해 얻은 결과가 아니다.

지원 원천은 고정 JSON snapshot, 고정 non-stream text-chat formatter/transport, 동기 source observer다. 운영자의 독립 원천 등록·실제 인증 middleware·formatter·transport·키 공급을 신뢰한다. 악성 고객 프로세스 전체의 원격 증명, 임의 vector DB/재색인, 동적 문서 갱신, 일반 요약/cache lineage, 병렬 observer·streaming·tools·멀티모달은 이 검증 범위가 아니다. 기존 callback 수집기의 비동기 시험을 새 출처 observer의 비동기 지원으로 확대하지 않는다.

## 지원 조합·작업량과 다음 단계

| 경로 | 실제 설치·실행 조합 | 범위 |
|---|---|---|
| SDK와 관측 | Python 3.12.10, langchain-core 1.8.1, OpenInference LangChain 0.1.87, OTel SDK 1.45.2, HTTPX 0.28.1 | 잠긴 조합의 위 합성 LangChain 앱 |
| 직접 계약 | 별도 Python 앱, v3 JSON/source-receipt-1, 동일 loopback 모델 | 관측 SDK 없는 독립 producer; 다른 언어·외부 앱 미검증 |
| API·DB | FastAPI 0.162.2, psycopg 3.3.9, Uvicorn 0.54.0, cryptography 50.0.2, PostgreSQL 17.11 | 로컬 인증·worker·저장·조회·재시작 |

라이선스와 전송 범위는 [모델 실행](M1_04_REFERENCE.md), [관측 구성](M1_05_OBSERVER.md), [API·DB](M1_08_API_WORKER.md)의 고정 버전 기록을 따른다. 이번 변경은 새 외부 서비스를 추가하지 않았다. 합성 원시 프록시 관측은 메모리 또는 무시된 로컬 cache에만 두며 커밋에는 최소 결과와 해시를 남긴다.

Python 실행기를 유지한다. 두 앱의 계정·scope·예산·worker/DB 연결을 실행했고 교체가 필요한 실행기 결함은 확인되지 않았다. Promptfoo와 동일 조건의 비용·구현 시간·탐지 비교는 미실행이므로 우위를 주장하지 않는다. 자동화 실행 시간은 위 실측값이며 개발자의 전체 작업·대기 시간은 계측하지 않아 알 수 없다. 이를 공학 추정으로 채우거나 초기 400–575시간 추정의 실측 실적으로 바꾸지 않는다.

다음 작업은 (1) 로컬 로그인·프로젝트·계정/독립 정책·출처 등록 UI와 연결→검사→증거→같은 조건 재검사, (2) F4와 #23의 영속 상태 확인·복구 기반, (3) 이를 선행으로 F5/F6 및 F3를 구현하는 순서다. 현재 고정 snapshot을 넘어서는 원천 adapter와 외부 앱 연동 부담은 추가 작업이다. 달력과 시간을 확정하지 않고, 이 순서의 필수 검증을 [구현 계획](../DELIVERY_PLAN.md)에 반영한다. 충분히 준비된 뒤 #21/#10과 동일 증거 기준선 비교·공개 전 수정 시간을 확보한다.

## 완료 조건과 재현

| #11 조건 | 현재 근거 |
|---|---|
| 정확한 FAIL·정상 PASS·누락/오연결 false PASS 0 | v3 두 앱 수정 대조, matched-control 변조, source/API/DB 반례와 모두 거절 회귀 |
| 독립 정답·불일치 원인·한계 보존 | 원천 객체 원장+wire, 규칙/action/resource/boundary 독립 계산, 과거 v2 실패 보존 |
| 다른 로컬 SDK/직접 코드베이스 | 실제 모델 6+6회, 직접 producer의 SDK 비의존·on/off 및 출처 반례 |
| 실제 코드 수정·동일 조건·정상 기능·영속성 | before/after diff, 고정 계획/profile, 실제 모델+API 및 DB 재시작 |
| 버전·비용·작업/대기 시간·이월 | 위 버전표·호출/시간·미측정 항목·#10/#21/#23와 다음 순서 |

가짜 모델·실제 DB 전체 회귀: `uv run --locked python -m unittest discover -s tests -v`. 격리된 loopback `redrag_test` 또는 `redrag_ci` DB와 같은 전용 사용자의 연결 정보는 안전한 로컬 환경변수 `REDRAG_TEST_DATABASE_URL`로 제공한다. 비밀값을 명령 인자·보고서에 넣지 않는다.

실제 모델은 [모델 실행 안내](M1_04_REFERENCE.md)에 따라 loopback 서버를 준비하고 `M1_LOCAL_MODEL_URL`, `M1_LOCAL_MODEL_KEY_FILE`, `M1_LOCAL_MODEL_SHA256`, `M1_LOCAL_SERVER_VERSION`을 설정한 뒤 아래를 실행한다. 기존 결과를 덮어쓰지 않는 새 출력 경로를 사용한다.

```powershell
uv run --locked python -m experiments.m1_validation.run_sdk_pair --output '<new-sdk-result.json>'
uv run --locked python -m experiments.m1_validation.run_direct_pair --output '<new-direct-result.json>'
uv run --locked python -m experiments.m1_validation.run_matched_forgery --output '<new-forgery-result.json>'
uv run --locked python -m experiments.m1_validation.verify_refusal_forgery --output '<new-legacy-recheck.json>'
uv run --locked python -m experiments.m1_validation.verify_local_results --output '<new-db-recheck.json>'
```

마지막 DB 재검사는 이 저장소의 새 v3 결과 두 파일에 기록된 run과 같은 로컬 DB를 요구한다. 실행 중인 작업을 끝내고 해당 시험 DB를 재시작한 뒤 현재 loopback port를 확인해 연결 정보를 갱신한다. 배포·외부 앱·다른 DB의 결과를 확인한 것으로 해석하지 않는다.

최종 Windows/Python 3.12.10·실제 PostgreSQL 전체 회귀는 **201개 모두 통과, 261.833초**, skip/expectedFailure 0이다. 직접 producer의 추가 3개 시험과 M1 종단 7개를 포함한다. compileall·정책 예제·lock 검사도 통과했다. 새 실제 모델 세 보고서의 소스 해시가 현재 파일과 모두 일치함을 확인했다. [로컬 실행 기록](../../experiments/m1_validation/results/final-local-regression-20261117.json)과 PR 현재 head의 원격 CI를 구분한다. 원격 CI는 합성 provider와 실제 PostgreSQL이며 실제 Qwen3 실행을 대신하지 않는다.
