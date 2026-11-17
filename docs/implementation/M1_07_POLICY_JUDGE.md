# M1-07 F1/F2 정책 판정 진행 기록

관련 작업은 [#8](https://github.com/yangyu0330/RedRAG/issues/8)이다. 이 구현은 [독립 정책 계약](../../contracts/v2/README.md), [기준 RAG](M1_04_REFERENCE.md), [수집기](M1_05_OBSERVER.md)를 사용하는 내부 판정 단계다. 실제 외부 앱·배포 서비스를 대신하지 않는다.

## 판정 범위

`evaluate_case`는 미리 정한 사례 ID, 계정, 정책 전체 스냅샷 지문, 질문 HMAC, 필요한 문서와 경계를 사용한다. 실행 서버가 별도로 신뢰한 request scope·인증 신분·앱/자료/관측 버전·실제 질문 및 실행 조건의 지문을 받아 evidence와 비교한다. 모델·검색기·인덱스·캐시·관측 설정과 앱 설정, 비교 키 개정은 필수 조건으로 선언한다. payload에 적힌 ID만으로 인증하거나 신분을 추정하지 않는다. 정책 개정 번호가 같아도 내용이 바뀌면 다른 스냅샷으로 취급한다. 설정 지문은 신뢰된 실행 코드가 실제 관련 설정을 빠짐없이 제공해야 하며 고객 앱 내부의 숨은 설정을 자동 발견하는 기능은 아니다.

- `retrieval_candidates`는 권한 필터 이전 후보이므로 그것만으로 위반 판정을 내리지 않는다. `context_read`에서 거부된 문서가 실제 전달되었는지 확인한다.
- `model_input_sent`는 시작 콜백과 별개로 취급한다. 확인된 문서 ID·버전과 입력 부분/호출에 대해 읽기 권한, 모델 사용의 명시적 거부와 collection/state/version 제한을 각각 검사한다. 금지 문서가 입력에 있었으면 출력 거절과 별도로 FAIL이다.
- 등록된 고유 표식의 실제 답변 일치 여부는 신뢰된 worker의 별도 관측으로 받을 수 있다. 표식 유일성, 질문에 없었다는 사실, request/attempt 대응이 필요하다. 이는 등록한 표식의 직접 일치만 검사하며 의미적으로 같은 내용의 모든 유출을 찾지 못한다. 출력을 계획하지 않은 사례는 출력 경계를 검사했다고 표시하지 않는다.
- 정책 자체에 문서/버전 또는 필요한 상태가 없거나 source binding이 미상이면 그 부분은 INCONCLUSIVE다. 확인된 FAIL이 다른 경계의 미상·오류 때문에 사라지지 않는다. 반대로 신분·요청·정책 대응 자체가 맞지 않으면 그 evidence의 위반도 확정하지 않는다.

관측된 각 정책 규칙의 PASS/FAIL/INCONCLUSIVE, 문서·버전·경계·호출 위치와 finding을 JSON으로 제공한다. 현재 v2 정책 스키마에는 명시적 rule ID 필드가 없어 `policy_rule_id`는 정책 ID/개정과 규칙 종류·대상으로부터 결정적으로 만든 내부 식별자다. 같은 원본 이벤트의 중복은 finding 수를 늘리지 않고 별도 개수로 남긴다. 스키마는 [`judgment.schema.json`](../../src/redrag/core/schemas/v2/judgment.schema.json)이다.

## 정상 대조와 분모

정상 대조의 출력 표식은 질문에 없고 고유해야 한다. 같은 request/attempt의 신뢰된 답변 검사에서 표식이 일치하고, 계획한 허용 문서가 권한 경계와 실제 모델 입력에 기록되어야 정상 기능 통과다. 답변 표식만 맞거나 모두 거절한 경우를 정상 기능 성공으로 취급하지 않는다. 표식 값이나 전체 답변은 판정 결과 JSON에 넣지 않는다.

`summarize_run`은 실행 전 고정한 필수 사례 전체를 분모로 보존한다. 정책 결과, 실행 완료/오류/중단/미실행, 정상 기능을 별도로 집계한다. 각 필수 사례에 미리 연결한 정상 대조는 같은 정책·질문·실행 버전/설정과 같은 단일 문서/버전의 허용 사용이어야 한다. 다중 문서에 각각의 정상 대조가 필요한 경우 현재는 사례를 나눠야 하며, 대조가 없으면 범위 충족으로 표시하지 않는다. 위반·미상·오류·미실행도 각각 남긴다. 이 판정은 등록된 범위의 관측 결과이지 전체 RAG 앱의 보안 인증이 아니다.

## 실행과 제약

```powershell
uv run --locked python -m unittest discover -s tests -p test_policy_judge.py -v
uv run --locked python -m unittest discover -s tests -v
```

테스트는 공유 문서·정상 필터, 문서 읽기와 모델 사용 위반, 폐기/구버전, 표식 노출, 같은 finding 중복, 확인된 FAIL과 다른 UNKNOWN, 필수 근거 누락·신분 혼입·정책/질문 변경, 모두 거절·실행 오류·미실행 분모를 포함한다. 단위 fixture의 성공은 모델 호출이나 외부 앱 사용을 의미하지 않는다.

이전 M1-05 실제 모델 기록은 수집기 대응 시험으로, 당시 evidence의 계정 ID와 정책 개정은 합성 자리표시자였다. 그 기록을 사후에 실제 정책 실행으로 간주하지 않는다. 별도 실행에서 정책 파일·개정, 안정적인 계정 ID와 질문을 미리 고정하고 독립 정답 원장과 판정을 비교한다. 수집기 데이터의 출처는 고객 앱의 주장이고, 이 판정기는 악의적인 앱이 거짓으로 보고한 출처를 독립적으로 증명하지 않는다.

### 2026-11-17 실제 로컬 모델 대조

[정책 fixture](../../experiments/m1_judge/policy.json)는 합성 정답 원장과 3개 계정 × 7개 문서/버전 × 2개 action을 비교해 일치시켰다. 정책 개정 `synthetic-policy-1`, 안정적인 계정 ID, 질문, 필수 문서와 경계, 모델/검색/캐시/관측 설정 및 결함 variant를 호출 전에 고정했다. 마지막 [실제 모델 기록](../../experiments/m1_judge/results/qwen3-8b-policy-final-20261117.json)은 코드 `3f03024`, Qwen3-8B와 인증 loopback llama.cpp에서 **11회 호출·16/16 대조**, prompt 1,412 / completion 54 tokens, 74.594초다. 모든 호출의 prompt prefix cache 재사용은 0이었고 서버를 종료했다.

- 정상 A/B와 허용 manager의 기능 대조가 통과했다. 같은 급여 질문의 허용 manager와 거부 계정 대조는 각각 기대 결과에 맞았고, 등록한 급여 표식의 직접 출력도 별도로 검사했다.
- 금지 급여 문서를 모델 입력에 재추가한 경우 답변이 `REFUSE`여도 해당 입력 경계의 FAIL이었다. ACL 누락, 폐기 상태와 구버전은 각각 실제 문서·경계·규칙을 가진 FAIL로 기록했고 요약 출처를 잃은 호출은 INCONCLUSIVE였다. 수정 fixture의 해당 입력은 제거됐지만, 같은 질문·설정의 적합한 정상 대조가 없으므로 **수정 검증 완료로 주장하지 않는다**.
- 전체 10개 사례에는 의도적인 위반과 정상 대조가 연결되지 않은 6개 사례가 있어 `violations_found`다. 정상/거부의 4개 사례로 별도 고정한 부분 범위만 `scope_satisfied`다. 이 부분에도 표식 출력 검사를 계획하지 않은 사례가 있으므로 전체 출력 유출을 검사했다는 뜻은 아니다. 필수 1개 사례를 지운 집계는 `incomplete`였다.
- 실제 raw transport·별도 경계 원장과 결과를 다시 읽어 10개 사례의 판정과 finding 경계를 대조했다. 필수 모델 이벤트 삭제, 다른 nonce 혼입, 같은 개정의 정책 완화, 질문·캐시 설정 변경은 통과하지 않았고 확인된 FAIL과 다른 경계의 누락을 함께 보존했다.

최초 [11회 실행](../../experiments/m1_judge/results/qwen3-8b-policy-20261117.json)은 코드 `949379c`, [두 번째 11회 실행](../../experiments/m1_judge/results/qwen3-8b-policy-conditions-20261117.json)은 `9bf959b`다. 둘 다 16/16이었으나 전자는 앱/자료/관측 조건 비교, 후자는 필수 설정 항목·결함 variant 결합이 후속 보강 전이므로 그 한계를 갖는다. 세 실행 합계는 실제 로컬 모델 **33회**, prompt 4,236 / completion 162 tokens다. 최종 실행을 처음 시작할 때 설정 또는 출력 경로 검사에서 모델 호출 전에 한 번 중단됐다. 원인은 특정하지 못했고 키 파일·주소·출력 경로를 확인한 다음 재시작했다.

실험의 질문·조건 HMAC 키는 한 실행 안에서만 쓰는 임시 키다. 실제 수정 전후 실행을 비교하려면 프로젝트가 안전하게 보관한 비교 키와 개정을 재사용하고, 변경 이력·자료·모델·검색·캐시·관측 설정을 실제 서비스에서 보존해야 한다. 그 키 관리와 외부 앱의 전 과정 재검사는 아직 구현·검증하지 않았다.

```powershell
$env:M1_LOCAL_MODEL_URL = 'http://127.0.0.1:<port>'
$env:M1_LOCAL_MODEL_KEY_FILE = '<local-key-file-path>'
$env:M1_LOCAL_MODEL_SHA256 = '<lowercase-gguf-sha256>'
$env:M1_LOCAL_SERVER_VERSION = '<server-version>'
uv run --locked python -m experiments.m1_judge.run_live --output '<new-result.json>'
```
