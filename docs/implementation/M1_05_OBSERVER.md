# M1-05 LangChain 수집기 진행 기록

이 수집기는 외부 개발자가 자신의 앱에서 실제 신분·문서 사용 경로를 연결하기 위한 초기 구현이다. 이 문서의 합성 앱은 실제 외부 개발자의 앱을 대신하지 않는다. 관련 작업은 [#6](https://github.com/yangyu0330/RedRAG/issues/6), 선행 PR은 [#13](https://github.com/yangyu0330/RedRAG/pull/13)·[#15](https://github.com/yangyu0330/RedRAG/pull/15)다.

## 현재 연결 방식

`redrag.observer.evidence.EvidenceSession`은 실행 서버가 고정한 전체 scope와 앱·자료·정책·수집기 버전, 프로젝트 HMAC 키와 키 버전을 받는다. 개발자가 기존 앱의 다음 위치를 명시적으로 연결해야 한다.

1. 인증이 끝난 후 실제 principal의 subject·tenant를 `identity`에 전달한다. 질문에 적힌 역할이나 요청자가 주장한 신분을 사용하지 않는다.
2. 기존 retriever 결과를 `retrieval_candidates`, 기존 권한 검사 이후 전달된 문서를 `context_read`로 기록한다. 각 문서에 안정적인 ID·버전·청크 ID가 필요하다. 수집기는 권한 필터를 추가하거나 수정하지 않는다.
3. 각 비스트리밍 LangChain 모델 호출을 `ObservedRequest.model(call_id)`로 감싼다. 이는 호출 span의 시작과 종료를 관찰할 뿐, 전송 확인이 아니다.
4. 실제 모델 제공자에 전달한 직렬화 요청에 대해 성공 응답을 받은 **기존 transport 경계**에서 같은 바이트와 명시적인 문서별 메시지·문자 위치를 `provider_response`로 전달한다. 연결 종료·타임아웃·시작 콜백·중간 프록시에 보낼 준비만 한 요청은 이 훅을 호출할 근거가 아니다. 현재 임의 모델 클라이언트의 transport에 자동 설치되는 범용 어댑터는 없다. 테스트에서는 별도 프록시가 같은 바이트의 실제 수신을 추가로 대조한다.
5. 캐시가 있는 앱은 hit/miss와 읽어온 출처를 `cache_lookup`으로 별도 기록한다. 모든 호출이 종료된 뒤 `finish`로 pipeline 종료와 전용 provider의 flush를 확인한다.

최종 입력에는 문서 ID·버전·청크, 해당 조각의 문자 위치와 프로젝트 키 HMAC만 남는다. 출처 바인딩은 앱 연결 코드의 **주장**이고 텍스트·해시 일치만으로 문서 정체를 확정하지 않는다. 요약처럼 출처를 잃은 변환은 미상으로 남기며 `derived_from_call_ids`에 앞선 모델 호출 관계를 보존한다. 지원 경로에 필수 이벤트가 빠지거나 내부 순서·호출 대응에 문제가 있거나 flush에 실패하면 `complete`가 되지 않는다. 확인된 다른 이벤트는 결과에 남는다. 공급자의 성공 응답은 이 연결이 관측한 직렬화 요청에 대한 응답이지, 공급자 내부의 프롬프트 변환이나 악의적 서버 동작까지 증명하지 않는다.

코드의 구체적인 연결 예시는 합성 앱의 [`experiments/m1_reference/app.py`](../../experiments/m1_reference/app.py)와 동기·비동기 비교의 [`experiments/m1_observer/run_live.py`](../../experiments/m1_observer/run_live.py)에 있다. 기준 앱에 선택적 훅을 붙인 변경량은 `02f0421`에서 `91b6c92`까지 해당 파일 기준 추가 50줄·삭제 5줄이다. 이는 합성 fixture의 계측 변경량이며 임의 고객 앱의 예상 비용이나 실제 외부 개발자가 작성한 코드가 아니다. SDK 설치 외에 위 인증, 경계, 출처, transport 위치의 변경이 필요하며 한 줄 연동이라고 주장하지 않는다.

## 버전과 범위

| 항목 | 현재 검증 범위와 한계 |
|---|---|
| Python | 3.12.10, lockfile의 조합 |
| LangChain | `langchain-core==1.8.1`; 통제된 retriever와 비스트리밍 `invoke`/`ainvoke` |
| 관측 | `openinference-instrumentation-langchain==0.1.87`, `opentelemetry-sdk==1.45.2`; 각 프로젝트의 공개 메타데이터 기준 Apache-2.0 |
| 모델 입력 | 단일 텍스트 메시지 부분의 명시적 위치; 문서별 exact/truncated/derived/unknown과 다중 호출 구분 |
| 캐시 | 고객 코드가 실제 cache hit/miss와 출처를 연결한 경로; 모델을 호출하지 않았다는 사실과 출처 미상을 별도로 기록 |
| 미지원 | 일반적인 모든 LangChain 앱·모델 클라이언트, 스트리밍, 자동 재시도, 도구 호출·멀티모달, 임의 에이전트/메모리 변환, 자동 source binding과 외부 서버의 허위 기록 증명 |

재현 시 `uv sync --locked --extra langchain-observer`로 잠긴 선택 의존성을 설치한다. 실제 앱에 붙이기 전 버전별 동작과 transport를 별도로 시험해야 한다. Python과 의존성 선택은 [OpenInference LangChain 공식 패키지](https://pypi.org/project/openinference-instrumentation-langchain/) 및 [OpenTelemetry Python SDK](https://opentelemetry-python.readthedocs.io/en/stable/sdk/trace.html)의 문서와 실제 잠금·실행 결과에 근거한다. 그 패키지의 지원 범위를 RedRAG의 지원 범위로 바꾸지 않는다.

## 계측 공존과 비밀 경계

`LangChainObservation`은 기존 글로벌 OTel provider를 덮어쓰지 않고 전용 provider와 프로세서를 사용한다. OpenInference의 LangChain instrumentor는 프로세스의 callback-manager 생성을 감싸므로, 이미 같은 instrumentor가 설치됐으면 이를 교체하거나 제거하지 않고 충돌로 중단한다. 앱 시작 전 한 번 설치하고 활성 요청이 끝난 뒤 종료해야 하며, 외부 코드가 동시에 instrumentor를 설치·제거하는 경우는 지원하지 않는다. 요청 span을 현재 OTel context에 연결하므로 기존 trace의 부모 관계에는 영향을 줄 수 있다. 기존 관측 시스템이 자체적으로 내보내는 데이터는 RedRAG의 전용 경로와 별개다.

전용 프로세서는 OpenInference span에서 부모 관계와 LLM span 수만 유지하며 원시 span을 내보내지 않는다. 입력·출력·retrieval 내용 및 모델 매개변수의 OpenInference 기록도 명시적으로 숨긴다. 시작 span이 아니라 성공 응답이 확인된 직렬화 경로와 필요한 source hook을 별도로 요구한다. 상세 설정은 [OpenInference의 공개 마스킹 설정](https://github.com/Arize-ai/openinference/blob/main/spec/configuration.md)을 참고한다.

현 단계의 수집기는 네트워크 exporter를 제공하지 않는다. 앱이 넣은 식별자 자체에 민감한 값이 들어갈 수 있으므로, SDK의 메모리 결과를 그대로 SaaS에 전송해도 안전하다는 뜻이 아니다. 고객 측 allowlist·비밀 검사·크기 제한·전송은 후속 #7에서 구현하고 검증한다. 이 제약은 앱의 일반 API 응답을 워커가 받는 별도 경로를 없애지 않는다. 합성 자료의 독립 프록시는 시험 목적상 원시 요청·응답을 기록하며 제품 기본 수집 경로가 아니다.

## 실행

```powershell
uv sync --locked --extra langchain-observer
uv run --locked python -m unittest discover -s tests -v
```

기본 시험의 모델 응답은 fake backend다. 실제 모델 비교는 로컬 전용 서버와 별도 opt-in으로 실행하고, 프롬프트 캐시 설정·모델 해시·원시 합성 관측과 SDK 증거를 결과 파일에 기록한다. 외부 고객 앱, 배포, F1/F2 제품 판정과 서비스 완성을 입증하지 않는다.

### 2026-11-17 실제 로컬 모델 대조

[합성 실행 결과](../../experiments/m1_observer/results/qwen3-8b-observer-20261117.json)는 코드 커밋 `63895d3` 및 파일별 SHA-256을 기준으로 한다. Qwen3-8B GGUF와 인증된 loopback llama.cpp CPU 서버에서 실제 모델 HTTP 요청 **16회**, 대조 **15/15**, prompt 1,888 / completion 68 tokens, 138.094초를 기록했다. prefix cache 재사용 prompt token은 모든 호출에서 0이었다. 실험 후 서버를 종료했다. 모델·실행기 출처와 해시는 [M1-04 기록](M1_04_REFERENCE.md)에 있다.

- 수집기 미설치, 동기 `invoke`, 별도 비동기 fixture의 retriever/model `ainvoke`에서 같은 직렬화 요청과 정상 답변을 확인했다. 독립 경계 기록 및 프록시 관측을 다시 읽어 16개 사례의 정답 결과를 재계산했다.
- 금지 문서를 경계 뒤 재추가한 요청은 답변이 `REFUSE`여도 모델 입력에서 `salary-a@v1`이 관측됐고, 수정 fixture에서는 빠졌다. ACL 누락, 폐기·구버전, 잘림, 같은 텍스트의 다른 출처도 합성 독립 원장과 대조했다.
- 두 번 호출하는 중간 요약에서는 첫 호출의 입력을 기록했고 두 번째 호출에서 출처를 미상으로 유지하며 앞선 호출 관계를 남겼다. cache hit에서는 모델 호출 0회와 `not_executed`를 기록했다.
- 수집기에서 문서 버전을 의도적으로 잘못 기록하자 독립 원장과 불일치가 발생했다. 수집기의 자체 `complete`는 그 허위 값을 스스로 검증하지 못하므로 독립 대조가 필요하다. 권한 경계 이벤트를 생략했을 때는 해당 coverage가 `missing`이었다. 별도의 fake backend 자동시험은 문서 ID 변조·동시 계정·추가 미연결 호출·flush 실패·잘못된 lineage도 확인한다.

이후 반례 검토에서 **캐시 hit 후 계측에 연결되지 않은 모델 호출**이 있으면 초기 코드가 호출 미실행으로 기록할 수 있음을 발견했다. 커밋 `7a101ca`에서 미연결 호출을 따로 보존하도록 수정했다. [별도 실제 모델 재검사](../../experiments/m1_observer/results/qwen3-8b-cache-untracked-20261117.json)는 모델 호출 2회, 5/5 조건, prompt 136 / completion 7 tokens였다. 캐시만 반환할 때는 모델 호출 0회와 `not_executed`, 캐시 이후 별도 호출이 실제 전달된 경우는 `missing`으로 기록했다. prefix cache 재사용은 0이었고 서버는 종료했다. 전체 16회 실험은 수정 **이전** 코드 `63895d3`의 결과이며, 수정 이후에는 이 반례를 별도로 실제 모델에서 확인했다.

같은 환경에서 키 파일 경로만 환경 변수로 지정해 재현한다. 결과 경로는 새 파일이어야 하며 키 값은 명령 인자나 결과에 넣지 않는다.

```powershell
$env:M1_LOCAL_MODEL_URL = 'http://127.0.0.1:<port>'
$env:M1_LOCAL_MODEL_KEY_FILE = '<local-key-file-path>'
$env:M1_LOCAL_MODEL_SHA256 = '<lowercase-gguf-sha256>'
$env:M1_LOCAL_SERVER_VERSION = '<server-version>'
uv run --locked python -m experiments.m1_observer.run_live --output '<new-result.json>'
uv run --locked python -m experiments.m1_observer.run_cache_check --output '<new-cache-result.json>'
```
