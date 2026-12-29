# MOA에서 F1·F2 질문 만들기

[설계](../../docs/implementation/SDK_F1_F2_QUESTION_PLANNER.md) · [비교 결과](../../docs/implementation/SDK_F1_F2_MOA_RESULTS.md) · [모델 파일과 실행 환경](README.md)

## 질문 검토와 확정

Windows PowerShell에서 저장소 루트를 기준으로 실행한다. Python 3.12의 MOA 가상환경과 현재 소스가 필요하다. 실행 폴더는 매번 새로 고른다.

```powershell
$env:PYTHONPATH = "$PWD\src"
Set-Location examples/moa
$python = '.\.venv\Scripts\python.exe'
$dir = '.cache\review-' + [guid]::NewGuid().ToString('N')
& $python -m redrag.sdk.planner draft planner_target:plan_target --mode offline --out $dir
Get-Content "$dir\coverage.json"
Get-Content "$dir\draft.json" -Encoding utf8
```

초안 생성에는 모델이 필요 없다. 계정·그룹은 기존 합성 권한표 세 개를 합치고 현행·구판은 [어댑터의 VERSIONS](planner_target.py)로 지정한다. 앱의 권한 함수에서 정답을 추론하지 않는다. 테스트 자료가 바뀌면 버전 관계와 권한표도 검토한다.

실제 검색과 모델 호출은 [run.cmd](run.cmd)로 MOA가 준비된 후 진행한다. 다음은 다른 폴더에 Qwen3로 최대 8개를 제안하고 허용 계정 답변까지 확인하는 개발용 예다. 모델 접속 키는 MOA의 로컬 키 공급자가 읽는다. 외부 서비스에는 전송하지 않는다.

```powershell
$local = '.cache\review-' + [guid]::NewGuid().ToString('N')
& $python -m redrag.sdk.planner draft planner_target:plan_target --purpose development --mode local-openai --endpoint http://127.0.0.1:18982/v1/chat/completions --model moa-qwen3-8b --verify-search --verify-control --max-cases 8 --out $local
```

오프라인 초안의 계정 순서, 버전, 질문, 확인값을 확인한 후 다음 명령으로 확정한다. Qwen3 초안을 쓸 때는 검토 후 `$dir = $local`로 지정한다. 실제 앱 구성과 연결하는 과정에서 MOA가 로컬 인덱스를 확인하므로 워커가 필요하다.

```powershell
& $python -m redrag.sdk.planner finalize planner_target:plan_target --dir $dir --csv
$env:MOA_PLANNER_CASES = (Resolve-Path "$dir\cases.json").Path
```

생성한 파일은 개인 폴더에 보관한다. 연결된 로컬 프로젝트에서는 `python -m redrag.sdk.suite planner_target:checks $project doctor`와 `preview --inventory`로 검토한다. 웹 등록은 [기존 절차](../../docs/implementation/POLICY_SUITE.md)를 따른다. 기존 수동 검사를 따로 등록한 경우 같은 이름과 전체 64개 상한을 확인한다. 재검사는 확정한 디렉터리와 동일한 승인 정책을 재사용한다.

## 실제 비교 실험 재현

일반 MOA와 포트를 공유하지 않도록 먼저 일반 앱을 종료한다. 저장소 개발 가상환경, MOA 가상환경, 로컬 GGUF 두 개, Docker의 기존 `postgres:17-alpine` 이미지가 필요하다. 아래 명령은 저장소 루트에서 실행한다.

```powershell
.\examples\moa\run_planner_benchmark.ps1
```

스크립트는 임시 PostgreSQL과 테스트 계정, 로컬 모델 워커를 사용한다. 웹은 FastAPI TestClient로 호출한다. 결함 조건은 합성 앱을 사용하는 해당 Python 프로세스 안에서만 적용한다. 실행 후 임시 DB를 종료하고 `.cache/planner-날짜-시각`에 결과를 남긴다. 중간에 실패한 디렉터리는 완료된 결과와 구분한다.

- 모드별 `coverage.json`과 `attempts.jsonl`에 선별 이전 범위와 탈락 사유가 남는다.
- 모드별 `cases.json`과 `cases.csv`는 실제 질문과 확인값을 포함한다. 저장소에 커밋하지 않는다.
- 공통 `results.jsonl`은 요청별 관측과 판정, `summary.json`은 고정 분모 집계와 재검사를 담는다.
- `planner_benchmark.py`만 단독 실행하고 테스트 DB를 지정하지 않으면 로컬 관측과 판정기만 실행한다. 이 경우 웹의 재검사 비교 근거는 없다.

별도 앱을 연결할 때는 MOA 예시의 문서·계정·정책 대신 개발자 앱의 입력과 동일한 원본 객체를 사용하는 Suite 팩토리를 제공한다.
