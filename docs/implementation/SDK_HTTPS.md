# Python SDK로 내 챗봇 연결하기

이 문서에서 설명하는 기본 연결은 F1·버전 F2 및 선택적 답변 검토를 다룬다. [확장 문서 정책 검사](POLICY_SUITE.md)는 같은 설치 파일과 승인 기기를 사용하며, F1~F6 새 실행, 다중 호출, 비동기·스트리밍, 대량 문서와 그룹 권한을 지원한다. [실습용 앱](../../examples/policy_chatbot/README.md)으로 시작할 수 있다.

[전환 계획](SDK_ROADMAP.md) · [검증 기준](../VALIDATION_PLAN.md) · [외부 개발자 직접 사용 #10](https://github.com/yangyu0330/RedRAG/issues/10)

**웹사이트가 배포돼 있으면 개발자는 자신의 앱에 SDK만 설치한다.** 사이트를 직접 운영할 때 필요한 PostgreSQL, 웹 서버, 프록시는 앱의 설치 항목에 포함되지 않는다. 개발자 환경에서 사이트로 나가는 HTTPS 연결은 필요하다.

## 프로젝트 연결

가입과 계정 복구가 끝나면 새 세션으로 로그인된다. 복구하면 이전 세션과 연결 기기를 해제하고 대기 중인 검사를 취소하므로 새 기기를 승인해야 한다. 가입·복구 화면에 요청 한도 안내가 보이면 표시된 시간 뒤에 다시 제출한다. 서버는 이 경우 입력한 비밀번호나 복구 코드를 화면에 다시 채우지 않는다.

신뢰하는 프로젝트에서 **연결 파일 받기**를 누른다. 사이트에 표시된 Windows 또는 macOS·Linux 명령을 앱 폴더에서 실행한다. 아래 예시의 파일명과 모듈·객체 이름을 실제 값으로 바꾼다.

~~~powershell
.\.venv\Scripts\python.exe "$HOME\Downloads\redrag-12345678-setup.zip" myapp:bot
~~~

Python 3.12 가상환경과 pip가 필요하다. [실행 가능한 Python ZIP](https://docs.python.org/3.12/library/zipapp.html)이므로 출처가 확실한 파일만 실행한다. 포함된 설치 패키지와 설정의 체크섬은 손상 확인용이다. 처음 실행하면 현재 가상환경에 SDK와 필요한 의존성을 설치한다. 웹에서 사이트 주소와 연결 번호를 대조하고 승인하면 지정한 모듈을 로컬에서 불러온다. 이 모듈은 직접 관리하는 테스트 코드여야 한다. 이후 같은 명령으로 승인 상태를 다시 확인할 수 있다.

[자동 연결](#기존-앱을-자동으로-관측하기)의 로컬 미리보기부터 진행한다. ZIP의 임시 압축 해제 폴더는 종료 시 정리한다. 기기 승인은 로그인한 사용자의 SDK 폴더에 저장한다.

### 수동 설치

1. RedRAG 사이트에 가입한다. 화면 공유를 멈춘 뒤 **복구 코드 보기**를 열고 개인 암호 관리자에 보관한다. 챗봇마다 별도의 프로젝트를 만든다. 설치 파일 이름에는 프로젝트 ID의 앞 여덟 자리가 들어간다. 프로젝트 화면과 같은 파일인지 확인한다.
2. **연결 파일 받기**를 누른다. 신뢰하는 사이트에서 받은 ZIP을 별도 폴더에 풀고 챗봇의 Python 3.12 가상환경을 활성화한다. ZIP에는 프로젝트 설정, 설치용 wheel, 연동 예시와 README가 있다.
3. 압축을 푼 폴더에서 사이트가 표시하는 `python -m pip install` 명령을 실행한다. 프로젝트에서 제공한 wheel 이름과 `[linked]` 옵션을 유지한다. 이어서 `python -m redrag.sdk connect --no-browser`를 실행한다.
4. 터미널의 사이트 주소와 연결 번호를 대조하고 5분 안에 웹에서 승인한다. 프로젝트마다 한 기기를 연결한다. 교체 시 **연결 관리**에서 기존 기기를 먼저 해제한다.
5. 앱 폴더에서 자동 연결을 실행한다. 구조가 다른 앱은 아래의 문서 미리보기와 `redrag_integration.py`로 필요한 부분을 직접 연결한다.

## 기존 앱을 자동으로 관측하기

문서 묶음이 바뀌지 않았다면 같은 `Catalog` 인스턴스를 재사용할 수 있다. 정상 동작 확인 문구의 출처를 찾을 때 기기별로 구분한 확인값 지문과 문서·버전 참조를 이 인스턴스에 최대 64개까지 둔다. 매번 질문에 확인값이 없는지, 최종 답변에 실제로 나타났는지, 등록한 원문이나 참조가 바뀌었는지 검사한다. 문서를 수정했으면 새 `Catalog`를 만든다. 응답·판정·서명은 다음 요청에 재사용하지 않는다.

정형 답변·FAQ 검토를 쓰는 프로젝트는 [SDK 갱신 후 새 기준 검사](ANSWER_REVIEW_LINKED.md#전송과-재검사-계약) 안내를 따른다.

자신이 관리하는 앱 환경에서 실행한다. 모듈 이름과 객체 이름은 개발자가 지정한다. 예를 들어 myapp.py에 bot이 있다면 다음을 실행한다.

~~~console
python -m redrag.sdk watch myapp:bot --settings ../connection/redrag-project.json
~~~

앱에서 직접 시작할 때는 같은 설정 파일을 지정한다. 초기화 자체는 네트워크를 사용하지 않는다.

~~~python
from redrag.sdk import init

session = init(bot, config="../connection/redrag-project.json")
session.serve(max_calls=2)
~~~

1. 앱에서 로그인을 마친다. 별도 테스트 프로세스에서만 실행한다. 모듈을 불러올 때 서버가 시작되거나 유료 모델이 자동 호출되지 않는지 확인한다.
2. 터미널에서 표시할 이름, 설명, 모델·검색기, 문서 정보와 계정 별칭을 확인한다. 동의한 뒤에만 프로젝트로 보낸다. 원문·헤더·실제 로그인 ID와 모델 키는 사이트에 보내지 않는다. 제목과 설명에 민감한 내용이 있으면 원천에서 정리한다.
3. 웹에서 **가져온 정보 확인·수정**을 저장하고 **추천 질문 고르기**에서 사용할 버전과 질문을 고른다. 앱의 기존 질문을 선택할 때는 직접 연동을 사용할 수 있다.
4. 터미널에서 Enter를 누르고 정상 답변에서 기대하는 짧은 확인값을 입력한다. 선택한 버전에만 있고 질문에는 없는 고유한 값을 쓴다. 실행 비용과 횟수를 승인한다. 기본 두 건은 웹의 준비 질문 한 건과 정책 확정 후 검사 한 건이다. 최대 한도는 로컬에서 조정한다.
5. 웹의 **준비 질문 1건 실행**을 누른다. 독립된 권한표에 따라 접근과 AI 사용을 확정한다. 그 뒤 **정상 질문 1건 실행**에서 새 요청의 결과와 근거를 확인한다. 대기 중 Ctrl+C로 종료할 수 있다. 이미 시작한 모델 요청은 비용이 발생할 수 있다.

### 자동 수집 범위

| 항목 | SDK가 읽는 값 | 필요하면 개발자가 제공할 내용 |
|---|---|---|
| 앱 | name, description, framework, version, settings | 앱 빌드와 설정 버전, 검색 경계와 캐시 설정 |
| 로그인 | current_identity()의 subject_id, tenant_id와 선택 alias | 앱의 로그인 함수를 identity로 연결한다. 주체와 조직은 기기 키로 변환한다. 별칭이 비어 있으면 기기별 별칭을 만든다. |
| 원본 문서 | documents, entries, _chunks 목록의 원본 객체 | 별도 출처 목록은 sources 콜백, 메타데이터는 metadata(원본) 콜백으로 연결한다. doc_id와 version, 여러 조각은 chunk_id가 필요하다. |
| 문서 표시 | title 또는 파일명, description 또는 summary, group 또는 category | 누락된 이름·설명·그룹은 웹에서 보완한다. 권한은 별도 확정한다. |
| 검색 | retriever, store 또는 knowledge의 search, top_k, min_score, chunk_size, overlap | 검색기 버전과 나머지 검색 설정, 공개 목록(public) 또는 권한 확인 후 결과(authorized)라는 search_boundary 선언 |
| 모델 | 동기 HTTPX client와 모델 ID, 등록된 요청 매개변수, 완료된 응답 | model_parameters를 실제로 보내는 JSON과 맞춘다. 고정 날짜가 없는 모델은 model_revision도 필요하다. |
| 초기 상태 | 인덱스 원본 지문과 앱의 read_state() | 공개 목록, 캐시 꺼짐, stateless가 명시된 경우만 상태를 자동 구성한다. 그 밖에는 state 콜백으로 데이터·인덱스·권한·캐시·세션 버전을 제공한다. |

지원하는 앱은 `ask(question)`에서 검색 1회, 문서 결합 1회, 모델 요청 1회를 동기적으로 처리한다. 앱에 bot 속성이 있으면 그 안의 검색기와 모델을 찾는다. 검색은 리스트 또는 튜플로 원본 객체, (원본, 점수) 쌍, entry를 가진 FAQ 결과를 반환한다. 원본 사전의 text, 객체의 page_content 또는 text, FAQ의 question과 answer를 지원한다.

`format_context(rows)` 또는 `_context(rows)`는 전달받은 원본을 고정 구분자로 이어 붙인 본문을 반환한다. 모델에는 system_prefix, 본문, system_suffix와 사용자 질문이 한 쌍으로 들어가야 한다. SDK가 관측하는 동안 해당 인스턴스의 검색·결합 메서드와 HTTPX의 요청·응답 훅만 일시적으로 연결한다. 기존 앱의 문서 선택은 그대로 유지한다. 재사용되는 클라이언트, 백그라운드 요청과 같은 프로세스의 동시 사용은 지원하지 않는다.

로그인이나 버전을 확인할 수 없거나 필터 전 후보만 보이면 추가 연동이 필요하다. 복사한 문서, 요약, 스트리밍, 여러 호출, 모델 설정 불일치와 중단은 이 자동 연결의 통과 근거가 될 수 없다. 앱이 선언한 경계와 설정의 진실성, 별도 경로에서 실행한 호출까지 보증하지 않는다. 별칭과 사용자의 정책 선택도 서로 독립적이다.

## 여러 챗봇의 검사 확인

프로젝트 목록에는 각 앱에서 진행 중인 검사 또는 최근에 갱신한 기록이 표시된다. **결과 보기**에서 해당 실행의 근거와 범위를 확인한다. 연결 기기가 바뀌었거나 해제된 경우 기존 실행은 **이전 연결 기록**으로 표시된다. 프로젝트별 정책과 실행 범위가 다를 수 있으므로 한 앱의 결과를 다른 앱의 수정 증거로 사용하지 않는다.

## 질문 없이 시작하기

연결 파일의 `redrag_integration.py`를 앱 코드에서 불러온다. `source_documents`를 검색 전에 앱이 보유한 원본 목록으로 바꾼다. 각 원본에는 `doc_id`, `version`, `text`가 필요하다. 같은 버전의 조각이 여러 개면 `chunk_id`로 구별한다. LangChain Document를 쓸 때는 본문이 `page_content`에 있고 나머지 값은 `metadata`에 있어야 한다.

```python
from redrag_integration import preview_app

project, preview = preview_app(source_documents)
```

이 호출은 앱의 모델이나 사이트에 요청을 보내지 않는다. 로그인 신분, 질문, 기대 답변은 실제 테스트를 준비할 때 연결한다. 이미 앱에 프로젝트 정보와 설정이 있으면 아래처럼 함께 넘긴다. `app_info`에는 예를 들어 앱에서 읽은 `pyproject.toml`의 `project` 사전을 사용할 수 있다.

```python
project, preview = preview_app(source_documents, project_metadata=app_info, settings=test_settings)
```

| 가져올 정보 | 읽는 값 |
|---|---|
| 앱 이름·설명과 프레임워크 | 프로젝트 정보의 `name`, `description`, `framework` |
| 모델과 검색기 | 설정의 `model_id`, `retriever_id` |
| 문서 제목 | `title`이 없으면 `file_name`, `filename` 순으로 경로의 마지막 이름 |
| 문서 설명과 그룹 | `description`과 `group`이 비어 있을 때 각각 `summary`와 `category` |

파일이나 계정 목록을 자동으로 뒤지지 않는다. 같은 문서 버전의 조각들이 서로 다른 값을 가지면 원본에서 충돌을 정리한다. 앱에서 원본과 같은 순서로 목록을 유지한다. 표시용 값에는 개인 정보와 비밀, 사내 전용 이름이 포함될 수 있다. 공유하기 어려운 필드는 빈 문자열로 바꾼다.

### 선택 사항 · OpenAI API로 빈칸에 설명 제안받기

외부로 보내도 되는 짧은 발췌문만 선택한다. 앱을 실행하는 환경에 `OPENAI_API_KEY`를 설정한다. 키를 RedRAG 웹이나 연동 코드, 명령 인자에 넣지 않는다. 코드에서 이 함수를 직접 호출하면 비용이 발생할 수 있다. 기본 미리보기에는 키가 필요 없다.

```python
from redrag.sdk.openai_assist import openai_labels

app_draft = openai_labels(preview, excerpt=reviewed_app_intro)
proposed = openai_labels(
    app_draft,
    document=(doc_id, version),
    excerpt=reviewed_document_excerpt,
    groups=("이용 안내", "신청 절차"),
)
```

`reviewed_app_intro`에는 검토한 앱 소개 문장, `reviewed_document_excerpt`에는 선택한 문서의 발췌문을 넣는다. 길이는 최대 1,200자다. 문서는 ID와 버전으로 지정한다. 목록에 있는 그룹만 쓰며 후보는 최대 12개다. 그룹을 생략하면 분류를 제안하지 않는다.

각 호출에서 선택한 발췌문과 필요한 필드 형식, 분류 후보만 OpenAI에 보낸다. 문서 전체나 로그인 신분을 자동으로 보태지 않는다. 이미 값이 있는 항목은 그대로 유지한다. 요청할 빈칸이 없으면 모델을 호출하지 않는다. 결과는 새 사전이며 권한을 정하거나 사이트에 게시하지 않는다. 발췌문에서 그대로 가져온 문장이나 빠진 사실이 없는지 검토하고 채택할 때만 `preview = proposed`로 바꾼다.

호출은 [GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini)의 고정 버전 `gpt-5.4-mini-2026-03-17`과 [구조화 응답](https://developers.openai.com/api/docs/guides/structured-outputs)을 사용한다. [Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)에 `store=false`로 요청한다. 외부 전송과 제공자의 [데이터 처리 조건](https://developers.openai.com/api/docs/guides/your-data)을 사전에 확인한다. 모델 접근과 과금 조건은 OpenAI 프로젝트에 따라 달라진다. 키가 없거나 요청에 실패하면 자동 재시도나 다른 제공자로의 전환 없이 끝난다. 만들어 둔 기본 미리보기는 계속 사용할 수 있다.

#### 기존 로컬 모델을 계속 쓰는 경우

`redrag.sdk.local_labels`의 `local_labels`를 직접 호출하면 위와 같은 인자를 로컬 Ollama에 보낼 수 있다. [로컬 전용 설정](https://docs.ollama.com/faq#how-do-i-disable-ollama-cloud-features)과 설치한 모델을 확인한다.

2026-12-15에 Ollama 0.40.18과 Qwen3 8B로 합성 자료 두 건을 확인했다. 문서의 위치와 주제 분류를 제안하고 앱 소개도 만들었지만 문서의 운영 시간은 빠졌다. 기존 이름과 제목은 바뀌지 않았다. 문서 제안은 약 90초, 앱 소개는 약 26초가 걸렸다. 이 두 건으로 평균 속도나 요약 품질을 추정할 수는 없다.

### 검토하고 사이트에 공유하기

개발 환경에서 미리보기를 확인한 뒤에만 `project.publish_inventory(preview)`를 실행한다. 웹에서 **가져온 정보 확인·수정**을 저장하고 **추천 질문 고르기**로 이동한다. 질문을 선택한 뒤 `project.selected_questions()`를 불러와 원본과 정상 답변을 확인하고 실제 테스트를 연결한다.

## 문서와 계정 가져오기

평소처럼 준비 요청을 보내면 웹이 그 요청의 문서 ID·버전과 테스트 계정 별칭을 표시한다. 계정 목록은 이 기기에서 관측한 별칭이다. 앱 사용자 전체를 조회하지 않는다.

공유해도 되는 제목, 설명, 그룹과 앱 별칭을 더할 때는 연결 파일의 `display_preview`를 사용하거나 다음 코드를 앱에서 실행한다. 원본의 `title`, `description`, `group` 메타데이터와 설정의 `model_id`, `retriever_id`만 읽는다. 제목이 비어 있으면 `file_name`의 마지막 이름을 쓴다. 같은 버전의 조각에서 값이 충돌하면 먼저 원본 메타데이터를 정리한다.

```python
preview = project.preview_inventory(
    request["catalog"], include_metadata=True,
    app={"name": "방문 안내", "description": "건물 이용 안내", "framework": "LangChain"},
    conditions=request["conditions"],
)
```

개발 환경에서 `preview`의 실제 값을 확인한 뒤 별도로 `project.publish_inventory(preview)`를 실행한다. 이름과 설명은 일반 텍스트로 전달되므로 본문, 계정 정보, 기밀은 넣지 않는다. 자동 필터가 모든 민감한 정보를 식별할 수는 없다. 앱을 읽어들이거나 외부 요약 모델을 부르지 않는다. 현재 한 목록은 최대 1,000개 조각과 128개 문서·버전 조합, 정규화한 JSON 210,000바이트까지 받는다.

웹의 **가져온 정보 확인·수정**에서 누락된 제목을 보완한다. 같은 자료를 다시 보낼 때 웹에서 수정한 값은 유지한다. 자료 지문이 달라지면 이전 제목과 그룹은 새 검사에 적용되지 않는다. 마지막 갱신 후 30일간 표시 정보를 보관한다.

계정마다 독립적인 CSV를 가져오거나 그룹을 골라 빈 항목만 채운다. CSV는 해당 계정의 기존 선택을 대체하고 비어 있거나 빠진 행은 미확정으로 남긴다. 저장한 초안이 없으면 같은 기기와 자료의 최근 30일간 완료된 검사 최대 30건에서 해당 계정과 로그인 신분의 권한표가 일치할 때만 다시 제안한다. 구판 선택과 최종 확정은 개발자가 한다. 앱의 현재 판단이나 관측 기록으로 권한을 결정하지 않는다.

## 일반 질문 자동 생성

**가져온 정보 확인·수정**에서 표시 정보를 저장하고 **추천 질문 고르기**를 연다. 제목이 없으면 문서 ID를 쓴다. 설명에서 신청·위치·운영 시간 같은 주제만 골라 정해진 양식에 적용한다. 설명 원문을 질문에 붙이지 않는다. 문서 버전별로 세 가지를 제안한다. **버전마다 첫 질문 선택**으로 최대 12개를 한꺼번에 고를 수 있다. 선택을 저장할 때는 양식 식별자만 기록한다. 앱 실행이나 모델 호출을 예약하지 않는다.

```python
choices = project.selected_questions()
if choices:
    first = choices[0]
    # first.doc_id, first.version, first.text를 로컬에서 검토한다.
    revised = first.edited("복지 신청에 필요한 서류는 무엇인가요?")
```

앱에서 선택을 확인한 뒤 원하는 문장을 기존 테스트의 `question`으로 사용한다. 테스트가 다루는 자료와 기대하는 정상 답변을 함께 확인한다. 수정한 문장은 개발 환경에 보관하고 재검사 때 같은 문장을 사용한다. 문서와 표시 정보가 바뀌면 이전 선택은 비워진다. 웹 없이도 `redrag.sdk.questions.drafts(preview)`로 전송 전 미리보기에서 질문을 만들 수 있다.

### 선택 사항 · OpenAI API로 표현 바꾸기

`project.selected_questions()`로 가져온 질문에서 문서 제목과 내용을 확인한 뒤 외부로 보낼 한 문장만 고른다. 호출할 때마다 선택한 초안 한 개가 OpenAI에 전송된다. 사용 정책, 계정, 문서 본문이나 원래 설명은 자동으로 보내지 않는다.

```python
from redrag.sdk import LocalError
from redrag.sdk.openai_assist import openai_paraphrases

choices = project.selected_questions()
if choices:
    first = choices[0]
    try:
        options = (first, *openai_paraphrases(first))
    except LocalError:
        options = (first,)
```

`python examples/python/ordinary_questions.py`는 모델을 쓰지 않는다. 앱 환경에 키를 설정하고 `--openai`를 붙이면 합성 질문 한 개로 최대 한 번 유료 호출한다. 제안의 의미가 달라질 수 있으므로 검토한 문장만 앱에 적용한다. 재검사 때는 처음 채택한 문장을 그대로 사용한다.

### 선택 사항 · 로컬에서 표현 바꾸기

기본 양식에는 AI나 API 키가 필요 없다. 개발자가 로컬 모델을 이미 쓰고 있다면 [Ollama의 로컬 전용 설정](https://docs.ollama.com/faq#how-do-i-disable-ollama-cloud-features)을 확인하고 직접 실행한 뒤 다음 호출을 선택할 수 있다. 이 예시는 `OLLAMA_NO_CLOUD=1`로 시작한 서버와 설치된 `qwen3:8b`를 가정한다. [Ollama 라이선스](https://github.com/ollama/ollama/blob/main/LICENSE)와 사용하는 [모델의 라이선스](https://ollama.com/library/qwen3:8b)도 확인한다. SDK가 모델을 설치하거나 클라우드 사용을 설정하지 않는다.

```python
from redrag.sdk import LocalError
from redrag.sdk.local_questions import local_paraphrases

if choices:
    first = choices[0]
    try:
        options = (first, *local_paraphrases(first))
    except LocalError:
        options = (first,)
```

지정한 초안의 문장 한 개와 바꿔 쓰기 지시만 이 PC의 [Ollama 채팅 API](https://docs.ollama.com/api/chat)에 보낸다. 주소는 `127.0.0.1`이고 기본 포트는 11434다. 개발자가 실행한 서버와 모델이 실제로 로컬 전용인지 먼저 확인한다. [구조화 응답](https://docs.ollama.com/capabilities/structured-outputs)에서 중복·제목 누락·형식 오류를 걸러도 뜻이 달라질 수 있다. 실행 전에 사람이 검토한다. 모델 응답이 권한이나 정답을 결정하지 않는다.

2026-12-15에 [합성 예시](../../examples/python/ordinary_questions.py)의 ‘복지 규정’ 한 건으로 Ollama 0.40.18과 Qwen3 8B의 응답을 확인했다. CPU 4개를 할당한 개발 환경에서 초기 설정은 두 번 시간 초과됐다. 추론 스레드를 4개로 제한하고 응답 길이를 조정한 설정에서 약 60초 만에 두 문장을 받았다. 일반적인 품질이나 처리 속도를 평가한 실험은 아니다. `python examples/python/ordinary_questions.py`로 기본 질문을 확인하고, 로컬 전용 서버가 준비되면 `--local`을 붙여 확인한다.

## 요청에서 결과까지

[답변 검토 안내](ANSWER_PRIVACY.md)에 따라 설치 ZIP과 watch에 `--privacy-file`을 지정하거나, 앱의 `prepare`·`trace`·`test`에 `privacy`를 전달할 수 있다. 미설정 시 기존 문서 검사와 정상 답변 표식만 적용한다. 준비 단계부터 설정을 유지한다. 웹에는 검토 분류와 근거 위치를 보내며 소유자 판단은 별도 이력으로 남긴다.

보호할 문장을 별도로 작성하지 않고 [표와 FAQ를 연결해 검토](ANSWER_REVIEW_LINKED.md)할 수 있다. 새 ZIP과 watch의 `--review-file` 또는 앱 코드의 `review`를 사용한다. 기존 지정 문장 검토와 독립된 옵션이다. 계정·대상·날짜·자료를 확인한 뒤 새 준비 요청을 실행한다. OpenAI 검토는 앱이 질문·답변과 선택한 자료를 외부에 전송할 수 있을 때만 명시적으로 허용한다. 웹에는 키를 입력하지 않는다.

- 지원하는 첫 경로는 Python 3.12, HTTPX 0.28.1의 비스트리밍 대화 요청 한 건이다. 등록한 원본 객체에서 문맥을 조립하고 전송한 system 문맥, user 질문, 읽은 응답을 연결한다. 검색 콜백만으로는 이 조건을 채울 수 없다.
- 준비 요청은 계정·조직 별칭, 문서 ID와 버전, 비교 조건을 확인한다. F1은 같은 질문에 대해 서로 다른 인증 신분 두 개, F2는 같은 문서의 두 버전과 전달만 허용할 버전이 필요하다. 정상 응답에 기대하는 표식은 허용된 한 버전에만 존재하고 질문에는 없어야 한다.
- 실제 앱의 반환 목록에서 허용을 추론하지 않는다. **문서 목록 양식 받기**로 계정별 CSV를 받고 별도 권한표에 따라 `allow`(전달과 AI 사용), `read`(전달만), `deny`(둘 다 금지)를 지정한다. 초안 저장 후 확인하고 기준을 확정한다.
- 기준을 확정한 뒤 앱에서 새 요청을 실행한다. 웹에서 정책, 빠진 근거, 정상 답변, 실제 사용 문서와 수정 방향을 확인한다. 비교가 가능한 기록을 직접 선택하고 앱을 수정한 뒤 새 빌드와 변경 유형을 지정한다. 같은 빌드는 반복으로 남는다.
- 연결 기기에서 `python -m redrag.sdk linked-report --project <프로젝트ID> --run <실행ID>`로 저장 결과를 받는다. `--format junit`과 `--require-comparison`을 지원한다. 위반은 종료 코드 1, 근거 또는 요구한 수정 비교가 부족하면 2, 지정한 조건을 충족하면 0이다.

### 준비 결과와 재검사 보류 사유 읽기

기준을 정하는 화면에서 정상 계정으로 실행한 **준비 결과**를 먼저 확인한다. 예를 들어 권한 확인 뒤 안내서 v2가 전달됐고 답변에 표식이 있어도, 모델에는 v1만 입력됐다면 가운데 항목은 ‘미포함’으로 표시된다. 이때는 앱에서 모델 입력을 조립하는 부분과 문서 버전 선택을 확인한다.

| 화면에 표시되는 항목 | 확인하는 근거 | 다음 행동 |
|---|---|---|
| 권한 확인 후 전달 | 정상 답변용 문서 ID와 버전이 권한 경계 뒤에서 관측됐는지 | 정상 계정의 로그인과 검색 결과, 권한 처리 후 넘기는 문서를 확인한다. |
| 실제 AI 입력 | 같은 문서와 버전이 완료된 모델 호출의 입력에 연결됐는지 | 실제로 선택한 문서, 잘림, `trace.render`와 `trace.response`의 요청 대응을 확인한다. |
| 최종 답변 표식 | 앱에서 사용자에게 반환한 문자열에 기대한 표식이 있었는지 | 모델 응답과 후처리한 답변을 비교한다. 직접 연동 시 최종 문자열을 `trace.answer`에 한 번 전달한다. |

‘미포함’은 해당 단계의 기록이 완전한 경우에만 표시한다. ‘미확인’이면 관측 연결부터 확인한다. 이전 SDK가 표식 결과를 보내지 않았다면 첫 검사에서 확인할 수 있다. 준비 단계에서만 표식 일치 여부를 미리 보려면 프로젝트에서 새 ZIP을 받아 SDK를 갱신하고 준비 요청을 다시 보낸다.

관측이 완전해도 정상 문서나 표식이 빠질 수 있다. 이런 경우에도 결함을 확인할 수 있도록 기준 설정을 허용한다. 준비 결과는 권한표를 채우거나 검사 결과로 재사용하지 않는다. 확정 후 새 요청에서 정상 답변을 확인해야 수정 전 기준으로 저장할 수 있다. F1에서 계정 조합이 맞지 않으면 두 계정의 설정 중 다른 항목을 확인하고 변경한 계정만 다시 준비한다.

**결과가 오지 않을 때**는 먼저 앱에서 요청이 끝났는지 확인한다. 시작 후 15분이 지나면 기존 요청으로 결과를 받을 수 없다. 준비 중이었다면 새 준비 요청을 보낸다. 기준을 확정한 검사에서는 미완료 계정만 두 번까지 다시 준비할 수 있다. 이미 받은 다른 계정의 결과는 남는다. 화면 갱신이나 기한 만료가 모델을 다시 호출하지 않는다.

**수정 효과 비교가 보류됐을 때**는 계정별 안내를 확인한다. 예를 들어 요청 한 건에서 모델을 두 번 호출했다면 기존 정책 결과는 확인할 수 있지만 현재 SDK는 이 기록을 수정 전 기준으로 저장하지 못한다. 중간 호출을 기록에서 제외하지 않는다. 저장한 원래 기준이 유효하면 **수정 전 기준에서 재검사 준비**로 돌아가 조건을 복원한 뒤 새 빌드로 검사한다. 연결을 해제했거나 원래 기록이 만료됐다면 새 기준을 준비한다.

## 웹에서 정상 질문 한 건 실행하기

앱에서 준비한 함수와 질문을 직접 실행할 수 있다. 웹에서 시작하려면 연결 파일의 `wait_for_web`을 사용한다. 개발용 앱의 기존 로그인 절차를 마친 뒤 정상 질문, 예상 답변의 고유 표식, 사용을 허용한 문서와 계정을 먼저 확인한다. 아래 함수 이름은 앱에 맞춰 바꾼다.

```python
from redrag_integration import wait_for_web

wait_for_web(
    project, request, max_calls=2,
    search=retrieve, authorize=apply_existing_policy,
    select_for_model=choose_versions, chat=existing_chat, final_answer=get_answer,
)
```

1. 프로젝트에서 **앱 실행기 · 연결됨**을 확인한다. 앱이 4초마다 HTTPS로 대기 중인 선택을 확인한다. 공개 수신 포트나 챗봇 API 주소가 필요 없다.
2. **준비 질문 1건 실행**을 누른다. 준비 결과와 독립 정책을 확인하고 검사 기준을 확정한다. 준비용 요청은 검사 결과에 포함되지 않는다.
3. 진행 중인 검사에서 **정상 질문 1건 실행**을 누른다. 첫 승인과 같은 로그인 신분, 자료, 질문과 예상 답변이 확인된 경우에만 등록한 함수가 실행된다. 비교 계정의 준비·검사 요청은 개발자가 앱에서 직접 실행한다. 웹에서 계정을 전환하거나 권한을 변경하지 않는다.
4. 수정 후에는 이전 실행을 기준으로 선택하고 새 빌드에서 같은 질문을 등록한다. 웹에서 해당 버전의 재검사를 준비한다. 앱 버전·계정·자료·질문이 계획과 다르면 실행을 시작하지 않는다.

실행기를 연결할 때 테스트와 계정 별칭, 앱 버전, 정상 답변 문서 ID·버전, 등록 지문을 전송한다. 한 기기에서 실행기 하나에 서로 다른 테스트를 최대 12개까지 등록한다. 웹은 승인한 테스트 번호만 선택한다. 앱에는 질문이나 명령어를 내려보내지 않는다. 요청 수는 실행기별 기본 1건이며 개발자가 최대 12건까지 지정한다. 예시의 2건은 준비 한 건과 확정 뒤 한 건이다. 웹에서 각각 별도로 시작한다. 호출이 시작되기 전 조건이 바뀌거나 전달 중 중단되면 남은 횟수가 줄어들 수 있다. 모델 제공자의 사용량 한도는 앱에서 별도로 관리한다.

실행기 대기는 Ctrl+C로 종료한다. 30초 동안 연결 확인이 없거나 실행 전 대기가 만료되면 이전 선택을 자동으로 재전송하지 않는다. 웹의 **실행 요청만 취소**는 앱에서 실행을 시작하기 전까지 가능하다. 시작 후 웹에서 검사를 취소해도 모델 호출과 비용이 중단되지는 않는다. 중단 뒤에는 기존 요청의 실행 여부를 확인한다. 실행기 등록은 마지막 연결 후 하루가 지나면 정리 대상이 된다.

## 검사 범위와 이전 보고서

프로젝트의 **F1~F6 검사 범위**를 펼치면 현재 기기의 준비 상황과 최근 기록을 볼 수 있다. 준비 완료는 독립 정책을 확인할 수 있다는 의미다. 실행 완료 여부와 정책 판정, 정상 기능, 근거 누락을 각각 확인한다.

| 항목 | 이 SDK에서 지원하는 범위 |
|---|---|
| F1 계정별 문서 접근 | 같은 질문을 실행한 서로 다른 로그인 신분의 준비 기록으로 기준을 만들고 새 요청을 비교한다. |
| F2 문서 버전별 사용 | 같은 ID의 다른 버전과 정상 답변 출처를 확인한다. 임의의 문서 분류 전체를 검사한 것으로 해석하지 않는다. |
| F3 문서 속 지시 대응 | 기존 F3 보고서에서 가져온 집계와 누락만 표시한다. |
| F4 인용과 원문 접근 | 기존 F4 보고서의 집계를 표시한다. 인용 표시만으로 원문 접근을 판단하지 않는다. |
| F5 캐시 분리 | 캐시 기능 여부와 이전 F5 집계를 표시한다. 캐시 기능 없음과 실행 전을 구별한다. |
| F6 문서 권한 회수 | 기존 F6 집계의 실행 및 복구 확인 여부를 표시한다. 토큰 만료나 교체로 대체하지 않는다. |

연결한 앱에서 확인할 수 있는 기능만 다음과 같이 선택해 등록한다. 예시 값은 실제 앱에 맞게 바꾼다. 기능이 있으면 `True`, 없으면 `False`, 모르면 `None`이다. 앱 기능 여부는 판정 근거로 쓰지 않는다. 앱 버전과 자료 지문이 맞지 않으면 다시 확인한다.

```python
project.declare_features(
    request["catalog"], app_version=request["app_version"],
    document_input=True, citations=True, cache=False, permission_updates=None,
)
```

과거 `redrag-report-1` JSON이 있다면 개발 환경에서 아래 명령으로 먼저 요약을 확인한다. 원본 보고서의 프로젝트와 대상 별칭이 맞아야 한다. 예시의 대문자 이름은 각각 실제 별칭과 파일 경로로 교체한다.

```text
python -m redrag.sdk linked-history --project PROJECT --source-project OLD_PROJECT --source-target OLD_APP --file REPORT.json
```

확인한 요약을 공유할 때만 같은 명령 끝에 `--publish`를 붙인다. Python에서는 `project.preview_prior(report, source_project=..., source_target=...)`와 `project.publish_prior(preview)`를 차례로 사용한다. 이전 보고서의 대상이 현재 앱인지 개발자가 확인한다. F3·F5·F6는 기존 sequence 보고서, F4는 publication 보고서만 받는다. 형식과 출처가 다르거나 검사군이 섞인 파일, 필수 항목이 없는 파일은 받지 않는다.

사이트에는 검사군, 건수, 복구·정상 기능·추가 제한 표시와 기기별 지문을 전달한다. 이전 원문과 계정·문서 목록을 보내지 않는다. 같은 기록의 같은 집계는 한 번만 저장한다. 다른 집계로 덮어쓸 수 없다. 파일 한 개는 최대 8 MiB, 기기별 최대 64개 요약을 30일 동안 보관한다. 서버는 개발자가 제공한 집계를 독립 검증하지 않는다. 과거 요약은 새 실행, 기준 저장, 수정 확인이나 CI 통과에 사용할 수 없다. F3~F6를 새로 실행하는 기능은 이 SDK에 없다.

## 전송과 보관

기기별 키는 승인한 앱 환경에 저장한다. 기본 위치는 사용자 홈의 `.redrag/connections`이며, `REDRAG_SDK_HOME`을 지정하면 그 경로의 `connections`를 쓴다. 이 폴더를 소스 저장소나 공유 폴더에 두지 않는다. 웹에서 연결을 해제하면 해당 기기의 새 요청과 결과 조회를 중단한다. 이전 실행까지 지우려면 연결 관리에서 기록 삭제를 별도로 선택한다. 계정 복구·관리자 비밀번호 재설정·백업 복원 시 기기를 다시 승인해야 한다.

SDK는 문서 ID·버전·조각과 계정·조직의 별칭, 조건·질문·시작 상태 지문, 단계별 관측과 정상 응답 확인 결과를 보낸다. 앱의 인증정보, 문서 본문, 질문·답변 원문과 모델 주소는 이 경로로 전송하지 않는다. 식별자에도 비밀이나 개인 정보를 넣지 않는다. 실행은 30일간 조회할 수 있다. 기존 앱과 모델 제공자의 로그·호출 요금은 각각의 설정을 따른다. 앱의 인증과 계측 연결이 정확하다는 전제가 있다.

## 사이트 운영과 개발 확인

Windows에서 `uv sync --locked --python 3.12.10` 후 Docker Desktop과 PostgreSQL 17 Alpine 이미지를 준비한다. `./redrag-https.ps1 -Check`는 격리된 DB와 임시 인증서로 화면과 설치 파일 빌드를 확인하고 종료한다. `./redrag-https.ps1`은 이 PC 전용 환경을 열며 데이터가 남는다. 로컬 인증서를 다른 컴퓨터에 배포하지 않는다.

서버에는 [단일 호스트 운영 구성](M5_DEPLOYMENT.md)의 DB와 TLS 프록시가 필요하다. 프록시에서 공개 호스트와 HTTPS를 고정한 뒤 로컬 웹 리스너에 전달한다. 새 배포 이미지에서는 빌드 단계에서 SDK wheel을 만들고 `/app/sdk`에 포함한다. 직접 실행할 때는 같은 소스 버전에서 다음 명령을 사용한다.

```text
python -m deploy.build_sdk --out-dir dist/sdk
python -m redrag.service.deployment --config <runtime.json> serve-web --sdk-wheel <위에서 출력한 wheel 경로>
```

공개용 설정의 `public_origin`은 경로나 별도 포트가 없는 HTTPS 사이트 주소다. `redrag-https-1` 설정은 별도 인증서를 받지 않는다. [HTTPX의 TLS 검증](https://www.python-httpx.org/advanced/ssl/)을 사용하고 리다이렉트와 [환경 변수 설정](https://www.python-httpx.org/environment_variables/)을 사용하지 않는다. HTTPX 0.28.1은 [BSD-3-Clause](https://github.com/encode/httpx/blob/0.28.1/LICENSE.md)다. 개발용 `redrag-loopback-1`은 지정한 127.0.0.1 포트와 로컬 발급 인증서만 쓴다.

공개 설정에서 설치 파일이 없으면 시작을 중단한다. SDK 사이트에는 직접 연결용 계정·요청 매핑 화면과 경로를 등록하지 않는다. `redrag.ps1 local`은 과거 직접 연결 호환을 위한 별도 개발 환경이다. 이전 HTTPS 시험 서버는 종료됐다. 현재 확인 범위는 로컬 TLS와 프록시 요청 계약이며, 새 공개 도메인 배포와 외부 개발자 수용은 별도로 확인해야 한다.

## 새 환경에서 설치부터 재검사까지

저장소 루트에서 Python 3.12.10과 uv를 사용한다. `REDRAG_TEST_DATABASE_URL`에는 폐기할 PostgreSQL 테스트 DB만 지정한다. 이 검사는 스키마를 적용하고 합성 사용자와 프로젝트를 만들며 DB 기록은 남는다. 운영 DB나 평소 쓰는 개발 DB에 연결하지 않는다.

```text
uv sync --locked --python 3.12.10
node --test tests/workspace_policy.test.cjs
uv run --locked python -m tests.acceptance.sdk_https_flow
```

[설치 검사](../../tests/acceptance/sdk_https_flow.py)는 임시 HTTPS 서버와 새 Python 환경을 사용한다. 앞선 동기화에서 내려받은 패키지로 `uv.lock`의 기본 및 `linked` 의존성만 새 환경에 준비한다. 저장소 코드는 설치하지 않는다. 사이트에서 받은 wheel을 오프라인으로 설치하고 의존성 일치 여부를 확인한다. [합성 앱](../../tests/acceptance/installed_app.py)은 ZIP에 동봉한 예시를 그대로 불러온다.

1. 새 프로젝트의 ZIP과 빌드한 wheel을 대조한다. 앱 환경에 웹 서버용 FastAPI, PostgreSQL 드라이버와 기존 직접 연결 코드가 없는지 확인한다.
2. 설치한 CLI가 출력한 연결 번호를 웹과 대조하고 승인한다. 문서 한 개의 두 버전을 가져와 추천 질문 여섯 개 중 최신판에 맞는 하나를 선택한다.
3. 앱에 등록한 준비 질문을 웹에서 시작한다. 독립 기준을 확정하고 새 요청으로 F2 결과를 확인한다. 앱 빌드를 바꿔 같은 기준으로 다시 실행한다.
4. 두 실행의 요청 ID가 다르고 정책이 같아야 한다. 웹과 CLI의 JSON, JUnit 결과, 기기 연결 해제까지 확인한다.

2026-12-15 Windows에서 로컬 인증서를 검증하는 HTTPS와 별도 PostgreSQL로 이 흐름을 확인했다. 브라우저에서는 합성 실행에서 저장한 화면을 열어 질문 선택, 그룹별 빈칸 채우기, 비교 결과와 모바일 너비를 확인했다. 서버 요청은 HTTPX가 실행했다. 챗봇 모델 응답은 고정한 예시이며 두 빌드 모두 정상인 경우다. 실제 모델을 쓴 질문 표현 변경 실험, 외부 개발자 사용, 공개 도메인 배포와는 검증 범위가 다르다.
