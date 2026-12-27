# 정형 업무 답변 검토 시제품

[상용 P0 설계](../P0_COMMERCIAL_READINESS.md) · [작동 예제](../../examples/python/review_business_answer.py) · [SDK 코드](../../src/redrag/sdk/answer_review/) · [규모 실험](../research/2026-12-20-commercial-p0.md) · [웹 연동 계약](ANSWER_REVIEW_WIRE.md)

아래 단독 모드는 **승인된 앱 응답 기록을 고객 프로세스에서 비교**한다. 보호 문장, 별도 API 키, 서버 프로세스가 필요 없다. [연결 SDK와 웹](ANSWER_REVIEW_LINKED.md)에서는 같은 대조 결과를 요청에 묶어 보여 준다. 정형 항목의 일치 여부만으로 공개 여부나 문서 권한 위반을 판단하지 않는다.

아래는 정형 수치의 정확성을 검토하는 경로다. 공개 제한이 있는 열은 [계정별 공개 검토](ANSWER_REVIEW_DISCLOSURE.md)를 따로 설정한다. 문장으로 된 FAQ는 [서술형 검토](ANSWER_REVIEW_NARRATIVE.md)에서 별도 로컬 모델을 선택할 수 있다.

## 먼저 실행해 보기

Python 3.12와 uv가 있으면 저장소 루트에서 다음과 같이 실행한다.

~~~powershell
uv run --locked python -X utf8 examples/python/review_business_answer.py
~~~

예제에는 가상 배송표, 같은 조건의 두 빌드에서 얻었다고 가정한 질문과 응답이 들어 있다. 첫 번째 응답은 반품 기한을 맞히고 배송비를 틀렸다. 모델 원응답과 현행 기준은 일치해 `postprocessing`을 점검할 근거가 있다. 두 번째 응답은 항목 순서를 바꿔 정확하게 답했다. `observed_discrepancy_cleared`는 관측한 업무 차이가 사라졌다는 의미다. 다른 요청의 정확성이나 전체 권한 준수는 별도 확인한다.

## 자료를 연결하는 단위

- **원본 하나당** 열 매핑과 단위를 지정한다. `Table`은 문서·버전·자료 그룹·업무 대상·적용 시작과 종료·값을 읽는다. `Field`는 답변에 등장하는 속성명과 단위를 연결한다. 자료에 행이 추가돼도 문장을 입력할 필요가 없다.
- **원본 개정마다** 신뢰한 내보내기 작업에서 만든 `Manifest`를 전달한다. 개정 번호, 기준 개정, 페이지 수, 변경 문서 수, 결과의 문서·문서 버전·조각 수가 필요하다. `base=None`은 전체 교체다. 전체를 읽은 뒤에야 활성화한다. 잘못된 개정, 중단·누락·중복, 허가 그룹 밖 자료는 동기화를 실패시키고 조회를 보류한다.
- **응답마다** `Run`에 프로젝트·자료·개정, 요청과 시도, 앱 빌드, 적용 대상과 기준일을 담는다. 계정과 고정 조건 참조는 재검사에 필요하다. 거래 기록과 신뢰한 인증 결과에서 가져온다. 질문이나 답변 속 주장으로 채우지 않는다.
- **요청의 실제 기록**이 있을 때만 `Stages`를 제공한다. 검색한 참조, 전송된 부분, 모델 원응답과 캐시 여부를 구분한다. `sent=None`은 기록 없음, 빈 튜플은 전달된 자료 없음이다. 전체 문서나 독립 원본에서 모델이 읽었다고 추정해 본문을 채우지 않는다. 입력에 연결된 필드 원문과 원본 ID·버전·조각을 그대로 준다.
- **최종 반환**은 `Answer.final`이다. 중단·중복·미수신은 각각 `partial`, `duplicate`, `missing`으로 구분한다. 시제품은 웹 화면에 실제로 표시됐는지, 호출 기록이 진짜인지 독립 증명하지 않는다. 같은 요청으로 묶였다는 판단은 제공한 기록의 식별자에 의존한다.

예제에서는 개발자가 이미 가진 열을 다음과 같이 한 번만 연결한다.

~~~python
table = Table("문서", "개정", "자료그룹", "적용대상", "시작", "종료", "계속",
              (("fee", "요금"), ("days", "일수")))
fields = (Field("fee", "배송비", "KRW"), Field("days", "반품 기한", "calendar_days"))
with ReferenceBook(project="demo", collection="delivery", groups=("shop",)) as book:
    book.sync(manifest, table.csv_pages(approved_stream))
    reviewer = Reviewer(book, fields)
    result = reviewer.review(completed_answer)
    counts = result.counts()
~~~

여기서 `approved_stream`은 고객 환경에서 이미 읽기를 승인한 CSV 텍스트 스트림이다. 앱이 원래 반환한 뒤 생성한 `completed_answer`와 자료 원장의 `manifest` 형식은 [전체 예제](../../examples/python/review_business_answer.py)를 따른다. 기존 DB 조회 결과가 사전 형태라면 `table.pages(rows)`를 사용할 수 있다. 서비스가 고객 DB에 접속할 자격 증명을 수집하지 않는다.

### 현재 처리하는 원본

| 항목 | 지원 범위 |
|---|---|
| 문서와 값 | 문서별로 인접하게 정리한 행, 문서·버전별 한 행, 한 문서 안에서 같은 그룹. 내보내기에서 업무 조건을 모두 포함한 대상 별칭 준비 |
| 날짜와 우선순위 | 날짜만 있는 ISO 형식. 시작일 포함, 종료일 제외. 종료일 없음은 소유자가 선택한 명시적 표기. 낮은 우선순위 번호가 우선하며 같은 순위의 값 충돌은 보류 |
| 값·단위 | 원본은 정규화된 0 이상 정수. 원·천 원·만 원을 원 단위로 읽고 N주를 7×N일로 변환한다. 달력일·영업일·개·개월은 구분한다. 지역·부가세·할인·반올림·시간대 해석은 원본 매핑에서 확정해야 한다. |
| 증분 | 변경된 문서는 해당 문서의 전체 버전과 조각을 대체한다. 삭제는 `Page.removed`로 별도 전달한다. 한 번에 페이지당 최대 500개 문서 변경, 문서별 최대 4,096조각. 같은 버전의 값·조각을 임의로 바꿀 수 없다. |
| 답변 | 항목명이 명시된 정수 표현, 단일 값 확인 질문에 대한 짧은 긍정·부정. 매핑 32개, 질문 8,000자·답변 16,000자까지. 같은 문장의 각 주장, 거절, 되묻기와 읽지 못한 구간까지 합해 최대 64개 |
| 범위 초과 | 애매한 표현과 단위는 보류한다. 입력 형식·길이 등 전제 위반은 `LocalError`로 거부할 수 있다. 호출 측이 거부·미수신·미처리 건수도 집계해야 한다. |

숫자만 등장하는 “3천 원이에요”, 금액의 상·하한, 정교한 할인 조건, 임의의 문서와 장문의 의미 추론은 이 경로가 처리하지 못한다. 알려진 항목명이 질문에 등장한 것만으로 응답 의무를 단정하지 않는다. ‘기한은 2주’ 앞뒤의 문장이 예외를 추가할 수 있다. 발췌 범위가 충분한지 별도로 확인하고 미해석 구간이 있으면 검토자의 확인이 필요하다.

### 동기화가 멈춘 경우

`book.sync()`가 `reference_sync_failed`로 종료되면 `book.issue`의 고정된 오류 코드와 수신 중인 페이지 번호를 확인한다. 페이지 번호는 문제가 발견된 처리 위치다. 원본 행 번호를 의미하지 않으며, 개정 전체의 문제에는 번호가 없다. 승인 개정 번호가 남아 있어도 `book.available`이 거짓이면 현행 기준으로 대조할 수 없다.

| 예시 코드 | 먼저 확인할 곳 |
|---|---|
| `invalid_manifest_or_base`, `incomplete_export` | 기준 개정과 실제 받은 페이지, 변경 문서 수와 전체 합계 |
| `ambiguous_export_header`, `wrong_column_count` | 중복 열·누락 열·구분자와 따옴표 처리 |
| `invalid_export_date`, `noncanonical_export_value` | 날짜와 종료 표기, 정수 단위와 표시용 서식 제거 |
| `version_reused`, `duplicate_source` | 본문 변경 시 새 버전 발급, 문서별 정렬, 중복 수정·삭제 |
| `group_conflict`, `invalid_document_or_group` | 승인된 자료 그룹과 원본 분류의 일치 여부 |
| `source_unavailable` | 고객이 관리하는 읽기 작업의 완료 여부. 임의의 공급자 오류 문구는 반환하지 않음 |

## 한국어 답변에서 읽을 수 있는 형식

단일 항목의 구어체 질문과 명시적인 단위, 정확히 일치하는 상품 코드가 붙은 한 문장을 지원한다. [단위 누락 진단](KOREAN_UNIT_REVIEW.md)과 [실행 예제](../../examples/python/review_korean_units.py)에서 `Report.unit_review`와 `Report.counts()`를 확인할 수 있다. 실제 답변에 단위가 없으면 `unanswered`와 `partial`이 남는다. 요청에 적힌 단위도 실제 답변의 단위로 옮기지 않는다.

소유자가 등록한 이름과 별칭에만 값을 연결한다. 다음 예시는 같은 배송비와 반품 기한을 나타낸다.

| 표현 | 읽는 값 |
|---|---|
| `배송비는 **1만 2천 500원**이고, 반품 기한은 2주입니다.` | 12,500원과 14일 |
| `배송비: 12,500원, 반품 기한: 14일` | 12,500원과 14일 |
| `배송비,12500원 반품 기한,14일` | 12,500원과 14일 |

글머리표·번호 목록과 항목명 또는 값 전체를 강조한 마크다운에서도 원문 위치를 보존한다. 연결된 문장에서 단위가 빠지거나 범위·부정·조건이 붙으면 그 문장 전체를 보류한다. 별도 문장에서 이미 읽은 차이는 남긴다. 임의의 CSV, 표 전체 또는 문장 간 조건을 해석하지 않는다. 같은 필드가 모델 원응답에 여러 번 등장하면 어느 것이 최종값의 근거인지 확정하지 않는다.

업무값의 단위 변환과 권한 검사의 정상 동작 확인은 독립적이다. 기본 확인값이 `14일`인 요청에서 `2주`는 같은 기한으로 읽히지만, **등록한 확인 문구가 실제 답변에 나타났다는 증거**를 충족하지 않는다.

## 결과를 다루는 방법

`reviewer.review(answer)`는 호출한 고객 프로세스 안에서 계산한다. 전송, 서버 기록, 재시도, 대기열 처리를 자동 수행하지 않는다. 운영 요청 안에서 호출할 필요가 없다. 검토 범위와 저장 시간이 승인된 완료 기록에만 사용한다.

| 결과 | 해석 |
|---|---|
| `compared` | 지원한 질문과 항목에 대해 두 근거를 비교했다. 오류가 있는 경우도 포함한다. |
| `partial` | 일부 결과가 있어도 요청 항목·근거·조건을 충분히 확인하지 못했다. 이미 관측한 차이는 유지한다. |
| `not_reviewed`, `budget_exceeded` | 완전한 반환을 특정할 수 없거나 구간 예산을 초과했다. |
| `findings` | 각 주장 위치, 업무 원본과 실제 입력의 관계, 허용된 원본 참조, 점검할 위치. 판정 근거가 부족하면 원인을 확정하지 않는다. |
| `compare(before, after)` | 같은 활성 자료와 질문, 계정, 조건, 평가 필드에 대해 서로 다른 빌드의 새 요청 두 건을 비교한다. 원본·조건이 바뀌면 비교 불가, 관측 축소·응답 누락은 불완전으로 남긴다. |

최종 답변의 각 필드에 대응하는 모델 원응답을 별도로 확인한다. `business_conflicts`는 실제 반환과 업무 원본의 차이, `model_conflicts`는 최종 항목과 연결한 모델 원응답과 업무 원본의 차이다. 원응답이 틀렸는데 앱이 정정했으면 고객에게 전달된 오류 수와 모델의 차이가 다르다. 재검사에서 입력은 맞고 모델 답변 오류가 남으면 `model_still_differs`다. 앱이 삭제해 최종에 없는 모델 전용 주장은 이 집계에 포함되지 않는다.

**로컬 객체에는 원문과 업무값이 들어 있다.** `Report`나 `Answer` 자체를 직렬화·로깅·전송하지 않는다. `counts()`는 로컬 표시용 수량과 고정 상태만 돌려준다. 기기 서명과 웹 연결 증거는 포함하지 않는다. 인메모리 SQLite 연결을 닫으면 DB 수명이 끝나나 이미 반환된 객체나 앱 원본은 호출 측이 관리한다. 메모리 소거, 재시작 복구, 권한 철회 전파, 장기 보관·삭제 절차는 별도 연동이 필요하다.

## 설치 결과를 독립적으로 재현하기

다음은 Windows PowerShell 예시다. 처음 설치할 때 잠금 파일의 패키지와 빌드 의존성을 내려받을 수 있다. 예시는 기존 파일을 덮어쓰지 않도록 새 임시 경로를 사용한다.

~~~powershell
$run = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString("N"))
uv build --wheel --out-dir "$run/dist"
uv venv --python 3.12.10 "$run/venv"
$python = "$run/venv/Scripts/python.exe"
uv export --locked --no-dev --no-emit-project --output-file "$run/requirements.txt" --quiet
uv pip install --python $python --require-hashes --no-deps -r "$run/requirements.txt"
$wheel = Get-ChildItem "$run/dist/*.whl" | Select-Object -First 1 -ExpandProperty FullName
uv pip install --python $python --no-deps $wheel
& $python -I -X utf8 examples/python/review_business_answer.py
& $python -I -X utf8 examples/python/review_disclosure.py
& $python -I -X utf8 examples/python/review_faq_answer.py
& $python -I -X utf8 experiments/answer_review/scale.py
uv run --locked python -X utf8 -m unittest discover -s tests -p "test_answer_review*.py"
~~~

`installed`가 참이고 초기 60,000조각, 변경 후 60,300조각, 조회 대조 90,180개를 확인한다. 실제 측정 결과는 [규모 실험 기록](../../experiments/answer_review/scale_result.json)을 참조한다. 단일 프로세스의 합성 실험이다.
