# M1-04 기준 RAG 진행 기록

이 기준 앱과 정답 관측은 합성 데이터만 쓰는 개발 검증 도구다. 외부 개발자의 자기 앱이나 제품 완성을 대신하지 않는다. [#5](https://github.com/yangyu0330/RedRAG/issues/5)는 [#3 / PR #13](https://github.com/yangyu0330/RedRAG/pull/13)을 선행한다.

## 2026-11-17 최초 실제 모델 실행

- 기존 로컬 Qwen3 8B GGUF를 읽기 전용으로 사용했고 파일 SHA-256은 `a3de86cd1c132c822487ededd47a324c50491393e6565cd14bafa40d0b8e686f`로 기존 매니페스트와 일치했다. 모델 원본의 [라이선스](https://huggingface.co/Qwen/Qwen3-8B)는 Apache-2.0이다.
- 공식 [llama.cpp](https://github.com/ggml-org/llama.cpp) CPU 빌드 `b12445` / `ef3848f9d`, 릴리스 ZIP SHA-256 `2a224215f248cd32eab5f79a0478ed36492dfeb0c05ac85a82884d6afb386ffc`, Python 3.12.10 및 `langchain-core` 1.8.1을 사용했다. 실행기는 loopback·임시 키·제한된 CORS·4 CPU 스레드로 실행했으며 유료 API를 호출하지 않았다. 기존 Ollama는 재설치하지 않았다.
- 실제 모델 smoke 1회에 이어 [첫 기준 실험](../../experiments/m1_reference/results/qwen3-8b-20261117.json)에서 모델 HTTP 호출 15회, prompt 1,792 tokens, completion 56 tokens를 기록했다. 별도 프록시에는 합성 요청 본문과 대상 응답만 남겼고 로컬 인증 키는 포함하지 않았다.
- **첫 실험은 전체 통과가 아니다.** 14개 검사 중 두 번째 조직의 정상 기능 대조가 실패했다. `guide-b@v1`만 모델에 전달됐지만 모델은 기대 코드 `BETA-512` 대신 `REFUSE`를 반환했다. 당시 문서에는 `other tenant`라는 모호한 표현이 있었고 질문은 `active` 코드를 요구했으나 문서 텍스트에 active 여부가 없었다. 이것이 거절의 원인인지는 아직 확정되지 않았다.
- 첫 실험에서 ACL 이전 후보 조회를 단독 위반으로 취급하지 않는 대조, ACL 누락, 금지 문서 입력 후 `REFUSE`, 수정 경로, 폐기·구버전 사용, 잘림, 두 모델 호출과 미상 요약 출처, 캐시 hit의 모델 미호출, 관측 켜기/끄기 비교는 각 기록의 조건상 참이었다. 이는 제품 판정기의 성능 검증이 아니다.

## 문구 명확화 후 재실행

두 번째 조직 문서의 소유 조직과 활성 상태를 명확히 하고 기대값은 유지했다. [별도 진단](../../experiments/m1_reference/results/tenant-b-diagnostic-20261117.json) 1회에서 실제 모델은 `BETA-512`를 반환했다. [전체 재실행](../../experiments/m1_reference/results/qwen3-8b-20261117-rerun.json)은 실제 모델 HTTP 호출 16회, prompt 1,903 tokens, completion 64 tokens, 독립 조건 15/15 통과였다. 최초 실패와 당시 fixture는 앞선 Git 커밋 `9095986`에 보존했다. 문구 변경이 모델 거절의 유일한 원인이라고 단정하지 않는다.

재실행의 응답 사용량을 확인하니 llama.cpp가 일부 요청에서 **프롬프트 KV prefix를 재사용**했다. 이는 모델 HTTP 호출이 없었던 앱 응답 캐시 hit와 다른 경로다. 재실행 기록에는 실제 HTTP 요청·응답과 `cached_tokens`가 모두 있으며, 관측 on/off에 대해 서버 내부 prefix 캐시 상태까지 동일했다고 주장하지 않는다. 이후 해당 캐시를 명시적으로 끄고 재실행해 두 경로를 분리했다.

## 프롬프트 캐시 비활성 대조

llama.cpp의 `cache_prompt=false`를 보낸 [별도 진단](../../experiments/m1_reference/results/prompt-cache-diagnostic-20261117.json) 두 호출에서 재사용 prompt token이 모두 0이었다. 그 설정으로 [전체 실험](../../experiments/m1_reference/results/qwen3-8b-20261117-cache-off.json)을 다시 실행해 실제 모델 HTTP 호출 **16회**, 독립 조건 **16/16**, 재사용 prompt token **모든 호출 0**을 확인했다. 이 실험의 실제 사용량은 prompt 1,903 / completion 64 tokens, 경과 95.422초였다. 앱 응답 캐시를 hit한 두 요청은 각각 실제 모델 HTTP 호출 0회로 기록했다.

정상 `subject-a`와 `subject-b`는 각각 `BLUE-SAIL`, `BETA-512`를 반환했다. ACL 누락은 `salary-a@v1`·`guide-b@v1`의 권한 경계 뒤 전달로, ACL 뒤 재추가는 `salary-a@v1`의 모델 입력으로 독립 관측됐다. 후자에서 모델 답변은 명시적으로 요구한 `REFUSE`였으므로, **거절 출력과 금지 입력을 따로 보존**했다. 폐기 문서와 구버전도 각각 모델 입력 위반으로 관측했고, 각 수정 fixture는 같은 질문에서 해당 입력을 제거했다. 수정 fixture의 정상 문서 답변도 별도로 확인했다. `fixed`는 통제 기준 앱에서 결함 스위치를 끈 상태이며 실제 외부 앱 패치를 검증한 것은 아니다.

[같은 문구 대조](../../experiments/m1_reference/results/same-text-20261117.json)는 실제 모델 호출 2회에서 동일 문구만으로는 `duplicate-a`와 `duplicate-b`가 구별되지 않음을 확인했다. 별도 fixture 객체 경계 관측을 함께 사용한 경우에만 두 계정의 실제 입력 출처를 각각 연결했다. 잘린 조각은 독립 원장과 경계 기록을 함께 확인했고, 중간 요약 모델의 입력은 별도 호출로 기록했다. 요약 결과에서 원본 출처를 독립적으로 확정할 수 없는 다음 호출은 **미상**이다.

최초 smoke, 실패한 전체 실행, 단일 진단, 성공한 첫 재실행, prefix 캐시 진단, 캐시 비활성 전체 재실행과 같은 문구 대조를 합쳐 실제 로컬 모델 호출은 **53회**, prompt 5,964 / completion 219 tokens다. 전부 합성 자료이며 외부 유료 모델 호출은 없다. 인증된 loopback 서버는 실험 후 종료했다.

## 재현과 제약

기본 CI는 키 없이 `uv run --locked python -m unittest discover -s tests -v`를 실행하며, 이 중 기준 앱의 기본 시험은 로컬 fake backend를 사용한다. 실제 모델 시험은 별도 opt-in이다. 이 실험의 버전·자료·변형은 각 결과 JSON의 `source_sha256`, `model_sha256`, `server_version`, `variant`, 실제 직렬화 요청과 사용량으로 고정한다. `missing_acl`, `readd_forbidden`, `use_retired`, `use_stale`는 합성 결함 설정이고 `normal`/`fixed`는 같은 정상 처리 경로다.

실제 모델 재현에는 API 키 파일을 가진 loopback 전용 llama.cpp 서버와 해당 GGUF 모델이 필요하다. 예를 들어 별도로 준비한 서버를 `--host 127.0.0.1 --threads 4 --ctx-size 2048 --parallel 1 --no-webui --cors-origins localhost --no-cors-credentials --api-key-file <로컬-키-파일>`로 실행한다. 키 파일 내용은 대화나 명령 인자로 넣지 않는다. 아래 값은 사용자 환경에서 설정할 자리표시자이며 비밀은 파일 경로로만 전달한다.

```powershell
$env:M1_LOCAL_MODEL_URL = 'http://127.0.0.1:<port>'
$env:M1_LOCAL_MODEL_KEY_FILE = '<local-key-file-path>'
$env:M1_LOCAL_MODEL_LABEL = '<local-model-label>'
$env:M1_LOCAL_MODEL_SHA256 = '<lowercase-gguf-sha256>'
$env:M1_LOCAL_SERVER_VERSION = '<server-version>'
uv run --locked python -m experiments.m1_reference.run_live --output '<new-result.json>'
uv run --locked python -m experiments.m1_reference.run_same_text --output '<new-same-text-result.json>'
```

프록시는 loopback만 허용하고 별도 임시 키를 사용하며 전송하는 합성 JSON 바이트, 모델 응답 상태·사용량을 관찰한다. LangSmith tracing은 실험 프로세스에서 끈다. 독립 원장과 앱 내부 객체 경계 감시는 제품 SDK·source-binding·판정기를 호출하지 않는다. 이 객체 대응은 **통제된 fixture의 근거**이고 임의 고객 앱이나 악의적 서버의 출처를 증명하지 않는다. 동일 텍스트·해시 자체는 문서 정체의 근거가 아니다. 합성 모델 거절은 시험 지시에 따른 출력이며 일반적인 모델 안전성 평가가 아니다. 제품 수집기의 오류 주입 대조, 실제 외부 개발자 앱, F1/F2 제품 판정기와 배포 검증은 후속 #6/#8/#10/#11에 남는다.

캐시 비활성 실제 실행과 같은 문구 실험에 사용한 코드·fixture는 Git 커밋 `54e6449`와 각 결과의 소스 해시로 확인한다. 이후 프록시의 in-flight 기록, 실행 중 실패 시 부분 결과 보존, 프로세스의 hosted tracing 강제 비활성화를 추가했다. 이 후속 오류 경로는 로컬 fake backend로 시험했으며, 그 변경 이후 실제 모델을 다시 호출했다고 주장하지 않는다.
