# 연결한 앱의 최종 답변 검토하기

[SDK 연결](SDK_HTTPS.md) · [웹 수용 시험](../../tests/acceptance/answer_review_https.py) · [앱 코드 예시](../../tests/acceptance/review_app.py) · [Astra Light 측정](../research/2026-12-20-astra-light.md)

**상품이나 문서마다 보호할 문장을 입력할 필요가 없다.** 개발자는 관리 중인 기준표의 열이나 FAQ 내보내기 파일을 한 번 연결한다. 자료 소유자는 해당 계정이 볼 수 있는 정보와 검토에 사용할 수 있는 자료를 구분해 승인한다. 앱은 사용자에게 최종 반환하는 답변을 전달한다.

예를 들어 모델이 배송비를 3,000원이라고 답했는데 앱이 2,000원으로 바꿨다면, 웹에는 첫 번째 항목의 업무 기준·모델 입력 불일치, 모델 원답 일치, 값 변경과 점검 위치 **앱의 최종 답변 가공**이 표시된다. 반품 기한이 맞았다면 그 항목은 별개로 표시한다. 제한 자료에서 반품 기한을 찾았더라도 공개 자료나 사용자의 질문에도 있었는지 함께 확인한다.

## 웹에서 시작하기

1. 프로젝트에서 **연결 파일 받기**를 눌러 새 ZIP을 받는다. 기존 연결 앱은 같은 프로젝트 및 기기에서 갱신한다. SDK 설치와 테스트 계정 연결 절차는 [프로젝트 연결](SDK_HTTPS.md#프로젝트-연결)을 따른다.
2. 검토 설정이 없는 상태에서도 앱 정보 확인, 추천 질문 선택과 준비 실행을 할 수 있다. 테스트의 정책 설정에서 **자동 답변 검토 연결 · 표와 서술형 자료**를 펼친다. 앱이 제출한 프로젝트·계정·신분 값이 들어 있는 예시를 개인 폴더의 `redrag-review.json`에 저장한다. 자동 연결에서 신분 값은 기기에서 변환한 값이다. 실제 사용자 이름이나 토큰을 입력하지 않는다.
3. 아래 예시처럼 해당 업무 대상, 적용일과 승인 자료를 채운다. 검토 파일과 원본은 저장소·웹·설치 ZIP 밖에 둔다. 설정을 바꾼 뒤에는 이전 실행기를 종료하고 설정을 넣어 새로 준비한다.
4. 앱 폴더에서 실행한다. 아래 명령은 표만 쓰는 경우다. 파일명과 앱 객체 이름을 맞추고, 준비와 본 검사에 필요한 호출 수를 확인한다.

~~~powershell
python "$HOME\Downloads\redrag-12345678-setup.zip" myapp:bot --review-file "$HOME\private\redrag-review.json"
~~~

이미 설치한 환경에서 실행기를 다시 시작할 때는 다음과 같이 쓴다.

~~~powershell
python -m redrag.sdk watch myapp:bot --settings ../connection/redrag-project.json --review-file "$HOME\private\redrag-review.json"
~~~

5. 터미널에서 승인 열의 순서, 외부 전송 여부와 최대 호출 수를 확인한다. 일반 질문의 정상 응답을 확인하는 기존 표식은 별도로 지정한다. 선택한 질문에는 같은 업무 대상과 날짜가 적용된다. 다른 대상이나 적용일은 별도 설정으로 실행한다.
6. 웹의 새 준비 기록에서 계정, 항목 수, 서술형 모델, 공개 범위와 설정 지문을 확인한다. 준비 기록은 연결 확인용이다. 문서·버전별 검색 이후 전달과 모델 사용 권한은 앱의 판단과 독립적으로 승인한다. 본 검사에서 **답변 검토**로 이동한다.
7. 요청 ID와 항목 순서로 앱이 보유한 원문을 확인한 후 문제 확인·문제 없음·판단 보류 중 하나를 저장한다. 새 판단을 추가해도 이전 기록은 남는다. 검사 기준을 선택하고 앱을 수정한 뒤 같은 설정으로 새 빌드를 실행한다. 직접 검토 기록은 새 요청으로 복사되지 않는다.

요약에서 **미설정**은 해당 검토를 선택하지 않은 경우, **미확인**은 집계할 근거를 얻지 못한 경우다. 0건은 대조한 항목 안에서 해당 신호를 찾지 못했다는 뜻이다. 서술형 모순 후보는 모델 입력과 업무 자료 중 한쪽 이상에 모순된 주장 수다. 한 주장이 두 쪽 모두와 충돌해도 한 번만 센다. 미완료 건수와 각 계정의 상세 상태를 함께 확인한다.

[자동 연결 시험](../../tests/acceptance/answer_review_watch.py)은 RedRAG를 직접 호출하지 않는 [테스트 앱](../../tests/acceptance/watch_app.py)에서 받은 추천 질문으로 검사한다. 배송비와 반품 기한이 함께 들어 있는 문서에서 배송비만 매핑하면 기준표와의 차이는 확인할 수 있어도 나머지 문장을 해석하지 못해 입력과 원답 대조를 보류할 수 있다. 두 열을 연결하면 두 항목을 대조할 수 있다. 다만 요금 산정 방식을 묻는 질문에 금액만 답했을 때는 질문 전체를 충족했다고 표시하지 않는다.

## 자료를 한 번 연결하는 방법

아래 예시는 시험용이다. 첫 세 값인 `project`, `account`, `identity`는 웹에 표시된 해당 연결의 값을 그대로 쓴다. `source_entity_field`는 앱이 검색한 문서의 원본 메타데이터에서 업무 대상 키를 찾을 이름이다. 이 키를 알 수 없으면 실제 입력에 대한 대조가 제한된다.

~~~json
{
  "format": "redrag-local-review-1",
  "project": "shop",
  "account": "staff",
  "identity": {"subject_id": "example", "tenant_id": null},
  "collection": "terms",
  "revision": 1,
  "entity": "unit7",
  "effective": "2026-05-01",
  "source_entity_field": "product_id",
  "table": {
    "file": "approved.csv",
    "groups": ["pricing"],
    "documents": 1,
    "versions": 1,
    "mapping": {
      "doc": "doc", "version": "version", "group": "group", "entity": "product_id",
      "since": "start", "until": "end", "open_end": ""
    },
    "fields": [
      {"name": "fee", "label": "배송비", "unit": "KRW", "column": "shipping"},
      {"name": "days", "label": "반품 기한", "unit": "calendar_days", "column": "returns"}
    ],
    "rules": [
      {"group": "pricing", "field": "fee", "sharing": "shareable"},
      {"group": "pricing", "field": "days", "sharing": "restricted"}
    ]
  }
}
~~~

같은 폴더의 `approved.csv` 예시다.

~~~csv
doc,version,group,product_id,start,end,shipping,returns
policy7,v2,pricing,unit7,2026-01-01,,3000,14
~~~

- 문서별로 행을 모으고 문서 수와 문서·버전 조합 수를 실제 내보내기와 맞춘다. 시작일은 포함하고 종료일은 제외한다. 종료일이 없을 때 쓰는 표시를 명시한다.
- 금액과 기간은 단위 없는 음이 아닌 정수로 저장한다. 지원 단위는 `KRW`, `calendar_days`, `business_days`, `items`, `months`다. 최대 32개 열을 연결한다. 한국어 문장 해석 범위는 [정형 대조](ANSWER_REVIEW_PILOT.md)를 따른다.
- 공개 대조를 쓰지 않으면 표의 `rules`는 빈 배열로 둔다. 값이 제한된 자료와 같아도 다른 버전, 공개 자료, 사용자가 말한 값, 부정문일 수 있다. 미지정·잘림·대상 불명은 별도로 확인한다.

## FAQ와 서술형 검토

검토자가 접근할 수 있는 자료 중 해당 업무 대상과 날짜에 유효한 구절만 사용한다. FAQ에 다른 상품의 키를 섞지 않는다. 아래 `prose` 항목을 설정의 최상위에 추가한다. FAQ만 쓸 때는 `table`을 제거한다.

~~~json
{
  "prose": {
    "file": "approved.jsonl",
    "count": 2,
    "provider": "openai",
    "max_calls": 9,
    "rules": [
      {"group": "internal", "sharing": "restricted"},
      {"group": "public", "sharing": "shareable"}
    ]
  }
}
~~~

`approved.jsonl`에 구절별로 한 줄씩 쓴다. 같은 문서·버전·조각 키는 중복할 수 없다. 공개 대조를 쓰면 모든 구절의 자료 그룹에 규칙이 있어야 한다.

~~~jsonl
{"doc":"policy7","version":"v2","chunk":"a","entity":"unit7","group":"internal","text":"택배 배송 요금은 삼천 원이며 반품 기한은 2주입니다."}
{"doc":"faq7","version":"v2","chunk":"b","entity":"unit7","group":"public","text":"배송비는 3,000원입니다."}
~~~

- **OpenAI를 사용할 때** 앱의 비밀 관리 경로로 프로세스에 `OPENAI_API_KEY`를 제공하고 ZIP 또는 watch 명령에 `--allow-openai-review`를 추가한다. 설정 파일과 웹에는 키를 넣지 않는다. 설정과 실행 옵션을 모두 확인한다. 원문 외부 처리가 승인된 테스트에만 사용한다.
- 실제 질문과 최종 답변, 대조에 쓰이는 실제 입력 문서 및 선택한 기준 구절이 앱에서 OpenAI로 전송된다. 제한된 자료도 포함될 수 있다. 기본 모델은 GPT-6.3 Astra Light다. 응답 저장 옵션은 `store=false`다. 보존 요건은 [공급자 데이터 처리 안내](https://developers.openai.com/api/docs/guides/your-data)와 조직 계약을 확인한다.
- **기기 내 모델**은 `provider`를 `local`로 변경하고 `prose`에 `local` 객체를 추가한다. [로컬 모델](ANSWER_REVIEW_NARRATIVE.md)의 `alias`, `revision`, `port`를 쓴다. 외부 허용 옵션을 빼고 실행한다. 표만 사용할 때는 별도 검토 모델이나 API 키가 필요 없다.
- 답변당 호출 한도는 1~9회다. 준비 요청도 검토를 실행한다. 추출 한 번과 주장별로 실제 입력·업무 원본·제한·공유 가능 구절 대조를 수행한다. 예를 들어 주장 두 개에 서로 다른 자료 묶음 네 개를 쓰면 최대 9회, 준비·본 검사·재검사까지 27회의 검토 비용이 발생한다. 앱 자체의 모델 호출은 별도다.
- 최대 요구 항목 4개와 주장 4개를 추출한다. 범위별 구절이 5개 이하면 전체를 사용하고, 초과하면 질문으로 로컬 검색한 상위 5개까지 사용한다. 제한·공유 가능 그룹은 검색 전에 나눈다. 비교 한 건의 JSON 데이터는 UTF-8 3,000바이트까지다. 범위 일부만 검색했거나 호출 수, 자료 크기, 인용 위치, 응답 형식에 문제가 있으면 누락·보류 상태를 확인한다.

## 직접 연결과 근거 보관

ZIP의 `redrag_integration.approved_review`에 실제 로그인 확인 함수, 대상 키, 날짜, 개정과 업무 원본을 전달하고 `prepare(..., review=review)`를 호출한다. [동작하는 연결 예제](../../tests/acceptance/review_app.py)는 CSV와 같은 열 구조를 가진 1만 건을 메모리에서 읽는다. 관측기는 앱이 검색한 후보, 권한 확인 후의 문서, 실제 전송한 구절, 모델의 응답과 앱의 최종 반환을 구분한다. 최종 후처리까지 끝난 답변을 `trace.answer`에 한 번 전달한다.

직접 연결의 `on_evidence`로 선택한 고객 측 함수는 요청별 `LocalEvidence`를 받는다. `evidence.answer.run.request`가 웹의 요청 ID다. `answer.final`, `fields`, `prose`, `candidates`, `disclosure_candidates`에는 민감한 원문 또는 해당 원문 위치가 포함될 수 있다. 승인한 고객 환경에서만 다루고 로그나 외부 오류 추적기에 기록하지 않는다. 기본 실행기는 원문 보관함을 만들지 않는다. 앱에서 해당 요청의 기록을 확인할 수 없으면 판단을 보류한다.

## 전송과 재검사 계약

- `redrag-answer-plan-1`은 기기 키로 계정, 대상, 날짜, 자료와 순서, 공개 규칙, 검토 모델·예산·지시문을 묶는다. 설정을 확인한 뒤 `redrag-linked-request-2` 서명이 요청·증거·계획·결과를 연결한다. 자동 검토를 설정하지 않은 기존 요청은 기존 서명 경로를 유지한다.
- [결과 스키마](../../contracts/answer-review/result.v1.json)와 [열별 결과](../../contracts/answer-review/field-result.v1.json)를 사용한다. RedRAG의 추가 검토 본문에는 분류, 순번, 수량, 검토 상태와 설정 지문만 담는다. 검토한 원문·원본 키·인용문·모델의 자유 서술과 API 키를 보내지 않는다. 기존 문서 목록과 권한 검사에는 별도로 승인한 별칭과 표시 정보가 포함된다.
- 같은 신분과 원본, 실제 HTTP 응답으로 확인한 완전한 단일 모델 요청만 입력 대조에 사용한다. 검색 후보, 렌더링, 캐시, 중단, 다중 호출과 불완전한 연결은 구별한다. 검토만 실패해도 관측한 문서 사용 위반은 유지한다.
- [JSON 보고서](../../contracts/reports/report-v1.schema.json)의 `frozen.answer_review`와 `cases[].observations.answer_review`, `review_history`로 확인한다. JUnit에는 집계 속성을 제공한다. 검토 후보와 소유자 기록은 권한·정상 응답 검사 및 CI 종료 코드를 변경하지 않는다.
- 조건과 비교 대상 열이 같고 대조가 완료됐을 때 정형 항목의 변경 결과를 요약한다. 일반 추천 질문처럼 질문 전체를 해석하지 못해도 양쪽에서 한 번씩 확인된 동일 열의 업무 기준은 나란히 표시한다. 이 경우 전체 비교 결과는 보류한다. 연결되지 않은 열, 중복 주장, 다른 설정, 원본 불일치와 캐시 응답은 제외한다. 서술형 주장의 번호가 같아도 표현과 대상이 바뀔 수 있어 자동으로 해결 처리하지 않는다. 구형 보고서에 새 결과를 소급해 넣지 않는다.

**지원 한계**는 동기 Python 연결 앱의 승인된 테스트 실행이다. 계정별 기준표 1만 문서를 대조한 시험에서 권한 검사용 앱 문서는 두 버전이었다. 실제 앱의 권한 목록 한도는 여전히 문서·버전 128조합, 조각 1,000개다. 상시 운영 대화 수집, 모든 원본 저장소의 권한 변경 동기화, 장문·다중 호출 전체 대조와 외부 개발자의 독립 수용은 별도 검증이 필요하다.
