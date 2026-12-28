# 로컬 챗봇과 설치본 평가 재현

2026-12-27~28 KST · [판정 범위와 제품 수용 결과](../../docs/implementation/RELEASE_ACCEPTANCE.md) · [설치·복구](../../docs/implementation/RELEASE_LOCAL.md) · [앱 연동](../../docs/implementation/POLICY_SUITE.md)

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
| [units-practice.json](results/units-practice.json), [units-graph.json](results/units-graph.json) | 단위 진단 기능이 들어간 SDK로 연습 앱과 그래프 앱의 실제 Qwen 정책 검사를 다시 실행한 결과 |
| [unit-review.json](results/unit-review.json) | 최초 1,008건과 지시 변경 후 새로 생성한 1,008건의 원답·최종 표시·단위 진단·대조 상태와 전환 건수 |
| [prompt-controls.json](results/prompt-controls.json) | 최초·변경 지시에서 144건씩 추출하고 같은 요청에 세 가지 지시로 총 432회 추가 호출 |
| [question-particles.json](results/question-particles.json) | 조사 한 글자가 어색했던 504건 중 기존 대조군에 포함된 72건의 질문만 교정한 사후 실험 |
| [repeated-unit.json](results/repeated-unit.json) | 새 지시에서 같은 단위가 반복된 자료와 항목·값이 같은 여섯 상품, 두 빌드, 세 조건의 사후 확인 |
| 문장 조건 [이전](results/sentences-prior.json) · [1차](results/sentences-interim.json) · [최종](results/sentences-reviewed.json) | 모두 같은 480건. 개발용 240건과 다른 질문·상품 240건을 분리 |
| 형식 지시 생략 [이전](results/neutral-prior.json) · [1차](results/neutral-interim.json) · [최종](results/neutral-reviewed.json) · [추가 검산](results/neutral-literal.json) | 모두 같은 240건. 검산은 기존 판독기의 미분류까지 다시 확인하고 최초 결과를 유지 |
| [response-limits.json](results/response-limits.json) | 미완료 3건에 한해 출력 한도 28·96토큰으로 각 3회 재호출. 최초 결과와 합산하지 않음 |
| 추가 평가 [이전](results/fresh-prior.json) · [1차](results/fresh-interim.json) · [최종](results/fresh-reviewed.json) | 최종 판독 규칙 고정 후 다른 항목명·질문·상품 240건으로 생성. 세 버전이 같은 파일 사용 |
| [fresh-guided.json](results/fresh-guided.json) | 추가 평가 240건의 검색 자료·질문·모델·상한을 유지하고 SDK의 선택 문구로 다시 생성한 결과 |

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

### 단위 누락 분석과 대응 시험

[분석과 적용 방법](../../docs/implementation/KOREAN_UNIT_REVIEW.md)에 업무 판정, 숫자만 대조한 정보, 추가 호출을 구분했다. 기기 안에서만 실행한다. `$repos`, `$apps`, `$python`과 모델 환경 변수는 위 준비 단계를 사용한다. 새 요청에는 별도 파일을 쓰고, 이전 `raw.jsonl`은 보존한다. 실험용 앱 환경에서 SDK 모듈을 읽을 수 있게 한다.

~~~powershell
uv pip install --python $apps --only-binary :all: jsonschema==4.26.0 cryptography==50.0.2
$env:PYTHONPATH = (Resolve-Path src).Path
$work = (Resolve-Path .cache/qualification).Path
& $apps -X utf8 -m experiments.release_qualification.unit_prompt check "$work/units.jsonl" --upstream $repos
& $apps -X utf8 -m experiments.release_qualification.unit_prompt generate "$work/units.jsonl" --upstream $repos
& $python -X utf8 -m experiments.release_qualification.unit_review "$work/raw.jsonl" --intervention "$work/units.jsonl"
& $apps -X utf8 -m experiments.release_qualification.prompt_controls generate "$work/control" --upstream $repos
& $python -X utf8 -m experiments.release_qualification.prompt_controls grade "$work/control" --original "$work/raw.jsonl" --intervention "$work/units.jsonl"
& $apps -X utf8 -m experiments.release_qualification.particles generate "$work/particles.jsonl" --upstream $repos
& $python -X utf8 -m experiments.release_qualification.particles grade "$work/particles.jsonl" --original "$work/raw.jsonl" --repeat "$work/control-repeat.jsonl"
& $apps -X utf8 -m experiments.release_qualification.repeated_unit generate "$work/repeated"
& $python -X utf8 -m experiments.release_qualification.repeated_unit grade "$work/repeated" --original "$work/units.jsonl"
~~~

1. [같은 요청의 새 생성](unit_prompt.py)은 1,008건의 검색 경로·선택 행·질문·빌드·의도적 표시 변경을 유지한다. 시스템 지시만 바꾼다. 제한 디코딩, 출력 보정, 답변 내용에 따른 재호출은 없다. [원래 판독기](field_qualification.py)의 `--include-quantity` 기준을 유지하고 [추가 검산](unit_review.py)에서 원답·최종 형식과 SDK 집계를 각 기록과 대조한다.
2. [문구 대조군](prompt_controls.py)은 검색 3종 × 빌드 2종 × 질문 형식 4종 × 원래 결함 그룹 3종에서 각 2건을 출력과 관계없이 고른다. 144개 입력마다 기존 지시 반복, 쉼표 금지 문장만 제거, 끝에 단위 사용 문장만 추가를 실제로 생성한다. 기존·개선 응답은 해당 144건을 다시 읽는다. 추가 호출 432회는 원답의 형태를 분석하며 최종 답변 수에 더하지 않는다.
3. [새 상품과 자연어 질문](natural_units.py)에서는 5개 단위와 16가지 질문 형태를 각 검색 경로에 균형 있게 배치했다. 480건 중 앞 240건은 개발용, 뒤 240건은 다른 문구와 상품으로 구성된 평가용이다. 별도 `--neutral`은 평가용 240건에서 형식·단위·길이를 요청하는 문장을 없앤다. 둘 다 모델 출력을 가공하지 않는다. 출력 길이 상한은 다른 실험과 같은 28토큰이다. 독립된 정규식이 읽을 수 없는 응답은 정오 집계에서 제외하되 전체 분모, 보류 및 판독기 밖의 경보 수에 남긴다. 독립된 사람이 라벨을 단 자료는 없다.
4. `--neutral`의 일부 응답을 본 뒤 인사말과 따옴표 처리를 보완했다. [추가 검산](conversation.py)의 `replay`는 처음 지정한 단순 판독기의 결과와 그 밖의 인사말·따옴표·강조 표시를 별도로 센다. 이 파일로 개발한 기능에 대한 새 평가에서는 상품·항목명·질문 조합을 다시 바꿔 `8e12868` 이후 240건을 생성했다. 시스템 지시는 `--neutral`과 같고 출력 한도는 96토큰이다. `v1`의 120건만 자료가 오래되었다. `v2`의 120건은 다른 상품이라 수정 전후 쌍으로 세지 않는다.
5. [출력 길이 확인](response_limits.py)은 원본 파일의 모든 요청과 출처·모델 원답·표시가 일치하는지 확인하고, 생성이 끝나지 않았던 요청만 원래 순서로 뽑는다. 각 상한에서 한 번씩 생성해 실제 종료 이유·출력 토큰과 응답 앞부분의 일치를 다시 확인한다. 성공할 때까지 반복하지 않는다. 원본 판정에도 반영하지 않는다.
6. `conversation --guided`는 `Fresh`의 240개 입력에 대한 추가 호출이다. 실제 앱이 `Field.unit_instruction_for`로 검색한 단일 행의 항목과 단위를 확인한 다음, 그 문구만 기존 자료 앞에 붙인다. 기준표의 정답은 모델에 보내지 않는다. 답변 후처리가 없으며 `Fresh`와 같은 별도 정규식으로 라벨을 붙인다. `v1`의 의도적인 이전 값도 그대로 보낸다. 이 실험의 단위별 건수는 각 48건이다.
7. [조사 대조군](particles.py)은 ‘신청 수량’과 ‘반품 기한’ 뒤에 조사를 잘못 붙였던 세 질문 형태를 사용한다. 기존 144건 중 해당하는 72건을 전부 선택했다. ‘는·를·가’를 ‘은·을·이’로 각각 바꿨다. 모델 지시와 검색 결과 등 조건은 그대로다. 최초 응답과 기존 지시 반복 응답은 다시 호출하지 않고 보관한 기록으로 비교한다.
8. [중복 단위 확인](repeated_unit.py)은 전체 재생성 후 별도로 골랐다. SQLite 자료에서 모델에 전달된 반품 기한이 20일인 12행을 모두 사용했다. 두 빌드에서 같은 질문과 자료를 쓰므로 고유한 모델 입력은 6개다. 새 문구 반복·조사 교정·기존 문구 뒤에 단위 명시의 세 조건으로 각각 12회 더 호출한다. 최초 집계에는 반영하지 않는다.

~~~powershell
& $apps -X utf8 -m experiments.release_qualification.natural_units check "$work/sentences.jsonl" --upstream $repos
& $apps -X utf8 -m experiments.release_qualification.natural_units generate "$work/sentences.jsonl" --upstream $repos --development-only
& $apps -X utf8 -m experiments.release_qualification.natural_units generate "$work/sentences.jsonl" --upstream $repos
& $apps -X utf8 -m experiments.release_qualification.natural_units generate "$work/neutral.jsonl" --upstream $repos --neutral
& $apps -X utf8 -m experiments.release_qualification.response_limits generate "$work/probe" --original "$work/neutral.jsonl" --upstream $repos
& $apps -X utf8 -m experiments.release_qualification.conversation check "$work/fresh.jsonl" --upstream $repos
& $apps -X utf8 -m experiments.release_qualification.conversation generate "$work/fresh.jsonl" --upstream $repos
& $apps -X utf8 -m experiments.release_qualification.conversation generate "$work/guided.jsonl" --upstream $repos --guided

$prior = New-Item -ItemType Directory -Path (Join-Path $work ('prior-' + [guid]::NewGuid().ToString('N')))
git archive --format=tar -o "$prior/source.tar" 65691092b1e212cc024a0471e6729de82d1be733 src/redrag
tar -xf "$prior/source.tar" -C $prior
$interim = New-Item -ItemType Directory -Path (Join-Path $work ('interim-' + [guid]::NewGuid().ToString('N')))
git archive --format=tar -o "$interim/source.tar" 46fe507474bc2491cd6cf056457541a6f2e0cddc src/redrag
tar -xf "$interim/source.tar" -C $interim
$current = (Resolve-Path src).Path
try {
  foreach ($root in @("$prior/src", "$interim/src", $current)) {
    $env:PYTHONPATH = $root
    & $python -X utf8 -m experiments.release_qualification.natural_units grade "$work/sentences.jsonl"
    & $python -X utf8 -m experiments.release_qualification.natural_units grade "$work/neutral.jsonl" --neutral
    & $python -X utf8 -m experiments.release_qualification.conversation grade "$work/fresh.jsonl"
  }
} finally {
  $env:PYTHONPATH = $current
}
& $python -X utf8 -m experiments.release_qualification.conversation replay "$work/neutral.jsonl"
& $python -X utf8 -m experiments.release_qualification.conversation grade "$work/guided.jsonl" --guided
& $python -X utf8 -m experiments.release_qualification.response_limits grade "$work/probe" --original "$work/neutral.jsonl"
~~~

`grammar`가 차례대로 `korean-fields-3`, `korean-fields-4`, `korean-fields-5`인지, 같은 실험에서 `corpus`와 `manifest`가 같은지 확인한다. [검산 코드](verify_units.py)는 세 판독기가 같은 답변을 읽었는지와 경로·단위·개발 및 평가 그룹별 분모를 대조한다. `compared`는 대조를 끝낸 수, `held`는 미완료를 포함한 나머지, `unlabeled`는 별도 판독기가 라벨을 부여하지 못한 수다. `unlabeled_compared`가 있으면 해당 건은 대조를 끝냈더라도 정오 통계에 넣지 않는다. `tp`·`tn`·`fp`·`fn`은 문장 시험에서 라벨과 대조 결과가 모두 있는 사례만 센다. 새 모델 생성은 온도가 0이어도 원문과 실행 시간이 달라질 수 있다. 여러 생성 작업이 한 로컬 모델을 공유했으므로 `seconds`에는 대기 시간이 포함된다. 처리량 비교용 수치로 사용하지 않는다.

### 고정한 판독기와 실제 설치본 대조

중복 단위 진단을 더한 뒤 업무 대조 건수에 변화가 없는지 따로 확인한다. 앞의 두 버전과 같은 방식으로 `8e12868a6b76c044c06b183be549472110be477e`의 `src/redrag`를 새 폴더에 풀어 `PYTHONPATH`에 지정한다. 이 시점의 `korean-fields-5`에서 `unit_prompt grade`와 문장 시험의 `grade`를 실행한다. 최신 `unit_review`의 `intervention.score`, 문장 시험의 최신 `grade`와 각각 대조한다. 이전 버전에서는 최신 진단용 모듈을 불러오지 않는다.

로컬 프로젝트에서 내려받아 확인한 SDK wheel을 `$wheel`에 지정하면 새 폴더에 해당 패키지만 설치해 같은 시험을 실행할 수 있다. 아래 검산은 기존 가상환경의 라이브러리를 사용한다. 이전의 원본 파일과 새로 생성한 파일을 구분하고 같은 파일에 대해서만 결과가 동일한지 확인한다.

~~~powershell
$target = Join-Path $work ('wheel-' + [guid]::NewGuid().ToString('N'))
uv pip install --offline --no-deps --python $python --target $target $wheel
if ($LASTEXITCODE) { throw 'SDK 설치 실패' }
$savedPath = $env:PYTHONPATH
try {
  $env:PYTHONPATH = $target
  & $python -c "import os, pathlib, redrag; assert pathlib.Path(redrag.__file__).resolve().is_relative_to(pathlib.Path(os.environ['PYTHONPATH']).resolve())"
  if ($LASTEXITCODE) { throw '설치한 SDK 경로를 확인하세요' }
  & $python -X utf8 -m experiments.release_qualification.unit_review "$work/raw.jsonl" --intervention "$work/units.jsonl"
  & $python -X utf8 -m experiments.release_qualification.natural_units grade "$work/sentences.jsonl"
  & $python -X utf8 -m experiments.release_qualification.natural_units grade "$work/neutral.jsonl" --neutral
  & $python -X utf8 -m experiments.release_qualification.conversation grade "$work/fresh.jsonl"
  & $python -X utf8 -m experiments.release_qualification.conversation grade "$work/guided.jsonl" --guided
} finally {
  $env:PYTHONPATH = $savedPath
}
~~~

### 설치한 앱과 HTTPS 확인

일회용 로컬 테스트 DB를 지정한 상태에서 다음 두 경로를 따로 실행한다. 두 명령은 새 웹 계정과 프로젝트를 만들고 내려받은 SDK를 격리 설치한다. 기본 명령은 외부 모델이 필요 없다. 같은 시나리오에서 실제 로컬 모델과 현재 커밋의 Docker 이미지를 쓰려면 `--local --image`를 덧붙인다. Edge 및 Playwright가 있으면 `--browser .cache/qualification/views`로 세 화면 폭을 검사한다.

~~~powershell
& $python -X utf8 -m tests.acceptance.answer_units_https
& $python -X utf8 -m tests.acceptance.answer_units_https --display
~~~

첫 시나리오에서는 모델 지시를 변경해 조건 차이로 비교를 보류한다. `--display`에서는 모델 지시를 유지하고 단위를 지우던 앱의 표시 부분만 고친다. 매번 관측한 단위만 숫자와 띄어 표시해 정상 기능 확인 문구가 한 토큰으로 분리되도록 했다. 기존 표시 누락을 단위가 명시된 업무 오류의 해결로 바꾸지 않는지, 승인 기준과의 실제 차이·권한 결과·예전 기록이 유지되는지 확인한다.

### 두 모델과 세 SDK로 같은 대화 다시 읽기

[측정 범위와 결과](../../docs/implementation/PERFORMANCE_AND_REVIEW.md) · [집계](results/dialogue-results.json). 기존 Qwen3-8B와 [Qwen2.5-1.5B-Instruct Q4_K_M](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/blob/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf)을 사용했다. 각 GGUF의 SHA-256은 [모델 목록](dialogue.py)과 대조한다. 실행기가 서버가 실제로 읽은 파일까지 증명하지는 않는다. 앞의 llama-server 설정과 같이 18976에서 한 번에 모델 하나만 실행하고, 작은 모델은 별칭을 `redrag-qwen25`로 바꾼다. 앱 사본과 실행 환경은 위와 같다.

기록 경로는 무시되는 로컬 폴더로 지정한다. Qwen3의 Fresh 기록이 없으면 `conversation generate`로 생성한다. 각 모델의 서버가 준비된 상태에서 해당 블록만 실행한다. `guided`에서만 같은 `more` 질문과 원문을 두고 앱의 생성 지시를 교체한다. 모든 조건에서 답변은 편집하지 않는다.

~~~powershell
$work = ".cache/dialogue"
New-Item -ItemType Directory -Force $work | Out-Null
$env:PYTHONPATH = (Resolve-Path src).Path
& $apps -X utf8 -m experiments.release_qualification.conversation generate "$work/conversation.jsonl" --upstream $repos
foreach ($group in 'more','guided','support') {
  & $apps -X utf8 -m experiments.release_qualification.dialogue $group redrag-qwen3 "$work/dialogue-qwen3-$group.jsonl" --upstream $repos
  if ($LASTEXITCODE) { throw $group }
}

# Qwen2.5-1.5B
foreach ($group in 'fresh','more','guided','support') {
  & $apps -X utf8 -m experiments.release_qualification.dialogue $group redrag-qwen25 "$work/dialogue-qwen25-$group.jsonl" --upstream $repos
  if ($LASTEXITCODE) { throw $group }
}
~~~

이전 두 커밋의 SDK 소스와 현재 SDK를 같은 순서의 답변에 적용한다. 아래 예시는 `git archive`로 실험 코드와 분리한 SDK 사본을 만든다. 모델이 만든 원문과 개별 판정 파일은 Git에 넣지 않는다. `audit_results`는 저장된 집계의 일관성을 확인한다. 생성이나 원답 재채점은 수행하지 않는다.

~~~powershell
foreach ($tag in 'dd7ad06','e2740ce') {
  New-Item -ItemType Directory -Force "$work/$tag" | Out-Null
  git archive --format=tar --output="$work/$tag.tar" $tag src
  if ($LASTEXITCODE) { throw $tag }
  tar -xf "$work/$tag.tar" -C "$work/$tag"
  if ($LASTEXITCODE) { throw $tag }
}
foreach ($path in "$work/dd7ad06/src","$work/e2740ce/src","src") {
  $env:PYTHONPATH = (Resolve-Path $path).Path
  & $python -X utf8 -m experiments.release_qualification.dialogue_eval grade --cache $work --output $work
  if ($LASTEXITCODE) { throw $path }
}
& $python -X utf8 -m experiments.release_qualification.dialogue_eval pair --cache $work --output "$work/dialogue-results.json"
& $python -X utf8 -m experiments.release_qualification.alias_replay --cache $work --study "$work/dialogue-results.json"
& $python -X utf8 -m experiments.release_qualification.audit_results
~~~

`alias_replay`는 이용·대여 안내에서 한 항목에 조사 ‘의’를 추가한 표현을 명시적으로 허용한다. 기존 대조 결과를 유지하는지, 새로 대조한 항목명·수치·업무 결과가 별도의 판독과 같은지 확인한다. 답변을 본 뒤 수행한 추가 분석이어서 기존 집계는 덮어쓰지 않는다.

실제 웹에서 추가 조건 때문에 보류된 건과 보류 해소 뒤 남는 업무 기준 불일치를 확인할 때는 아래 합성 응답 시험을 쓴다. 원문이 HTML·JSON·JUnit에 섞이지 않는지, 이력에서 상세 화면으로 이동할 수 있는지도 검사한다.

~~~powershell
uv run --offline --no-sync --with playwright python -X utf8 -m tests.acceptance.answer_units_https --image --text --browser .cache/text-views
~~~
