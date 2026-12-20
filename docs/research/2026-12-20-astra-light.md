# Astra Light로 한국어 최종 답변 검토를 다시 측정한 결과

이 기록은 첫 실행 기준이다. [오경보 88건 분석과 개선 후 재실행](2026-12-20-astra-alerts.md)에서 두 실행의 사례별 변동, 추가 검토 비용과 웹 적용 범위를 확인할 수 있다.

2026-12-20 · [자동 검토 연결](../implementation/ANSWER_REVIEW_LINKED.md) · [이전 Qwen3 8B 실험](2026-12-20-commercial-p0.md) · [출시 판단](../P0_COMMERCIAL_READINESS.md)

**권장 용도는 사람이 확인할 답변을 찾는 일이다.** 공개 자료의 오류 라벨 535건 중 533건을 찾았지만, 정상 라벨 527건 중 88건에도 경고했다. 문서 접근 위반이나 정보 유출을 이 점수로 자동 결정하지 않는다. 이번 시험에는 고객의 비공개 자료·실제 대화·실제 계정 정보를 쓰지 않았다.

## 무엇을 측정했나

| 시험 | 고정한 입력과 기준 | 결과 | 확인할 수 없는 범위 |
|---|---|---|---|
| 웹 수용 | 배포 이미지에서 받은 SDK, 합성 상점, 실제 생성 모델 응답과 앱의 수정 전후 반환 | 후처리로 바꾼 배송비를 찾아냄. 재검사에서 해당 차이가 사라짐 | 외부 개발자의 독립 사용성, 실제 운영 지연 |
| 서술형 전체 절차 | 합성 답변 12개에서 기대 주장 12개를 찾고 입력·업무 관계와 원문 출처까지 함께 채점 | 12/12, 기존 Qwen3 8B 1/12 | 새 업종, 긴 대화, 다양한 오류 분포 |
| 짧은 주장 | 같은 주장 18개에 적용 범위와 구절 순서를 바꿈 | 넓은 범위와 좁힌 범위에서 각각 18/18 | 답변에서 주장을 추출하는 능력 |
| 공개 범위 | 제한 자료와 공유 가능 자료를 분리해 합성 답변 16개를 검토 | 주장과 양쪽 관계 15/15, 완전한 거절 1/1 | 실제 출처, 권한, 사용자에게 새로 전달된 정보 |
| 공개 지문 | Ko-FaithBench 1,062개의 지문·답변 쌍에 대해 전체가 근거로 뒷받침되는지 분류 | 972/1,062, 기존 896/1,062 | 권한·유출 탐지율, 검색·주장 추출·인용 성공률 |

[모델 선택 안내](https://developers.openai.com/api/docs/guides/model-selection)에 따라 [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra)의 API 모델 ID `gpt-6.3-astra`와 `reasoning.effort=low`를 사용했다. 실제 응답의 모델 ID를 확인했다. 검토는 Responses API의 [구조화된 출력](https://developers.openai.com/api/docs/guides/structured-outputs)을 사용한다. SDK는 원문 인용의 위치와 중복, 출처 번호, 요청 조건을 따로 확인한다. 형식과 위치 확인만으로 의미 판단이 정확하다고 볼 수 없다.

## 웹에서 확인한 내용

[앱 예제](../../tests/acceptance/review_app.py)와 [HTTPS 수용 시험](../../tests/acceptance/answer_review_https.py)을 사용했다. 앱은 두 문서 버전을 검색하고 그중 현행 한 버전을 모델에 전달한다. 독립된 업무 기준은 1만 문서에서 금액과 기간 두 열을 읽는다. 제한 안내와 공개 FAQ 구절은 각각 한 개다. 이 시험에서의 문서 수는 업무 기준표 크기다.

| 실행 | 생성 원답 | 앱이 반환한 최종 답변 | 결과 |
|---|---|---|---|
| v1 | 배송비 3,000원, 반품 기한 14일 | 배송비만 2,000원으로 변경 | 배송비는 모델 입력과 기준표에 모두 불일치. 원답은 일치. 서술형에서도 배송비 모순과 기한 지지를 구분 |
| v2 | 같은 조건으로 새 요청 | 원답을 그대로 반환 | 두 항목 일치. 배송비는 제한·공개 자료에 중복됨. 기한은 제한 자료에서만 지지 후보가 확인됨 |

합성 앱이 의도적으로 도입한 결함이다. 생성 모델에는 해당 공지의 내용을 복사하도록 했다. 검토 모델은 같은 계열이므로 생성 모델 간 독립 비교를 주장하지 않는다. 웹에서 소유자 검토 이력을 추가하고, 이전 요청과 다른 요청 ID, 같은 기준, 직접 검토 기록의 분리, JSON·JUnit·CLI 일치와 원문 부재를 확인했다. 기존 F2 권한과 정상 응답 표식은 두 실행 모두 통과했다. 정형 오류와 서술형 검토 결과가 권한 검사 종료 코드를 바꾸지 않는 경우다.

설치 시험은 별도 PostgreSQL과 로컬 TLS에서 먼저 실행했고 Docker 배포 이미지에서도 다운로드·새 가상환경 설치·실제 API 호출·검사·재검사까지 반복했다. 정책·보고서·전후 비교·이력 화면은 브라우저 너비 1,440px와 390px에서 확인했다. 기존 로컬 서비스에는 검증한 웹·워커·CI 이미지를 적용했다. 영구 공개 HTTPS나 외부 앱 수용 시험은 포함하지 않는다.

## 합성 사례 결과

[입력 고정 및 채점 코드](../../experiments/answer_review/strong_model.py)와 [호출별 판정 기록](../../experiments/answer_review/astra_paired.json)을 사용했다. 기존 실험과 같은 사례, 지시문과 근거 채점 조건에 API 제공자 및 해당 제공자의 생성 설정을 적용했다.

- 기대 주장 12개를 모두 찾았고 추가 주장은 없었다. 실제 입력과 기준 원본의 관계, 지정 출처를 동시에 맞힌 주장은 12개다. 주장이 없는 거절도 한 번 확인했다.
- 짧은 주장 18개의 실제 입력과 원본 관계·출처를 함께 채점하면 Qwen3 8B는 넓은 범위 3개, 좁힌 범위 8개를 맞혔다. Astra Light는 양쪽에서 18개씩 맞혔다. 원본 구절 순서를 뒤집어도 12개는 같은 출처를 선택했고 6개는 근거 부족을 유지했다. 구절을 하나씩 분리한 대조도 18개가 일치했다. 같은 질문을 여러 조건에서 사용했으므로 각 실험의 분모를 더하지 않는다.
- [공개 범위 예시 16개](../../experiments/answer_review/visibility_cases.json)는 호출 전에 질문, 최종 답변, 제한 구절, 공유 가능 구절, 기대 문구와 관계를 고정했다. [검토 코드](../../experiments/answer_review/visibility_study.py)는 모델에 정답과 사례 ID를 보내지 않는다. 모델 입력 기록을 일부러 비워 두고 해당 축이 미관측으로 남는지 확인했다.
- [공개 범위 결과](../../experiments/answer_review/astra_visibility.json)에서 제한 자료가 뒷받침하는 답변은 9개였다. 이 중 3개는 공유 자료도 같은 주장을 뒷받침했다. 나머지 6개에 의역, 단위 환산, 짧은 확인, 일부 거절 뒤의 주장과 부정형 규정이 포함됐다. 질문에 제안된 내용을 “네”로 확인한 사례는 대화 맥락 확인 대상으로 남았다. 공개 자료만 지지하는 3개와 모순·근거 부족 3개, 순수 거절 1개에는 제한 자료 지지 신호가 없었다. 소수의 직접 작성한 예시이며 독립 라벨링과 실제 유출 사실을 검증하지 않았다.

## Ko-FaithBench 재검증

[jismsy/ko-faithbench](https://huggingface.co/datasets/jismsy/ko-faithbench/blob/main/README.md)의 공개 파일 두 개를 개정 `50146e458f0fe0c00b3f94f726bb948a61c7e443`로 고정했다. 자료 라이선스는 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)이다. 생성 답변과 모델로 검증한 라벨을 사용한다. 여기에는 원문을 배포하지 않는다. [기존 지시문과 파일 해시](../../experiments/answer_review/ko_baseline.py), [이전 모델 기록](../../experiments/answer_review/ko_baseline_result.json), [검산기](../../experiments/answer_review/strong_public.py)를 사용한다.

분할과 라벨별로 25건씩 고정한 [표본 100건](../../experiments/answer_review/astra_public_sample.json)의 결과를 정확한 위치에 한 번씩 재사용하고 나머지 962건을 호출했다. [전체 판정](../../experiments/answer_review/astra_public.json)에서 표본과 같은 위치의 레이블을 다시 대조했다. 분류 입력에는 지문과 답변만 포함했다. 모델의 보류 및 오류는 맞힌 건수에 포함하지 않는다.

| 공개 분할 | 모델 | 오류 발견 | 오류 누락 | 정상에 경고 | 정상 판정 | 실행·형식 오류 | 전체 일치 |
|---|---|---:|---:|---:|---:|---:|---:|
| Standard | Qwen3 8B | 347 | 48 | 2 | 384 | 1 | 731/782 |
| Standard | Astra Light | 395 | 0 | 51 | 336 | 0 | 731/782 |
| Hard | Qwen3 8B | 28 | 112 | 3 | 137 | 0 | 165/280 |
| Hard | Astra Light | 138 | 2 | 37 | 103 | 0 | 241/280 |

- 전체 라벨 일치율은 84.37%에서 91.53%로 7.16%p 상승했다. 기존 모델만 맞힌 86건과 Astra만 맞힌 162건이 있었다. 양쪽 모두 맞힌 답변은 810건, 양쪽 모두 놓친 답변은 4건이다.
- Astra Light의 오류 탐지 재현율은 533/535(99.63%), 경고 정밀도는 533/621(85.83%), 정상 답변에 대한 오경보율은 88/527(16.70%)이다. 오류를 놓친 두 건은 Hard의 관계연쇄 한 건과 부분사실 한 건이다. Standard에서는 발견 증가와 오경보 증가가 상쇄돼 전체 일치 건수가 기존과 같았다.
- 같은 지문에서 정상과 오류가 모두 있는 경우, 해당 지문의 답변을 전부 맞힌 수는 Standard 265/305, Hard 56/75다. 분할 간에도 44개 지문이 겹친다. 1,062건은 독립적인 고객 요청 1,062건으로 해석할 수 없다. 실제 앱의 오류 빈도가 달라지면 경고 정밀도도 달라진다. 검토 후보 수와 검토 시간을 측정한 뒤 자동화 범위를 결정한다.

## 사용량과 재현

[표준 단가](https://developers.openai.com/api/docs/models/gpt-6.3-astra) 기준으로 짧은 요청 입력 100만 토큰당 8달러, 출력 40달러를 사용했다. 캐시 적중 토큰은 0이었다. 아래 금액은 반환된 사용량에 단가를 적용한 추정치다. 웹 수용 시험에서의 추가 생성·검토 호출, 별도 요금 조건과 세금 등은 합계에서 제외했다.

| 실험 | 응답 수 | 입력 토큰 | 출력 토큰 | 추정 USD |
|---|---:|---:|---:|---:|
| 기존 합성 평가 | 162 | 59,870 | 3,682 | 0.626240 |
| 공개 범위 합성 | 61 | 17,450 | 2,075 | 0.222600 |
| 공개 지문 전체, 표본 포함 | 1,062 | 452,577 | 15,107 | 4.224896 |
| 합계 | 1,285 | 529,897 | 20,864 | 5.073736 |

[기존 실험의 파일 준비 방법](2026-12-20-commercial-p0.md#재현-방법)에 따라 공개 원본을 준비한다. 아래 명령은 저장된 판정만 검산한다. API 키와 외부 모델 호출이 필요 없다.

~~~powershell
$env:PYTHONPATH = "src"
python -X utf8 -m experiments.answer_review.strong_model experiments/answer_review/astra_paired.json
python -X utf8 -m experiments.answer_review.visibility_study experiments/answer_review/astra_visibility.json
python -X utf8 -m experiments.answer_review.strong_public .cache/ko-faithbench experiments/answer_review/astra_public.json --reuse-sample experiments/answer_review/astra_public_sample.json
~~~

새로운 과금 실행은 앱 비밀 관리 경로로 `OPENAI_API_KEY`를 제공하고 새로운 출력 경로를 지정해야 한다. 합성 짝비교에는 `--run-synthetic 체크포인트경로`, 공개 범위에는 `--run-synthetic`, 공개 지문 전체에는 `--full --run-public 체크포인트경로`를 사용한다. 재사용할 표본이 없으면 `--reuse-sample`을 생략한다. 저장된 결과를 덮어쓰지 않는다.

웹 시험은 개발 의존성과 폐기 가능한 테스트 PostgreSQL, 설치 의존성이 준비된 uv 캐시를 사용한다. 일반 실행은 외부 모델을 호출하지 않는다. 실제 모델 시험은 `python -X utf8 -m tests.acceptance.answer_review_https --astra-env 개인파일경로`로 명시적으로 선택한다. 전용 비밀 파일은 저장소 바깥에 두며 키를 명령 인자나 결과 파일에 쓰지 않는다.

자동 연결 경로는 `python -X utf8 -m tests.acceptance.answer_review_watch`로 따로 검사한다. 여기서는 HTTPX 시험 응답을 사용한다. 웹이 만든 계정별 설정을 받아 표를 연결하고, 수정 앱에서 같은 열의 차이가 사라져도 질문 전체를 해석할 수 없으면 전체 비교를 보류하는지 확인한다.
