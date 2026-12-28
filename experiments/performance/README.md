# 성능과 판정 회귀 시험

[측정 결과와 한계](../../docs/research/2026-12-21-performance.md) · [집계 원본](results.json) · [최신 동시 부하 집계](concurrent-release.json)

## `policy_suite` 동시 부하 측정 (`suite_concurrent.py`)

`14afbf8` 이후 주력 `policy_suite` 경로에서 여러 프로젝트가 동시에 등록·정책 승인·검사·재검사·목록 조회를 수행할 때의 지연과 프로젝트 격리를 측정한다. 기존 `mixed.py`, `enrollment.py` 결과와 함께 [concurrent-release.json](concurrent-release.json)에 저장한다. 단일 PC 로컬 Docker 결과이며 운영 수용 인원 보장이 아니다.

~~~powershell
$python = ".\.venv\Scripts\python.exe"
& $python -X utf8 experiments/performance/mixed.py --documents 32 --owners 4 --prefill 15 --rounds 6 --reads 4 --web-memory
& $python -X utf8 experiments/performance/enrollment.py
& $python -X utf8 experiments/performance/suite_concurrent.py --owners 4 --documents 100 --rounds 4 --reads 4 --web-memory
~~~

## 대량 등록과 답변 대조 추가 실험

[시간·호출 수·표본](inventory-review.json)과 [분석](../../docs/implementation/PERFORMANCE_AND_REVIEW.md)을 함께 본다. 이 세 실행기는 현재 작업 디렉터리에서 실행한다. 각 SDK 경로를 명시하고 실행기와 자료 생성 조건은 유지한다. `inventory_https`는 현재 Git HEAD로 빌드한 로컬 이미지와 거기에서 내려받는 SDK를 사용한다. 기존 브랜치를 전환할 때에는 미저장 변경을 보존한다. 이전 커밋을 비교할 때 실행기는 그대로 두고 해당 커밋의 이미지 태그를 지정할 수 있다.

~~~powershell
$python = ".\.venv\Scripts\python.exe"
& $python -X utf8 -m deploy.release build
& $python -X utf8 -m experiments.performance.inventory_https --rounds 3 --visits 12 --output .cache/inventory.json
$env:PYTHONPATH = (Resolve-Path src).Path
& $python -X utf8 -m experiments.performance.publication --repeat 3 --output .cache/preview.json
& $python -X utf8 -m experiments.performance.field_scope
~~~

기존 SDK와 함께 실행할 때 `PYTHONPATH`에는 해당 커밋의 `src`나 별도로 설치한 SDK 디렉터리를 지정한다. 다음 예시는 로컬에 이미 빌드해 둔 두 커밋의 이미지를 사용한다. 레지스트리에서 앱 이미지를 내려받지 않는다.

~~~powershell
@'
from pathlib import Path
from unittest.mock import patch
from deploy import release
from experiments.performance.inventory_https import run
for tag in ("dd7ad06", "22e19ca"):
    revision = release.command("git", "rev-parse", "--verify", tag + "^{commit}").decode().strip()
    with patch.object(release, "current_revision", return_value=revision):
        run(Path(f".cache/inventory-{tag}.json"), 3, 12)
'@ | & $python -X utf8 -
~~~

SDK는 매 회 새 프로젝트에서 3단계로 등록한다. 웹은 각 종류별 첫 응답을 버리고 12회씩 직렬 조회하며 HTML의 행 수와 특정 항목을 확인한다. 업로드는 목록 구성과 동기화의 합이며 테스트 계정 생성, SDK 설치, Docker 준비 시간은 제외한다. `publication`과 `field_scope`는 로컬 CPU 비용만 잰다. 이전의 `results.json` 측정과 합치지 않는다.

실제 고객의 계정이나 업무 문서를 입력하지 않는다. 프로그램은 현재 작업 디렉터리의 `src`와 `tests`를 먼저 불러온다. 같은 실행기를 이전 소스와 새 소스 양쪽에서 실행할 수 있다. 측정 중 다른 버전의 프로세스를 함께 띄우지 않는다. 비용이 드는 제공자를 호출하는 옵션은 이 디렉터리의 시험에 필요하지 않다.

## 준비

저장소 루트에서 Python 3.12와 잠금 파일의 패키지를 준비한다. PowerShell 예시다.

~~~powershell
uv sync --locked --python 3.12.10
$root = (Get-Location).Path
$python = Join-Path $root '.venv/Scripts/python.exe'
$bench = Join-Path $root 'experiments/performance'
$out = Join-Path $root ('.cache/replay-' + [guid]::NewGuid().ToString('N'))
$old = Join-Path $out 'before'
New-Item -ItemType Directory -Path $old | Out-Null
git archive --format=tar --output="$out/before.tar" 73c9a32a64a976fd232870ceb48024de566315b1
tar.exe -xf "$out/before.tar" -C $old
~~~

### 판정과 SDK 비용

~~~powershell
foreach ($path in @($old, $root)) {
    Push-Location -LiteralPath $path
    try {
        & $python -X utf8 "$bench/access.py" --repeats 5
        & $python -X utf8 "$bench/catalog.py" --iterations 150
        & $python -X utf8 "$bench/korean.py" --repeats 30
        & $python -X utf8 "$bench/korean.py" --repeats 200 --shared
        & $python -X utf8 "$bench/quantities.py"
    } finally {
        Pop-Location
    }
}
~~~

- `access.py`는 같은 108조건을 반복한다. 반복 수는 시간 표본을 늘린다. 횟수 지표를 조건당 한 번으로 읽으려면 반복 수로 나눈다. 위반 근거를 계정·단계·문서·버전·조각·호출·규칙별로 비교한다. 서명한 SDK 관측과 서버 판정, 보고서 계산을 포함한다. 앱 모델의 HTTP 응답은 시험 대역이다.
- `catalog.py`는 최초 요청과 같은 카탈로그를 다시 쓴 새 요청을 구분한다. 요청과 서명이 매번 달라지고, 선택하지 않은 원문을 바꾸면 완료 증거가 생기지 않아야 한다.
- `korean.py`는 정답 사례·주입 오류·모호한 표현을 구분한다. `--shared`는 두 버전 모두 읽은 문장과 별칭만 대상으로 삼는다. `joint_us`는 새 SDK의 `review_with` 시간이다. 별도 호출과 전체 결과가 같은지도 확인한다.
- `quantities.py`는 모델이 일부러 틀린 분류를 반환하게 만든 결정적 반례다. 모델의 실제 예측 정확도나 요금 자료로 사용하지 않는다.

### 웹, PostgreSQL, 브라우저

`REDRAG_TEST_DATABASE_URL`에 **별도 일회용** PostgreSQL의 연결 정보를 로컬에서 설정한다. 호스트는 `127.0.0.1` 또는 `::1`, 데이터베이스명은 `redrag_perf`여야 한다. 실행할 때마다 신규 합성 계정, 프로젝트, 승인과 기록을 남긴다. 운영 데이터베이스에는 연결하지 않는다.

이 설정은 아래의 `workspace.py` 전용이다. 저장소 전체 회귀 시험은 다른 셸에서 [CI의 PostgreSQL 설정](../../.github/workflows/ci.yml)을 사용한다. [직접 연동 시험](../m1_validation/run_direct_pair.py)은 `127.0.0.1`에서 사용자와 DB 이름이 모두 `redrag_test`이거나 모두 `redrag_ci`인 경우만 허용한다.

~~~powershell
foreach ($path in @($old, $root)) {
    Push-Location -LiteralPath $path
    try {
        & $python -X utf8 "$bench/workspace.py" --documents 32 --iterations 20
        & $python -X utf8 "$bench/workspace.py" --documents 128 --iterations 20
        & $python -X utf8 "$bench/workspace.py" --documents 32 --iterations 20 --independent --review
    } finally {
        Pop-Location
    }
}
~~~

기본 31건은 첫 기준 1건과 그 기준을 참조하는 재검사 30건이다. 기준은 다음 페이지에 있다. `--independent`는 동일한 목록 위에 매번 다른 권한 규칙을 승인한다. `--review`는 정상 계정의 응답에 정형 항목 두 개와 공개 검토를 추가한다. `--profile`은 시간 표본 외에 별도 조회를 한 번 분석한다. `execute_calls`는 Python에서 호출한 psycopg 연결의 `execute` 횟수다. 네트워크 왕복을 센 수치는 아니다.

추가로 Playwright Python 1.66.1 및 그 버전의 Chromium을 사용할 수 있으면 아래 명령으로 실제 로컬 HTTPS의 지연 시간을 확인한다. 저장소에 설치된 패키지와 별도로 이미 준비한 Playwright를 사용한 예시다. 브라우저에서는 이 시험 서비스의 공개키만 지정해 자체 발급 인증서를 신뢰한다. 동시 조회는 한 합성 계정의 별도 연결이다.

~~~powershell
$runner = "import site,runpy; site.addsitedir('.venv/Lib/site-packages'); runpy.run_path('experiments/performance/workspace.py', run_name='__main__')"
uv run --no-project --offline --python 3.12 --with playwright==1.66.1 python -X utf8 -c $runner --documents 32 --independent --review --iterations 20 --browser --readers 4
~~~

### 배포 이미지에서 여러 계정으로 조회·재검사와 가입

Docker Desktop의 로컬 엔진과 Git 저장소에서 실행한다. 두 프로그램은 실행 시점의 **HEAD에 커밋한 서버**를 사용한다. 각각 임시 포트, TLS, 별도 데이터베이스와 새 계정을 만들고 해당 실행의 볼륨을 정리한다. 기존 배포 주소나 자격증명을 받지 않는다. 이미지가 없으면 저장소의 배포용 Dockerfile로 빌드하며 처음에는 기반 이미지와 잠금 파일 패키지를 받을 네트워크가 필요할 수 있다.

~~~powershell
& $python -X utf8 "$bench/mixed.py" --documents 32 --owners 4 --prefill 31 --rounds 5 --reads 4
& $python -X utf8 "$bench/mixed.py" --documents 128 --owners 4 --prefill 31 --rounds 10 --reads 4
& $python -X utf8 "$bench/mixed.py" --documents 128 --owners 6 --prefill 31 --rounds 12 --reads 4 --web-memory
& $python -X utf8 "$bench/enrollment.py"
~~~

- `mixed.py`는 가입을 순서대로 마치고 각 계정에 검사 기록 31건을 준비한다. 매 회차 모든 읽기·쓰기 작업이 같은 출발점에서 시작한다. 계정마다 읽기 연결은 이력 네 번을 차례로 요청하고, 다른 연결에서는 새 빌드에 검사 하나를 만들고 두 테스트 신분으로 서명한 요청을 보낸 뒤 보고서를 받는다. 생성 중인 최신 검사는 표시될 수 있고, 앞 회차까지 끝난 검사는 반드시 보여야 한다. 완료 후 웹 JSON·기기 JSON·JUnit과 마지막 30건의 순서를 대조한다. SDK는 측정용 체크아웃에서 불러오며 모델은 HTTP 대역이다. 별도 설치 검증은 `python -m tests.acceptance.release_image`에서 한다.
- `--web-memory`는 Linux cgroup v2의 `memory.peak`, `memory.max`, `memory.events`를 읽을 수 있는 환경에서만 사용한다. 결과는 해당 실행에서 새로 만든 웹 컨테이너 전체의 최대 메모리이며 초기 적재와 검증도 포함한다. DB, 프록시, SDK, 모델 프로세스는 별도다. 재시작이나 메모리 부족으로 인한 강제 종료가 있거나 최종 상태 확인이 실패하면 측정을 중단한다.
- `enrollment.py`는 가입 화면을 미리 연 뒤 POST 응답 수신까지 측정한다. 가입 한 번으로 예열하고, 순차 20회와 동시 네 건씩 다섯 회를 진행한다. 성공 건은 쿠키로 실제 첫 화면을 확인하고, 429는 성공 시간에 넣지 않고 응답 수와 재시도 안내를 별도로 집계한다. 인증 정보와 복구 코드는 저장하지 않는다.
- 예전 서버를 재측정할 때는 별도의 임시 Git 체크아웃에서 해당 서버 커밋을 선택한다. 실행기에 필요한 `experiments/performance/`와 `tests/acceptance/release_image.py`만 같은 최신 시험 코드로 맞춘 뒤 그 체크아웃 루트에서 실행한다. 빌드가 사용하는 서버·SDK 코드는 해당 커밋의 Git 아카이브에서 가져온다. `server_revision`으로 서버 버전을 확인한다.

### 로컬 모델로 동일 응답 비교

제공자 호출 없이 기존 응답을 채점할 수 있다. 새 응답이 필요하면 먼저 이 시험만 사용하는 로컬 서버를 준비한다. 모델은 Qwen3-8B, llama.cpp b12445, 별칭 `redrag-qwen3`이다. 127.0.0.1 전용, 추론 표시 끔, 컨텍스트 2,048, 병렬 처리 1, CPU 스레드 4개로 실행했다. 시험용 임시 키는 파일로만 넘긴다. 포트와 키 파일 경로는 각각 아래의 로컬 변수로 지정한다. 응답 파일은 새 경로에만 만들고 버전 관리에 넣지 않는다.

~~~powershell
foreach ($study in @('shop','office')) {
    $data = Join-Path $out ($study + '.jsonl')
    & $python -X utf8 "$bench/model_fields.py" $data --study $study --generate $localPort --local-key-file $keyFile
    Push-Location -LiteralPath $old
    try {
        & $python -X utf8 "$bench/model_fields.py" $data --study $study
    } finally {
        Pop-Location
    }
}
~~~

같은 답변을 양쪽에 넣었는지는 `replies_sha256`으로 대조한다. 실행 환경에 따라 모델의 새 응답은 달라질 수 있다. `values_need_review`에는 전달한 값 두 개를 그대로 복원하지 못한 사례의 합성 식별자만 남긴다. 모델이 값을 바꿔 답했을 수도 있으므로 이 숫자를 판독 오류 수로 간주하지 않는다.

서명된 SDK와 웹 연결 전체는 임시 HTTPS에서 별도로 검사한다. `REDRAG_TEST_DATABASE_URL`은 격리된 로컬 테스트 DB로 유지한다.

~~~powershell
& $python -X utf8 -m tests.acceptance.answer_review_https --local-port $localPort --local-key-file $keyFile
~~~

모델 서버가 없는 경우에는 두 옵션을 모두 생략하면 HTTP 대역을 사용한다. 외부 API로 자동 전환하지 않는다. [기존 공개 지문 시험](../../docs/research/2026-12-20-astra-alerts.md)의 두 공개 원본이 로컬에 있다면 저장된 판단의 후속 조건만 별도로 재생할 수 있다.

~~~powershell
& $python -X utf8 -m experiments.answer_review.alert_results --data .cache/ko-faithbench --replay
~~~
