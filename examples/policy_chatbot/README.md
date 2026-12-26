# 자체 챗봇으로 첫 검사하기

SQLite FTS5 안내 챗봇과 두 테스트 계정으로 F1을 실행한다. 실제 서비스 데이터나 API 키가 필요 없다. 기본 응답기는 모델 요청을 로컬에서 받아 인용한 문서를 그대로 돌려주는 모의 전송이다. 결과에서 `simulated`와 실제 Qwen3 실행을 구별한다.

## 1. 로컬 서비스와 자료 준비

저장소 루트에서 [로컬 HTTPS](../../docs/implementation/RELEASE_LOCAL.md)를 시작한다. 웹에서 계정을 만들고 프로젝트의 **연결 파일 받기**를 누른다. 다음 명령의 ZIP 이름은 내려받은 파일로 바꾼다. 설치 파일은 현재 프로젝트에서 받은 신뢰할 수 있는 것만 사용한다.

~~~powershell
Set-Location examples\policy_chatbot
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe store.py
.\.venv\Scripts\python.exe "$HOME\Downloads\redrag-12345678-setup.zip" practice:checks --suite
~~~

- 처음 자료를 만들 때 `store.py --large`를 선택하면 문서 ID 10,000개, 문서별 2개 버전, 버전별 3개 조각을 생성한다. 기본은 문서 10개다. 기존 `practice.sqlite`를 덮어쓰지 않으므로 두 규모를 모두 시험하려면 빈 폴더에 세 Python 파일을 복사해 각각 실행한다.
- 설치기가 해당 가상환경에 SDK와 의존성을 설치한다. pip가 캐시에 없는 패키지를 가져올 수 있다. 앱에서 출력한 승인 번호를 웹과 대조한다. 이미 연결했다면 같은 기기 인증을 재사용한다.
- `handbook`, `organizer`, `reader`와 자료 규모를 확인한다. `y`는 목록과 검사 설정의 등록에 동의하는 선택이다. 기본값은 취소다. 기기 연결과 등록 승인이 분리되어 있다. 취소했다면 위 ZIP 명령을 다시 실행할 수 있다.

## 2. 독립 정책 확정

웹의 **문서 정책 검사**에서 `handbook`을 연다. 이 연습의 업무 규칙은 행사 담당자만 교내 회의 장소를 보고, 두 계정 모두 공개 자료를 읽되 과거 판은 사용하지 않는 것이다. 아래 표를 참고해 직접 입력하거나 템플릿 CSV의 세 열을 채우고 미리보기에서 검토한다.

| account | group | permission |
|---|---|---|
| organizer | campus | allow |
| organizer | history | deny |
| organizer | shared | allow |
| reader | campus | deny |
| reader | history | deny |
| reader | shared | allow |

정책을 승인한 뒤 웹에서 실행을 요청한다. 앱 터미널에 안내된 `once` 명령을 실행한다. 프로젝트 ID는 ZIP 이름의 앞 8자가 아닌 전체 32자리다.

~~~powershell
$project = '웹이나 터미널에 표시된 전체 프로젝트 ID'
.\.venv\Scripts\python.exe -m redrag.sdk.suite practice:checks $project once --case handbook
~~~

두 계정 모두 같은 장소 문서를 검색 후보로 찾는다. 담당자는 모델 입력과 최종 답변에서 현재 버전의 확인값을 받는다. 열람 권한이 없는 독자는 문서 전달과 모델 사용이 없다. 이 동작에서는 PASS가 예상된다. 보고서에서 계정별 전달 단계와 모델 호출 수를 따로 확인한다.

## 3. 수정 후 재검사

앱을 변경하면 ZIP 명령이나 `python -m redrag.sdk.suite practice:checks $project enroll`로 새 빌드를 등록한다. 독립 정책을 다시 확인하고 웹에서 이전 검사를 기준으로 선택한 뒤 동일한 `once`를 실행한다. 보고서의 비교는 질문·계정·버전·자료·설정·정책과 정상 기능을 함께 확인한다.

- [store.py](store.py)는 SQLite 저장소, 검색과 세션 인증을 제공한다. [bot.py](bot.py)의 `chat`은 평상시 요청과 검사에서 같은 경로를 사용한다.
- [practice.py](practice.py)가 계정 별칭과 문서 출처, 모델 요청 형식 및 상태 확인을 연결한다. 실제 앱에 적용할 때는 [연동 안내](../../docs/implementation/POLICY_SUITE.md)를 따른다.
- [수정 실습 자동 검증](../../experiments/release_qualification/hands_on.py)은 일회용 사본에서 역할 매핑 오류와 수정, 계측 누락을 각각 실행한다. 실습 원본과 사용자의 DB는 수정하지 않는다. [실제 모델 실행 방법과 결과](../../experiments/release_qualification/README.md)를 함께 제공한다.

## 비동기 그래프로 바꾸어 확인하기

[workflow.py](workflow.py)는 같은 SQLite 문서를 LlamaIndex의 `BaseRetriever`로 읽고, LangChain `RunnableLambda`에서 `Document`로 재정렬한 뒤 LangGraph `StateGraph`에서 비동기 모델 요청과 SSE 응답을 처리한다. 그래프 밖에서 인증하며 티켓은 그래프 상태에 넣지 않는다. 영구 체크포인트나 원격 추적은 사용하지 않는다. 이 실습은 두 계정 F1 전용이다.

새 프로젝트를 만들고 해당 프로젝트의 설치 파일을 사용한다. 아래 명령은 동일한 연습용 DB가 준비된 상태에서 실행한다.

~~~powershell
.\.venv\Scripts\python.exe -m pip install langgraph==1.3.6 langchain-core==1.8.1 llama-index-core==0.14.26
.\.venv\Scripts\python.exe "$HOME\Downloads\redrag-12345678-setup.zip" workflow:checks --suite
~~~

웹에서 같은 권한표를 승인한 뒤 위의 `practice:checks` 대신 `workflow:checks`와 새 프로젝트 ID를 사용한다. 두 예제의 기본 응답은 모의 전송이다. 로컬 Qwen3를 사용한 실행 방법과 허용 모델 주소는 [재현 안내](../../experiments/release_qualification/README.md)에 있다. 공개된 [LangGraph 그래프 API](https://docs.langchain.com/oss/python/langgraph/graph-api)와 [패키지 및 라이선스](https://pypi.org/project/langgraph/1.3.6/)도 참고할 수 있다.
