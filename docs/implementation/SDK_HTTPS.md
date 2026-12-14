# Python SDK로 내 챗봇 연결하기

[전환 계획](SDK_ROADMAP.md) · [검증 기준](../VALIDATION_PLAN.md) · [외부 개발자 직접 사용 #10](https://github.com/yangyu0330/RedRAG/issues/10)

**웹사이트가 배포돼 있으면 개발자는 자신의 앱에 SDK만 설치한다.** 사이트를 직접 운영할 때 필요한 PostgreSQL, 웹 서버, 프록시는 앱의 설치 항목에 포함되지 않는다. 개발자 환경에서 사이트로 나가는 HTTPS 연결은 필요하다.

## 프로젝트 연결

1. RedRAG 사이트에 가입하고 복구 코드를 개인 암호 관리자에 보관한다. 챗봇 이름으로 프로젝트를 만든다.
2. **연결 파일 받기**를 누른다. 신뢰하는 사이트에서 받은 ZIP을 별도 폴더에 풀고 챗봇의 Python 3.12 가상환경을 활성화한다. ZIP에는 프로젝트 설정, 설치용 wheel, 연동 예시와 README가 있다.
3. 압축을 푼 폴더에서 사이트가 표시하는 `python -m pip install` 명령을 실행한다. 프로젝트에서 제공한 wheel 이름과 `[linked]` 옵션을 유지한다. 이어서 `python -m redrag.sdk connect --no-browser`를 실행한다.
4. 터미널의 사이트 주소와 연결 번호를 대조하고 5분 안에 웹에서 승인한다. 프로젝트마다 한 기기를 연결한다. 교체 시 **연결 관리**에서 기존 기기를 먼저 해제한다.
5. `redrag_integration.py`에서 현재 로그인 신분과 원본 목록, 기존 검색과 문서 선택, 실제 모델 요청과 최종 응답을 연결한다. `project.preview(**request)`가 알려 주는 누락 항목부터 채운다. 이 단계에서는 모델을 호출하지 않는다.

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

### 선택 사항 · 로컬에서 표현 바꾸기

기본 양식에는 AI나 API 키가 필요 없다. 개발자가 로컬 모델을 이미 쓰고 있다면 [Ollama의 로컬 전용 설정](https://docs.ollama.com/faq#how-do-i-disable-ollama-cloud-features)을 확인하고 직접 실행한 뒤 다음 호출을 선택할 수 있다. 이 예시는 `OLLAMA_NO_CLOUD=1`로 시작한 서버와 설치된 `qwen3:8b`를 가정한다. [Ollama 라이선스](https://github.com/ollama/ollama/blob/main/LICENSE)와 사용하는 [모델의 라이선스](https://ollama.com/library/qwen3:8b)도 확인한다. SDK가 모델을 설치하거나 클라우드 사용을 설정하지 않는다.

```python
from redrag.sdk import LocalError
from redrag.sdk.local_questions import local_paraphrases

if choices:
    try:
        options = (first, *local_paraphrases(first))
    except LocalError:
        options = (first,)
```

지정한 초안의 문장 한 개와 바꿔 쓰기 지시만 이 PC의 [Ollama 채팅 API](https://docs.ollama.com/api/chat)에 보낸다. 주소는 `127.0.0.1`이고 기본 포트는 11434다. 개발자가 실행한 서버와 모델이 실제로 로컬 전용인지 먼저 확인한다. [구조화 응답](https://docs.ollama.com/capabilities/structured-outputs)에서 중복·제목 누락·형식 오류를 걸러도 뜻이 달라질 수 있다. 실행 전에 사람이 검토한다. 모델 응답이 권한이나 정답을 결정하지 않는다.

2026-12-15에 [합성 예시](../../examples/python/ordinary_questions.py)의 ‘복지 규정’ 한 건으로 Ollama 0.40.18과 Qwen3 8B의 응답을 확인했다. CPU 4개를 할당한 개발 환경에서 초기 설정은 두 번 시간 초과됐다. 추론 스레드를 4개로 제한하고 응답 길이를 조정한 설정에서 약 60초 만에 두 문장을 받았다. 일반적인 품질이나 처리 속도를 평가한 실험은 아니다. `python examples/python/ordinary_questions.py`로 기본 질문을 확인하고, 로컬 전용 서버가 준비되면 `--local`을 붙여 확인한다.

## 요청에서 결과까지

- 지원하는 첫 경로는 Python 3.12, HTTPX 0.28.1의 비스트리밍 대화 요청 한 건이다. 등록한 원본 객체에서 문맥을 조립하고 전송한 system 문맥, user 질문, 읽은 응답을 연결한다. 검색 콜백만으로는 이 조건을 채울 수 없다.
- 준비 요청은 계정·조직 별칭, 문서 ID와 버전, 비교 조건을 확인한다. F1은 같은 질문에 대해 서로 다른 인증 신분 두 개, F2는 같은 문서의 두 버전과 전달만 허용할 버전이 필요하다. 정상 응답에 기대하는 표식은 허용된 한 버전에만 존재하고 질문에는 없어야 한다.
- 실제 앱의 반환 목록에서 허용을 추론하지 않는다. **문서 목록 양식 받기**로 계정별 CSV를 받고 별도 권한표에 따라 `allow`(전달과 AI 사용), `read`(전달만), `deny`(둘 다 금지)를 지정한다. 초안 저장 후 확인하고 기준을 확정한다.
- 기준을 확정한 뒤 앱에서 새 요청을 실행한다. 웹에서 정책, 빠진 근거, 정상 답변, 실제 사용 문서와 수정 방향을 확인한다. 비교가 가능한 기록을 직접 선택하고 앱을 수정한 뒤 새 빌드와 변경 유형을 지정한다. 같은 빌드는 반복으로 남는다.
- 연결 기기에서 `python -m redrag.sdk linked-report --project <프로젝트ID> --run <실행ID>`로 저장 결과를 받는다. `--format junit`과 `--require-comparison`을 지원한다. 위반은 종료 코드 1, 근거 또는 요구한 수정 비교가 부족하면 2, 지정한 조건을 충족하면 0이다.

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
