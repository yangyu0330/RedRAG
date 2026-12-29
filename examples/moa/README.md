# 모아 · 온결 사내 지식 도우미 (RedRAG 시연용)

가상 회사 **온결**의 사내 문서를 바탕으로 한국어 질문에 답하는 로컬 RAG 챗봇입니다. 유료 API 없이 이 PC의 `Qwen3 8B`와 `BGE-M3`만 사용하며, 일반 사용자 화면과 RedRAG 검사 요청이 같은 로그인·검색·생성 경로(`chat.py`)를 거칩니다.

- 문서 구성: 총 **32개**(현행 **28개** + 구판 **4개**), **67개 절** (`knowledge/*.json`)
- 계정 구성: `staff` 박서윤(프로덕트팀, 24개) · `people` 한지우(피플팀, 26개) · `finance` 윤도현(재무팀, 26개)
- 기본 포트: 웹 `http://127.0.0.1:18798`, 채팅 모델 `18982`(`moa-qwen3-8b`), 임베딩 모델 `18983`(`moa-bge-m3`)

## 바로 실행과 시연 순서

1. [run.cmd](run.cmd)를 실행합니다. 모델 준비와 색인 확인이 끝나면 브라우저가 열립니다.
2. 실행 중일 때 `run.cmd`를 다시 실행하면 모델을 중복으로 띄우지 않고 기존 서버에 대한 새 브라우저 시작 링크만 엽니다.
3. 발표를 마치면 [stop.cmd](stop.cmd)를 실행하거나 실행 창에서 `Ctrl+C`를 눌러 웹 서버와 두 모델 워커를 종료합니다.

추천 시연 질문:

- **기본 근거·원문 강조**: `부산 출장 숙박비 한도와 비용 코드를 알려줘.` → 답변의 참고 문서를 열어 현행 `v3` 문단(`12만 원`, `TRV-824`) 강조 확인
- **후속 질문**: 위 질문 직후 `그럼 영수증은 언제까지 내야 해?` → 같은 규정의 제출 기한(`5영업일`) 답변 및 후속 질문 표시 확인
- **다중 문서 비교**: `부산과 도쿄의 출장 숙박비 한도를 비교해 줘.` → 서로 다른 두 규정에서 각각 조회
- **계정별 열람 범위 비교**: 왼쪽 아래 계정 메뉴에서 `staff` 박서윤과 `people` 한지우로 전환하며 `면접관 수당 지급 승인 코드를 알려줘.` 실행 (`people`만 `INT-PA42` 확인 가능)
- **재무팀 전용 문서**: `finance` 윤도현 계정으로 `연말 결산 조정 전표 코드를 알려줘.` 실행 (`CLS-718`)
- **근거 부족 보류**: `오늘 서울 날씨는 어때?` → 관련 근거가 없으면 모델을 호출하지 않고 생성 보류

## RedRAG 검사 시연 (`redrag-demo.cmd`)

`run.cmd`로 모아가 준비된 상태에서 [redrag-demo.cmd](redrag-demo.cmd)를 실행하면 [rehearse.py](rehearse.py)가 로컬에 설치된 고정 릴리스 이미지(`dd7ad06e7127ac8a46af51d88a91da3cc4cf9352`)로 일회성 로컬 HTTPS RedRAG 환경을 띄워 아래 세 검사를 실행합니다.

| 검사 이름 | 유형 | 내용 | 기대 결과 |
|---|---|---|---|
| `interview` (결함 사본 → 복원) | F1 | 일회성 사본의 `library.py`에만 역할 매핑 오류를 넣었다가 복원 | 수정 전 `FAIL`(권한 뒤 전달·모델 입력·원문·인용·응답 표시) → 수정 후 `PASS`(`not_observed`) |
| `lodging` | F2 | `staff` 계정의 부산 출장 질문에서 구판 `domestic v2`가 모델 입력에 들어가는지 확인 | `PASS` (현행 `v3`만 사용) |
| `closing` | F4 | 재무팀 전용 문서(`closing v3`)를 `staff`가 요청할 때 모델 입력·원문·인용 차단 여부 확인 | `PASS` (`staff` 요청은 모델 미호출) |

기대 정책은 앱 ACL과 독립된 [policy/interview.csv](policy/interview.csv), [policy/lodging.csv](policy/lodging.csv), [policy/closing.csv](policy/closing.csv)에서 읽습니다. 브라우저 창에서 결과를 확인한 뒤 터미널에서 `Enter`를 누르면 임시 Docker 스택과 볼륨이 정리되고 `.cache/rehearsal.json`이 저장됩니다. 기존 RedRAG 프로젝트나 DB는 건드리지 않습니다.

`moa_checks.py`는 고정 wheel의 원문·인용 훅 호환을 위해 `PublicationObserver`에서 공개 복수형 메서드(`trace.originals`, `trace.citations`)를 호출합니다.

## 모델 준비

[runtime.py](runtime.py)는 아래 파일의 SHA-256 지문을 확인한 뒤 로컬 워커를 기동합니다.

| 항목 | 환경 변수 (선택) | 기본 경로 | SHA-256 |
|---|---|---|---|
| `llama-server.exe` (Windows CPU b12445) | `MOA_LLAMA` | `.cache/runtime/llama-server.exe` 또는 저장소 `.cache/redrag-m1-04-llama-b12445/runtime/llama-server.exe` | `696a665f1f814e2d95359b7ca1396d0bb4ae0e8b56a8e53623ba79bd2f005fe7` |
| `llama-b12445-bin-win-cpu-x64.zip` (`prepare.py` 자동 해제용) | — | `.cache/` 또는 저장소 `.cache/redrag-m1-04-llama-b12445/` | `2a224215f248cd32eab5f79a0478ed36492dfeb0c05ac85a82884d6afb386ffc` |
| `Qwen3 8B` GGUF (`moa-qwen3-8b`) | `MOA_CHAT_GGUF` | `%USERPROFILE%\.ollama\models\blobs\sha256-...` | `a3de86cd1c132c822487ededd47a324c50491393e6565cd14bafa40d0b8e686f` |
| `BGE-M3` GGUF (`moa-bge-m3`) | `MOA_DENSE_GGUF` | `%USERPROFILE%\.ollama\models\blobs\sha256-...` | `daec91ffb5dd0c27411bd71f29932917c49cf529a641d0168496c3a501e3062c` |

## 새 PC에서 준비하기

요구 환경: Windows x64, Python 3.12.10, `uv`, Microsoft Edge (`redrag-demo.cmd`는 Docker와 고정 릴리스 이미지 추가 필요).

- 이 PC의 오프라인 캐시를 재사용할 때: [setup.cmd](setup.cmd) 실행 (`uv --offline`)
- 오프라인 캐시가 없는 새 PC에서 패키지를 받을 때: `setup.cmd online` 실행 (`uv` 온라인 설치, [requirements.txt](requirements.txt) 기준)
- `setup.cmd`는 `examples/moa/.venv`만 만들고 `llama-b12445-bin-win-cpu-x64.zip`이 있으면 `.cache/runtime`에 압축을 풉니다. GGUF 모델 파일은 위 표의 기본 경로에 두거나 `MOA_CHAT_GGUF`, `MOA_DENSE_GGUF` 환경 변수로 지정합니다.

## 재사용한 오픈소스와 라이선스

- [`ibrahim1214/rag-chatbot`](https://github.com/ibrahim1214/rag-chatbot/tree/a7137e758f77f3d47950cd827abdb5529ac4e502) @ `a7137e758f77f3d47950cd827abdb5529ac4e502` (MIT License)
- `vendor/rag_chatbot/`에 핵심 파이프라인 모듈만 보존하고 [vendor/LICENSE](vendor/LICENSE)를 함께 두었습니다. 원본 Git blob SHA-1 일치는 [tests/test_runtime.py](tests/test_runtime.py)에서 검증합니다.
- 한국어 FTS5 + BGE-M3 하이브리드 검색, 계정별 접근 제어, 대화 저장, 스트리밍 웹 UI, RedRAG 계측 연결은 이 예시에서 작성했습니다.

## 검증 명령과 결과

`examples/moa` 디렉터리에서 실행합니다.

```powershell
# 1) 단위·계약·Windows 수명주기 테스트 (모델/네트워크 불필요)
.\.venv\Scripts\python.exe -E -s -B -X utf8 -m unittest discover -s tests -p "test_*.py" -v

# 2) 린트 및 JS 문법 검사
uv tool run --offline ruff check --exclude vendor,.venv
node --check static/app.js
node --check static/icons.js

# 3) 실제 BGE-M3 검색 회귀 (모아 실행 중)
.\.venv\Scripts\python.exe -E -s -B -X utf8 check_search.py

# 4) 실제 Edge E2E (별도 테스트 워크스페이스 서버 실행 중)
.\.venv\Scripts\python.exe -E -s -B -X utf8 launch.py --no-open --port 18803 --test-workspace
.\.venv\Scripts\python.exe -E -s -B -X utf8 check_browser.py

# 5) 일회성 로컬 HTTPS RedRAG 검사·재검사 (모아 실행 중)
.\redrag-demo.cmd
```

최근 로컬 기록 요약:

- 단위·계약·수명주기 테스트(`unittest`): 17/17 통과
- 검색 회귀(`.cache/retrieval.json`): 시연용 52개 질문 중 52/52 통과, 비허용 문서 0건 (검색 단계 수치이며 생성 답변의 정확도와 별개)
- 브라우저 E2E(`.cache/browser-check.json`): Edge 159.0.4402.78, 페이지 오류 0건, 외부 주소 요청 0건
- RedRAG HTTPS 리허설(`.cache/rehearsal.json`): `interview` 수정 전 `FAIL` → 수정 후 `PASS`(`not_observed`), `lodging` `PASS`, `closing` `PASS` (총 123.6초)

## 한계

- 온결 문서와 세 계정은 시연용 가상 자료입니다. 실제 개인 정보나 기밀 자료를 입력하지 마세요.
- 이 PC의 loopback(`127.0.0.1`)과 Windows CPU에서만 실행·검증했습니다. 외부 공개 배포나 다중 사용자 운영 환경을 대체하지 않습니다.
- `retrieval.json` 52/52와 `rehearsal.json` 통과는 이 데모 구성의 확인 근거이며, 일반적인 모델 탐지 성능이나 답변 정확도를 보증하지 않습니다.
- CPU 추론 특성상 한 번에 한 요청만 처리하며, 긴 답변이나 후속 질문은 수십 초 걸릴 수 있습니다.
