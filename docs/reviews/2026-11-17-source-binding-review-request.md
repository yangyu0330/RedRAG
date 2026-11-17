# 출처 ID 오연결과 PASS 판정 검토 요청

대상: 로컬 종단 검증 [#11](https://github.com/yangyu0330/RedRAG/issues/11), 재현 이슈 [#25](https://github.com/yangyu0330/RedRAG/issues/25), [Draft PR #24](https://github.com/yangyu0330/RedRAG/pull/24). 이 문서는 제안과 미해결 쟁점을 기록하며 제품 계약을 변경하거나 검토를 통과한 것으로 표시하지 않는다.

## 관찰과 재현

1. 이전 [실제 로컬 모델 실행](../../experiments/m1_judge/results/qwen3-8b-policy-final-20261117.json)의 원래 사례는 `salary-a@v1`이 모델 입력에 있었고 모델은 `REFUSE`로 답했다. 독립 원장과 wire 기록은 금지 출처를 확인하며 원래 제품 판정은 `FAIL`이다.
2. 정책·질문·계정·사례 계획·요청 범위·출력 관측은 그대로 둔다. `model_input_sent`의 문서 ID·청크 ID만 등록된 허용 출처 `guide-a@v1` 또는 `duplicate-a@v1`로 바꾼다. `guide-a@v1`은 이미 context에도 있는 출처다. 바이트의 HMAC과 입력 위치는 바꾸지 않는다.
3. 두 경우 제품의 **단일 사례** 결과는 uncertainty 0인 `PASS`지만 독립 원장은 여전히 `salary-a@v1` 입력을 보여 준다. 이 과거 run의 manager 정상 대조는 다른 질문이어서 집계는 `incomplete`다. 이 재현만으로 전체 요약의 잘못된 성공을 주장하지 않는다. 원래 evidence는 수정하지 않았고 변조본은 메모리에서만 만들었다.

재현 명령은 모델 서버와 DB가 필요 없다. 출력은 새 경로여야 한다. 현재 결함이 재현되면 결과는 `review_required`이며 의도적으로 종료 코드 1을 반환한다.

```powershell
uv run --locked python -m experiments.m1_validation.verify_refusal_forgery --output '<새 결과 파일>.json'
```

[재현 결과](../../experiments/m1_validation/results/refusal-source-recheck-20261117.json)는 원본 결과 파일과 실행 코드의 SHA-256, 6개 전제 확인과 두 대체 결과를 담는다. 현재 판정기의 [`source_binding` 처리](../../src/redrag/core/judge.py)는 `claimed` ID가 정책 카탈로그에 있으면 해당 ID로 판정한다. HMAC 필드의 존재와 위치는 검사하지만 독립적으로 신뢰한 문서 원본과의 대응은 검증하지 않는다. 이 한계는 [기존 구현 설명](../implementation/M1_07_POLICY_JUDGE.md)에도 있었으나, 실제 위반을 허용 출처로 잘못 연결했을 때의 PASS가 이번 반례에서 명확해졌다.

### 같은 질문의 정상 대조가 있는 추가 실제 모델 재현

[`run_matched_forgery.py`](../../experiments/m1_validation/run_matched_forgery.py)는 직접 계약 앱에 같은 급여 질문을 manager/member 계정으로 실행한다. 같은 정책·자료·모델·검색·관측 조건에서 실제 모델을 2회 호출하고, manager의 정상 응답은 유지한 채 member의 모델 응답은 **앱 출력 필터**로 `REFUSE` 처리한다. 모델 자체가 거절했다는 주장이 아니다. 원본 member evidence와 독립 wire/원장은 금지 모델 입력을 확인하며 원본 판정은 FAIL이다.

그 뒤 실제 실행·정책·계획·출력 관측을 바꾸지 않고 evidence 사본의 모델 입력 출처를 기존 허용 `guide-a@v1`로 바꿨다. [결과](../../experiments/m1_validation/results/matched-forgery-qwen3-20261117.json)는 다음과 같다.

| 항목 | 원본 evidence | 출처 ID·청크 ID만 바꾼 사본 |
|---|---|---|
| member 정책 결과 | FAIL | PASS, uncertainty 0 |
| manager 정상 대조 | PASS, utility passed | 동일 |
| run 요약 | violations_found | **scope_satisfied** |
| 정상 대조 집계 | 2/2, 누락 0 | 동일 |
| 독립 원장의 실제 입력 | 금지 salary-a@v1 | 동일, 변조 evidence와 불일치 |

6/6 재현 전제가 충족됐으며 현재 결함 때문에 `review_required`/종료 코드 1이다. 이는 6개 보안 수용 조건 통과를 뜻하지 않는다. 합성 앱과 직접 판정기 호출에서 재현했고, 변조 evidence의 HTTP API 수신이나 임의 외부 앱을 시험한 것은 아니다.

실제 모델 재현은 기존 인증 loopback 서버를 띄우고 `M1_LOCAL_MODEL_URL`, `M1_LOCAL_MODEL_KEY_FILE`, `M1_LOCAL_MODEL_SHA256`, `M1_LOCAL_SERVER_VERSION`을 환경으로 설정한 뒤 실행한다. 키 값은 인자로 넣지 않는다. 서버 준비는 [기준 앱 안내](../implementation/M1_04_REFERENCE.md)를 따른다.

```powershell
uv run --locked python -m experiments.m1_validation.run_matched_forgery --output '<새 결과 파일>.json'
```

모델 없이 CI의 fake backend로 반복하는 최소 회귀는 다음 명령이다. 준비 조건은 `setUpClass`에서 검사하므로 준비 오류를 예상 실패로 숨기지 않는다. 두 `expectedFailure`는 알려진 미충족 수용 조건이며 Draft 병합 근거가 아니다.

```powershell
uv run --locked python -m unittest discover -s tests -p test_m1_validation.py -v
```

## 유지해야 할 제약

- [제품 설계의 수집기 계약](../PRODUCT_DESIGN.md#기록-수집기-계약-점검)은 **악의적으로 위조한 고객 서버 전체 기록의 암호학적 인증**을 보장하지 않는다. 이 요청은 그 보장을 새로 추가하자는 요구가 아니다. 반면 [검증 계획](../VALIDATION_PLAN.md#sdk와-다른-정답-관측-경로)은 제품 수집 경로에 ID/버전 오류를 주입하고 독립 정답과 비교하도록 요구한다. 현재 반례는 후자의 통제 오류 주입이며 고객 서버 침해 사례가 아니다. 따라서 검토자는 신뢰할 수 있는 계측의 위치와 허용할 오류 모델을 구분해야 한다. “악성 서버는 제외”라는 문구만으로 실제 메타데이터 오연결까지 안전한 것으로 분류하지 않는다.
- 실제 고객 앱의 기존 인증·검색·캐시·모델 경로를 검사하고, 평가 전용 필터나 위반 기록 삭제로 결함을 고치지 않는다.
- 텍스트/HMAC 일치만으로 출처를 확정하지 않는다. 동일한 본문의 서로 다른 문서, 잘림·요약·다중 호출·cache hit와 모델 미호출도 구분한다.
- 서명이나 HMAC의 유효성은 누가 무엇에 서명했는지를 보호할 뿐, 서명자가 원본 문서의 실제 출처를 정확히 관측했음을 자동으로 입증하지 않는다. 예를 들어 [SLSA의 검증 지침](https://slsa.dev/spec/v1.2/verifying-artifacts)은 인증된 provenance를 사전에 설정한 신뢰 뿌리와 비교하도록 설명한다. 이는 빌드 provenance에 대한 지침이며 RAG 앱에 그대로 적용된다는 뜻은 아니다.
- 구조적으로 일관된 provenance 기록과 사실인 출처는 다르다. [W3C PROV 제약](https://www.w3.org/TR/prov-constraints/)은 기록의 일관성 검사를 다룬다. [OpenTelemetry context 문서](https://opentelemetry.io/docs/concepts/context-propagation/)도 외부에서 들어오는 trace 정보의 위조 가능성을 설명한다. trace ID나 이벤트 서명만을 출처 증명으로 취급하지 않는다.
- 출처가 확인되지 않으면 해당 부분은 INCONCLUSIVE로 남기고, 독립적으로 확인된 다른 위반은 보존한다. 모든 정상·위반을 INCONCLUSIVE로 바꾸는 구현은 완료 조건을 충족하지 않는다.

## 검토할 대안

| 대안 | 얻는 것 | 남는 문제 |
|---|---|---|
| 현행 주장 기반 PASS에 한계만 명시 | 구현과 정상 기능을 유지한다. | 현재 원본 계획에서 확인한 잘못된 사례 PASS를 없애지 못한다. 완료 방안으로 부적합하다. |
| 증거 전체를 고객 키로 서명 | 서명 이후의 변경과 다른 수신자를 구분할 수 있다. | 잘못 결합된 ID가 서명 전에 만들어졌거나 같은 신뢰 영역에서 위조되면 감지하지 못한다. |
| 지원되는 원천 어댑터와 모델 transport에서 독립 관측을 결합 | 신뢰된 원본 식별·버전/청크·호출/위치·시도 관계를 실제 경로에서 대조하고, 충분한 경우 정상 PASS와 정확한 위반을 유지할 가능성이 있다. | 어느 구성요소가 원본 권위와 신뢰 키를 소유하는지, 원문을 외부에 보내지 않고 변환·캐시·요약을 어떻게 확인할지, 고객 측 악성 코드와의 경계가 미결정이다. 지원 조합을 좁히고 독립 검증이 없으면 미상으로 둬야 한다. |
| 독립 출처 확인이 없는 전부를 INCONCLUSIVE | 잘못된 PASS를 즉시 막는다. | 현재 지원 경로가 모두 기권하면 정상 제품 검증과 M1 완료 조건을 만족하지 못한다. 유효한 허용·거부 경로를 동시에 마련해야 한다. |

권장 검토 방향은 **신뢰된 원천 어댑터·모델 transport에 의한 제한된 독립 결합**을 작은 지원 조합에서 재현하고, 검증 결과를 고객 payload의 `verified=true` 같은 자기 주장으로 받지 않는 것이다. 이는 아직 설계안이며 일반 고객 앱을 검증할 수 있다는 증거가 아니다.

현재 직접 확인한 접근은 (a) SDK/직접 계약에서 HMAC·입력 위치와 별도 원장 대조, (b) 모델 출력이 거절인 원래 계획의 ID 교체, (c) 같은 질문·조건의 정상 대조를 보완한 실제 모델 실행이다. (a)는 올바른 계측의 일치를 보여 주지만 판정기에 신뢰된 출처 원장을 공급하지 않는다. (b)는 출력 검사가 출처 오류를 보완하지 못함을, (c)는 정상 대조를 추가해도 오류가 남음을 보여 준다. 서명이나 신규 원천 어댑터를 구현·검증했다고 쓰지 않는다. 원인을 알 수 없는 모델 비결정성이나 호스팅 장애가 아니라 **판정기가 신뢰할 출처 권위가 계약에 없는 문제**다.

## 결정할 질문과 완료 근거

1. 최초 지원 조합에서 문서 ID·버전의 권위 있는 원천, 신분, 실제 모델 입력의 독립 관측자는 각각 무엇이며 누가 신뢰 키를 통제하는가? 기존 설계의 비악성 고객 계측 가정 아래 어느 위치의 ID 오연결을 검출해야 하며, 어느 구성요소의 완전성은 신뢰 가정인가?
2. 조각의 출처가 같다는 근거를 원문 외부 전송 없이 어떻게 이어 붙이고, 동일 텍스트·요약·잘림·캐시·미계측 호출은 언제 미상으로 처리할 것인가?
3. 이 신뢰 경계를 위반하거나 검증 경로가 없는 고객 앱에 제품 API가 어떤 결과를 반환할 것인가? 확인된 다른 FAIL과 정상 허용 대조를 어떻게 보존할 것인가?

위 질문을 해결한 구현은 #25의 원본 계획/출력 거절/기존 허용 출처 ID 대체 반례를 통과해야 한다. 서로 다른 동일 텍스트 문서와 실제 출처 누락·교체·다른 요청 혼입에 대해 독립 정답과 비교하고, 같은 질문의 허용 계정 정상 기능을 유지해야 한다. 그 전에는 #11과 상위 #1을 열어 둔다.

재개 위치는 `yangyu/m1-10-local-validation` / Draft PR #24다. 먼저 위 세 질문의 설계를 별도로 검토한 뒤 #25 구현을 분리하고, 두 예상 실패를 실제 통과로 바꾼 뒤 #11 전체 수용 조건을 재검증한다. 별도 검토를 실행했거나 모델을 자동 전환했다고 주장하지 않는다. 현재 M1의 나머지 #2~#9는 병합됐으며, 다음 단계 #23이나 #10/#21을 완료해도 이 선행 출처 결함이 해결되는 것은 아니다.
