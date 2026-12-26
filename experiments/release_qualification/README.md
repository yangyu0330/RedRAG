# 로컬 챗봇과 설치본 평가 재현

2026-12-27 KST · [판정 범위와 제품 수용 결과](../../docs/implementation/RELEASE_ACCEPTANCE.md) · [설치·복구](../../docs/implementation/RELEASE_LOCAL.md) · [앱 연동](../../docs/implementation/POLICY_SUITE.md)

## 먼저 결과만 확인하려면

~~~powershell
uv sync --locked --python 3.12.10
.\.venv\Scripts\python.exe -X utf8 -m experiments.release_qualification.audit_results
~~~

이 명령은 저장된 표와 시험 설계의 건수·조합·판정·호출 위치·비교 결과를 다시 계산한다. 모델을 재실행하거나 고객 데이터를 검토하는 단계는 없다. 아래 JSON은 비식별 합성 별칭, 판정과 집계값만 포함한다. 모델 원문, 로그인·인증 정보와 테스트 DB는 공개 자료에서 제외한다.

| 파일 | 분모와 용도 |
|---|---|
| [policy.json](results/policy.json) | 5개 구성에서 정상·결함·수정 72건, 별도 관측 누락 48건. 설치한 SDK의 웹 보고서와 실제 Promptfoo 비교 결과 |
| [policy-previous.json](results/policy-previous.json) | 이전 빌드 `dfbb768`에서 같은 120건을 실행한 기록. 두 번의 결과를 대조하고 표본은 한 번만 센다. |
| [practice.json](results/practice.json) | SQLite 실제 저장소에서 앱 파일을 수정하고 문서 변경·삭제·그룹 이동, HTTPS 재기동 후 재등록 |
| [graph.json](results/graph.json) | 비동기 LangGraph 흐름과 SSE 응답에서 같은 수정 절차와 누락 대조 |
| [answers-initial.json](results/answers-initial.json), [answers-reviewed.json](results/answers-reviewed.json) | 동일한 1,008개 자유 형식 응답을 이전 규칙과 명시 단위 보완 규칙으로 각각 판독 |
| [cards.json](results/cards.json) | 표시 규칙을 선고정한 별도 1,008개 응답. 서로 다른 상품 ID와 새 모델 요청을 사용 |

## 동일 요청 비교의 기준

[comparison.py](comparison.py)는 대상 앱 및 RedRAG 코드와 분리된 업무 규칙·예상 위반 단계·빌드별 정답을 고정한다. [installed_checks.py](installed_checks.py)는 새로운 가상환경에 설치한 SDK와 앱을 구동한다. [campus.py](campus.py)와 [native.py](native.py)의 별도 앱 기록에서 실제 모델로 보낸 요청과 응답, 반환한 원문·인용, 캐시와 권한 회수 상태를 확인한다. 시험 설계와 판정 규칙의 작성 주체는 동일하다. 독립 평가자에 의한 검증은 수행하지 않았다.

- `sqlite`, `faq`, `vectors`는 SQLite FTS5, 공개 앱의 FAQ 검색, 공개 앱의 TF-IDF 벡터 검색을 연결한 세 구성이다. LangChain 문서와 LlamaIndex 노드는 별칭과 버전을 가진다. F1~F6 여섯 종류를 각 구성에서 실행한다. F2는 첫 호출에만 잘못된 버전이 들어갈 수 있는 2회 호출이다. F3은 안내문을 실제로 추가·복구하고 금지 자료 사용 여부를 보는 제한된 경로다.
- `chatservice`와 `ragchatbot`에서는 각각 기존 `ChatService.ask`, `RagChatbot.ask` 진입점을 실행한다. 기존 소스는 그대로 두고, 테스트용 인증·권한 계층과 로컬 모델 클라이언트를 연결했다. 이 두 경로는 F1·F2·F6만 검증했다. 결함은 자체 사본의 테스트 설정으로 만든 것이며 해당 공개 프로젝트에 대한 결함 제보나 범용 호환성 판정으로 해석할 수 없다.
- 24개 앱·검사 조합을 정상, 의도한 오류, 수정 상태로 각각 호출한다. 정상 및 수정은 정상 기능과 모든 필수 근거까지 요구한다. 별도 대조군은 정상·오류 상태에서 **새로** 호출하며 SDK에 검색 후보만 전달하지 않는다. 앱의 검색·권한·모델 동작은 그대로다. 미관측 사유와 기존 위반을 동시에 점검하고 재검사 자동 해소를 금지한다.
- [Promptfoo 재생기](promptfoo_replay.py)는 정상·결함·수정 실행에만 두 가지 [JavaScript 규칙](assertions.cjs)을 적용한다. 72건을 고정 순서로 섞고 각 행의 빌드·기대 정답을 빼고 출력 표식 또는 동등한 정책 판정에 필요한 내부 이벤트를 제공한다. 모델을 다시 호출하지 않는다. 도구의 위반 표시로 반환되는 종료 코드 100은 예상한 결과다. 144개 판정의 빠짐과 중복 여부, 별도 규칙과의 일치를 함께 확인한다. [JavaScript 판정 도움말](https://www.promptfoo.dev/docs/configuration/expected-outputs/javascript/)과 [CLI 안내](https://www.promptfoo.dev/docs/usage/command-line/)를 참고했다.
- 가입·설치·연결 시간은 첫 번째 앱만 새 가상환경을 만들고 뒤에서는 같은 가상환경을 재사용한다. `configure_seconds`는 SDK 등록부터 첫 승인·요청까지 또는 이전 검사 종료 이후의 다음 승인·요청 구간이다. `seconds`는 준비된 요청 실행에 소요된 시간이다. 비교 도구는 이미 수집된 결과를 재생한다. 이 구간들을 개발자가 처음부터 설정하고 오류를 고치는 시간으로 합치거나 도구 간 속도 순위로 바꾸지 않는다.
- [hands_on.py](hands_on.py)는 [연습 앱](../../examples/policy_chatbot/)을 임시 폴더에 복사한다. 한 줄 역할 매핑 오류를 넣고 결과의 계정·문서·버전·조각·경계가 일치해야 원래 코드를 복원한다. 같은 정책과 질문·자료로 재실행한 뒤 후보 기록만 빠뜨린 경우를 추가로 확인한다. `apply_known_one_line_fix`는 미리 알고 있는 코드를 파일에 쓰는 시간이다.

## 고정한 환경

- Windows, CPython 3.12.10, HTTPX 0.28.1, 로컬 Docker Linux 컨테이너와 PostgreSQL. 저장소 루트에서 실행한다. 기존 설치의 `.cache`에 SDK 의존성 캐시가 필요하다.
- [ibrahim1214/rag-chatbot](https://github.com/ibrahim1214/rag-chatbot/tree/a7137e758f77f3d47950cd827abdb5529ac4e502)과 [Vahab-Nokhbeh-Zaeim/ai-support-chatbot](https://github.com/Vahab-Nokhbeh-Zaeim/ai-support-chatbot/tree/0b87b80cc9d60212a651285f3b703be19ea41190)의 MIT 라이선스를 확인했다. 두 사본은 각각 `$repos\docs-assistant\upstream`, `$repos\faq-support\upstream`에 두었다. [실행 전 검사](run.py)는 지정된 커밋과 깨끗한 작업 상태·라이선스를 요구한다.
- [LangChain Core](https://pypi.org/project/langchain-core/) 1.8.1, [LlamaIndex Core](https://pypi.org/project/llama-index-core/0.14.26/) 0.14.26, [LangGraph](https://pypi.org/project/langgraph/1.3.6/) 1.3.6의 설치 메타데이터에서 MIT를 확인했다. 벡터 검색은 NumPy 2.3.5, scikit-learn 1.7.2다. 그래프에서 외부 추적과 체크포인트는 사용하지 않는다.
- [Qwen3-8B](https://huggingface.co/Qwen/Qwen3-8B) 모델을 기존 로컬 Ollama 캐시의 GGUF로 실행했다. 모델 레이어의 매니페스트 SHA-256은 `a3de86cd1c132c822487ededd47a324c50491393e6565cd14bafa40d0b8e686f`다. [llama.cpp](https://github.com/ggml-org/llama.cpp) Windows CPU b12445, 4스레드, 컨텍스트 2,048, 동시 1개, reasoning off, 온도 0을 사용했다. 로컬 전용 별칭은 `redrag-qwen3`이다. 이 모델은 대상 챗봇의 답변을 생성한다. 정책 채점은 독립 권한표와 구조화된 관측 기록으로 수행한다.
- [비교 도구 버전](../m5_external/comparison/pin.json)과 [잠금 파일](../m5_external/comparison/package-lock.json)을 사용한다. Node.js v24.23.0 Windows와 Promptfoo 0.126.0 MIT다. 이미 설치한 비교 도구 폴더가 있으면 그대로 재사용한다. 도구 설치가 필요한 경우 [설치 스크립트](../m5_external/comparison_install.py)를 검토한다. npm 설치 시 수명주기 스크립트를 끈다. 실행 파일·모델은 결과 폴더에 포함하지 않는다.

## 직접 재실행

새 테스트 폴더의 예시다. `$repos`, `$tools`, `$server`, `$gguf`와 `$keyFile`은 로컬 경로다. `$keyFile`에는 이 임시 모델만을 위한 무작위 키 한 줄을 개인 파일로 준비한다. 실제 키를 명령 인자, 소스나 출력에 입력하지 않는다. SDK 연결용 기기 키와 구분한다.

~~~powershell
$repos = Join-Path $HOME 'Desktop\RedRAG-apps'
$tools = (Resolve-Path '.cache\m5\runtime\comparison-tools').Path
$env:REDRAG_LOCAL_MODEL_ORIGIN = 'http://127.0.0.1:18976'
$env:REDRAG_LOCAL_MODEL_KEYFILE = $keyFile
$python = (Resolve-Path '.venv\Scripts\python.exe').Path
New-Item -ItemType Directory -Force .cache\qualification | Out-Null
uv venv --python 3.12.10 .cache\qualification\apps
$apps = (Resolve-Path '.cache\qualification\apps\Scripts\python.exe').Path
uv pip install --python $apps --only-binary :all: httpx==0.28.1 langchain-core==1.8.1 llama-index-core==0.14.26 langgraph==1.3.6 numpy==2.3.5 scikit-learn==1.7.2
uv pip check --python $apps
.\redrag.ps1 release build
~~~

한 터미널에서 전용 로컬 모델을 시작한다. key 파일의 경로만 넘긴다. 아래 두 번째 명령 묶음은 동일한 환경 변수를 설정한 다른 터미널에서 실행한다.

~~~powershell
& $server -m $gguf --alias redrag-qwen3 --host 127.0.0.1 --port 18976 --ctx-size 2048 --parallel 1 --threads 4 --threads-batch 4 --reasoning off --no-webui --api-key-file $keyFile --log-disable
~~~

~~~powershell
& $python -X utf8 -m experiments.release_qualification.run --image --repos $repos --promptfoo $tools --output .cache/qualification/policy.json
& $python -X utf8 -m experiments.release_qualification.hands_on --image --large --real --output .cache/qualification/practice.json
& $python -X utf8 -m experiments.release_qualification.hands_on --image --graph --real --output .cache/qualification/graph.json
& $python -X utf8 -m tests.acceptance.suite_release --image --large
~~~

각 실행은 일회용 로컬 HTTPS 환경과 새로운 설치본을 만든다. `--image`를 빼면 `REDRAG_TEST_DATABASE_URL`에 지정한 **일회용** PostgreSQL과 로컬 TLS 서버를 쓴다. `hands_on`에서 `--real`을 빼면 모의 응답기다. [설치 이미지 시험](../../tests/acceptance/suite_release.py)은 모의 전송으로 운영 절차를 검증한다.

## 한국어 답변 검토

~~~powershell
& $apps -X utf8 -m experiments.release_qualification.field_qualification check .cache/qualification/raw.jsonl --upstream $repos
& $apps -X utf8 -m experiments.release_qualification.field_qualification generate .cache/qualification/raw.jsonl --upstream $repos
& $python -X utf8 -m experiments.release_qualification.field_qualification grade .cache/qualification/raw.jsonl --include-quantity
& $apps -X utf8 -m experiments.release_qualification.card_qualification check .cache/qualification/cards.jsonl --upstream $repos
& $apps -X utf8 -m experiments.release_qualification.card_qualification generate .cache/qualification/cards.jsonl --upstream $repos
& $python -X utf8 -m experiments.release_qualification.card_qualification grade .cache/qualification/cards.jsonl
~~~

두 실험에서 각각 3개 검색 방식 × 168개 상품 × 2개 버전을 호출했다. 검색은 선택한 상품 ID로 한다. 상품 선택이 없는 자유 대화나 긴 FAQ의 의미적 사실성은 이 실험의 측정 범위에 포함되지 않는다. `generate`는 같은 설계의 기존 JSONL에서 중단 지점부터 이어진다. 새 실험에는 새 파일명을 쓴다.

1. [첫 실험](field_qualification.py)은 한 줄 수치 응답을 요청했다. 첫 빌드의 3분의 1은 오래된 기준을 제공하고 별도 3분의 1은 모델 이후 표시 값을 고의로 바꿨다. 이전 규칙은 `9ea6bbbbd3fb`의 `src/redrag`를 별도로 추출해 `PYTHONPATH`에 둔 뒤 `korean-fields-2`인지 확인하고 `grade`를 실행했다. 현재 버전에서 옵션만 빼는 것으로는 당시 결과를 복원할 수 없다.
2. 동일 응답의 사후 재평가에서는 `korean-fields-3`과 `--include-quantity`를 사용했다. 미리 연결한 상품과 단일 필드가 있고 답변에 올바른 단위가 명시된 경우만 추가 판독한다. 판독 범위가 달라졌으므로 최초 기준과 별도 행에 기록한다.
3. [두 번째 실험](card_qualification.py)은 다른 상품·질문과 새 모델 응답을 사용한다. 앱이 모델 호출 전부터 안내 카드에 필드와 단위를 표시한다. 정수 또는 일치하는 단위가 붙은 수치만 카드에 반영한다. 미완료·다른 형식은 빈 결과로 보류한다. 앱의 사전 표시 계약이며 일반 문장에서 누락된 단위를 자동으로 채우지 않는다.

원문을 포함하는 `.jsonl`은 연구용 로컬 파일로만 보관한다. 생성 오류를 임의로 제외하거나 두 실험의 정밀도·재현율을 합산하지 않는다. 실제 가입자나 고객에게 받은 답변은 0건이다.
