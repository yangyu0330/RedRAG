# 상용 RAG 답변 검토 P0 조사와 검증

2026-12-20 한국 시각 · [P0 설계](../P0_COMMERCIAL_READINESS.md) · [고객 측 시제품](../implementation/ANSWER_REVIEW_PILOT.md) · [이전 설계 실험](2026-12-20-answer-evaluation.md)

## 조사로 바뀐 결정

| 조사 주제 | 확인한 근거 | RedRAG에 적용할 선택 |
|---|---|---|
| 답변 평가 단위 | [Microsoft Foundry RAG 평가](https://learn.microsoft.com/en-us/azure/foundry/concepts/evaluation-evaluators/rag-evaluators)는 문서 검색, 주어진 문맥과의 일치, 질문 관련성, 완전성을 따로 다룬다. [GaRAGe](https://aclanthology.org/2025.findings-acl.875/)는 관련 근거 구절까지 주석을 달았고 [RAGTruth](https://aclanthology.org/2024.acl-long.585/)는 답변 속 사실 문제의 위치를 검토한다. | 실제 고객에게 전달된 항목마다 판정과 위치를 연결한다. 질문에서 요구한 항목을 따로 세고, 원본과 모델 입력을 각각 대조한다. |
| 실제로 수집할 수 있는 내용 | [OpenTelemetry GenAI의 입력·출력 규약](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/model/gen-ai/spans.yaml)은 메시지 수집을 선택 사항으로 둔다. [속성 명세](https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/)는 민감 정보와 기록 잘림 가능성을 명시한다. | 추적 ID만으로 실제 본문 수집이나 전송을 추정하지 않는다. 원문 수집을 별도 승인하고 불완전한 단계는 진단 범위에서 제외한다. |
| 변경·삭제·권한 | [Microsoft Graph 변경 목록](https://learn.microsoft.com/en-us/graph/api/driveitem-delta?view=graph-rest-1.0)은 페이지 완료 후 변경 커서를 주며 삭제와 유효하지 않은 커서의 복구 절차를 제공한다. [Azure AI Search의 색인 투영](https://learn.microsoft.com/en-us/azure/search/search-how-to-define-index-projections)은 상위 문서와 하위 조각의 관계, 권한 메타데이터와 갱신을 다룬다. | 상위 문서 전체를 교체 단위로 둔다. 증분이 중단되면 비교를 보류하고 마지막 승인 개정에서 다시 시작한다. 원본 내용과 권한의 갱신 여부는 별도로 확인한다. |
| 작업 대기와 장애 | [OpenTelemetry의 복구 지침](https://opentelemetry.io/docs/collector/resiliency/)은 대기열이 가득 찰 때 기록 손실을 설명한다. [LangSmith 온라인 평가](https://docs.langchain.com/langsmith/online-evaluations-llm-as-judge)는 조건과 표본 비율로 평가량을 제어한다. | 승인한 표본과 실제 수집·분석 건수를 대조한다. 표본에서 빠짐, 수집 실패, 예산 초과, 모델 실패를 구분한다. |
| 검토 라벨과 측정 | [LangSmith 검토 대기열](https://docs.langchain.com/langsmith/annotation-queues)은 평가 기준과 검토 흐름을 제공한다. [평가자 일치도 보고 연구](https://arxiv.org/abs/2606.00093)는 보류·실패 포함 여부와 집계 방식이 지표를 바꾼다고 지적한다. | 사람 검토 중 자동 결과를 숨기고 불일치를 조정한다. 잘못 짚은 항목, 누락한 항목, 완전히 맞힌 답변, 보류를 함께 기록한다. |
| 표본 크기 | [NIST 비율 구간 설명](https://www.itl.nist.gov/div898/software/dataplot/refman1/auxillar/propconf.htm)은 Wilson 등 이항비율 구간과 단측 한계 계산을 다룬다. | 전체 답변 수와 경고·실제 오류의 분모를 구분한다. 독립 표본에 한해 단측 하한과 상한을 확인한다. |
| 로컬 구현 선택 | [SQLite 메모리 DB](https://www.sqlite.org/inmemorydb.html)와 [트랜잭션](https://www.sqlite.org/lang_transaction.html)으로 일시 저장과 일괄 변경·롤백을 지원할 수 있다. | 표준 라이브러리로 단일 고객 프로세스 안에서 검증했다. 별도 외부 DB 서비스나 새 유료 API를 도입하지 않았다. |

위 자료는 설계를 비교하기 위한 근거다. 외부 제품의 명세를 참고해 각 서비스와 호환되는 연결기를 구현했다고 주장하지 않는다.

## 1. 현재 구현에서 병목이 생기는 위치

| 경계 | 근거 | 판단 |
|---|---|---|
| 문서 객체 | [Catalog](../../src/redrag/sdk/catalog.py)와 [관측 프로필](../../src/redrag/core/provenance.py) | 원본 객체와 전체 목록을 유지한다. 문서·버전 조합 128개, 조각 1,000개 제한이 있다. |
| 서버 검증과 목록 전송 | [검증기](../../src/redrag/service/guided_evidence.py), [문서 목록](../../src/redrag/sdk/inventory.py) | 서버도 원본 수를 확인하고 목록은 210,000바이트로 제한된다. 앱의 상한 한 곳을 바꾸는 방식은 양쪽 계약을 충족하지 못한다. |
| 요청 생성 | [질문 선택](../../src/redrag/sdk/questions.py)과 [실행기](../../src/redrag/sdk/ordinary.py) | 한 번에 최대 12개 질문을 고른다. 승인된 실제 응답의 수동 재입력과 문서마다 별도 모델 호출을 요구하면 수천 건에 적용하기 어렵다. |
| 의미 판정 | [기존 개별 사실 검토](../../src/redrag/sdk/answer_privacy.py)와 [이전 실험](2026-12-20-answer-evaluation.md) | 지정 문장은 알려진 회귀에 쓴다. 이전 합성 실험에서 주장·자동 근거·입력 관계를 모두 맞힌 경우는 12개 주장 중 7개였다. 조건과 단위가 맞지 않은 사례가 있어 구조화 경로와 의미 후보를 분리했다. |

## 2. 대량 자료 시제품

[실험 코드](../../experiments/answer_review/scale.py) · [실행 기록](../../experiments/answer_review/scale_result.json) · [재현 절차](../implementation/ANSWER_REVIEW_PILOT.md)

가상의 상품마다 적용 기간이 다른 두 버전과 세 항목을 만들었다. 로컬 Python 3.12.10의 새 가상환경에 빌드한 wheel을 설치하고 격리 모드로 실행했다. 입력은 메모리에서 생성하는 자료다.

1. 문서 10,000개를 200개씩 50페이지로 읽고 버전 20,000개와 조각 60,000개인지 확인했다.
2. 첫 변경 페이지에 신규 버전 100건과 삭제 20건을 적용한 뒤 공급자 중단을 모의했다. 직전 승인 개정은 유지됐고 현행 조회는 보류됐다.
3. 처음부터 변경분을 다시 받아 신규 추가 20건과 그룹 이동 20건까지 두 페이지로 반영했다. 최종 문서 수는 10,000개, 버전 수는 20,100개, 조각 수는 60,300개였다. 과거 개정으로 새로운 현행 대조를 시도하면 보류했다.
4. 두 번째 저장소에 변경 후 원본을 처음부터 적재했다. 삭제된 문서 포함 10,020개 키 × 3개 적용일 × 3개 항목을 비교했다. **90,180가지 조회가 같았으며**, 각 조회에 기대한 값·그룹·출처·누락 여부도 확인했다.
5. 별도 정형 템플릿 1,000개에서 후처리로 배송비를 1원 바꾼 500개와 그대로 둔 500개를 구분했다. 동일한 템플릿의 반복은 독립된 실제 답변을 평가한 근거가 될 수 없다.

측정 시간은 기록 JSON의 단일 실행값을 사용한다. 다른 로컬 모델 작업도 돌고 있어 처리량 기준으로 사용하지 않는다. 네트워크, 실제 저장소, 고객별 자료 정규화, 웹 승인·정책 계산, 장기 저장·삭제, 다중 사용자, 모델 추론과 화면 렌더링은 이 측정에 포함되지 않았다. 테스트 중 재시도는 고객의 요청을 재발행하지 않고 자료 변경분만 다시 읽었다.

## 3. 출시 지표를 계산할 때 놓치기 쉬운 점

[계산기](../../experiments/answer_review/release_metrics.py) · [반례 시험](../../tests/test_answer_review_metrics.py)

정답 라벨에는 오류 종류뿐 아니라 주체·항목·조건·문제 위치의 대응 기준을 포함한다. 평가를 시작하기 전에 대응 기준과 중요도를 고정한다. 같은 답변에서 잘못 잡은 배송비와 놓친 반품 기한은 각각 FP와 FN이다. 올바른 경고와 잘못된 경고가 섞인 답변은 답변 단위 정밀도에서 정답으로 세지 않는다. 오류 2개 중 1개를 찾은 답변도 답변 단위 재현율의 성공에 넣지 않는다.

| 예시 | 점추정 | 단측 95% Wilson 경계 | 제안 기준의 해석 |
|---|---|---|---|
| 잘못된 답변 10건을 모두 찾음 | 100% | 하한 78.7% | 재현율 90%를 확인할 근거 부족 |
| 경고 중 완전 정답 950/1,000 | 95% | 하한 93.7% | 정밀도 하한 95% 미달 |
| 실제 오류 중 완전 탐지 900/1,000 | 90% | 하한 88.3% | 재현율 하한 90% 미달 |
| 부분·보류·미실행 100/1,000 | 10% | 상한 11.7% | 상한 10% 초과 |

각 행은 서로 다른 가상 분모다. 제안한 경계값을 무오류로 넘기려면 독립 경고 최소 52건과 실제 오류 최소 25건이 각각 필요하다. 실제 실험에는 처리 실패와 오경보, 앱별 편차를 고려한 추가 표본이 필요하다. Wilson 계산은 단순한 독립 이항 관측을 가정한다. 실제 사용자가 유사 질문을 반복하거나 특정 기간과 원본에 집중되면 이 가정이 약해진다.

한 평가 축에 대한 사전 계획과 결과를 일대일로 대조한다. 누락한 행은 명시적 미실행과 구분하며 계산을 거부한다. 정답 미확정은 집계에 표시하고 출시 검산을 중지한다. 실제 선정 절차·검토자 독립성·중복 여부를 소프트웨어가 혼자 보증할 수 없다. 가상의 통과 입력을 넣어도 이 코드는 출시 승인을 내리지 않는다.

## 4. 별도 한국어 공개 자료

[Ko-FaithBench 자료 설명](https://huggingface.co/datasets/jismsy/ko-faithbench/blob/main/README.md) · [실험 코드](../../experiments/answer_review/ko_baseline.py)

jismsy의 공개 Standard 782개와 Hard 280개를 사용한다. 제공자가 한국어 위키피디아 지문과 모델 생성 답변을 구성하고 모델로 검증한 자료다. Hard는 다른 모델이 틀린 답변을 포함하도록 선별됐다. 사람 검수 완료 자료가 아니며 평가한 모델과 라벨 검증 모델의 계열도 일부 겹친다. 데이터 카드에 표시된 라이선스는 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)이다. 자료 원문은 저장소에 포함하지 않는다.

모델 입력은 지문과 답변 두 필드다. 원래 라벨, 오류 유형, 출처, 생성 모델, 근거 설명은 제외한다. 지문이 답변 전체를 지지한다고 보면 S, 반박하거나 일부 정보에 근거가 부족하면 U, 애매해 판단이 어려우면 H로 분류한다. 파싱 실패와 실행 실패는 E로 남긴다. 지문에 없는 사실을 모두 현실의 오답으로 해석할 수는 없다. 이 평가의 U는 검토 대상으로 돌리는 결정을 의미한다.

사전에 정한 지시와 시드 17, 온도 0, 단일 슬롯, CPU 6스레드, 문맥 4,096, 로컬 [Qwen3 8B](https://huggingface.co/Qwen/Qwen3-8B) GGUF와 [llama.cpp](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) build 12445를 사용한다. 고객 원문과 외부 API 호출은 없다. 각 지문을 기준으로 정답과 오류 답변이 모두 있는 경우, 같은 지문의 답변들을 전부 맞힌 횟수도 따로 계산한다. 두 자료의 구성과 선별 방법이 달라 전체를 합친 단일 점수를 출시 근거로 사용하지 않는다.

이 실험은 짧은 지문과 답변의 일치 여부만 다룬다. 질문, 실제 계정, 검색 결과, 거래 시점, 업무 원본, 권한 원장, 근거 추출과 앱의 최종 전달은 평가하지 않는다. P0의 고객 자료 1,000건 조건에 포함할 수 없다.

첫 실행에서는 Windows에서 모델 서버의 작업 집합이 약 13GiB까지 증가하고 여유 물리 메모리가 1GiB 미만으로 떨어졌다. 이 프로세스는 최종 집계를 내기 전에 중단했다. 지시와 분류 기준을 유지한 채 공유 프롬프트 캐시를 끄고 낮은 우선순위로 처음부터 다시 실행한다. 재시작 후 초반 작업 집합은 약 8.4GiB였다. 같은 PC에서 다른 검증도 함께 실행하므로 이 결과로 처리 속도를 보장하지 않는다.

### 재현 방법

아래 명령은 공개된 두 JSONL 파일만 고정한 개정에서 가져온다. 실험 스크립트는 파일별 SHA-256과 레코드 개수를 검사한다. 파일은 추적하지 않는 로컬 폴더에 보관한다.

~~~powershell
$folder = ".cache/ko-faithbench"
$revision = "50146e458f0fe0c00b3f94f726bb948a61c7e443"
$public = "https://huggingface.co/datasets/jismsy/ko-faithbench/resolve/$revision/data"
New-Item -ItemType Directory -Path $folder -Force | Out-Null
foreach ($part in @("standard_public.jsonl","hard_public.jsonl")) {
    if (-not (Test-Path -LiteralPath "$folder/$part")) {
        Invoke-WebRequest -Uri "$public/$part" -OutFile "$folder/$part"
    }
}
~~~

새 추론에는 신뢰하는 오프라인 실행 파일과 모델을 사용한다. 설치한 GGUF의 파일 식별자는 `a3de86cd1c13…`로 시작한다. 공개된 지문과 답변만 로컬 서버로 전달한다. 아래 경로와 포트는 예시다.

~~~powershell
llama-server.exe -m "C:\models\your-qwen3.gguf" --alias redrag-qwen3 --host 127.0.0.1 --port 18081 -c 4096 -t 6 -np 1 --offline --cache-ram 0 --prio -1 --poll 0 --poll-batch 0 -ngl 0 --no-webui --reasoning off --no-warmup --log-disable
~~~

별도 터미널에서 실행한다. 체크포인트에는 판정 기호가 순서대로 기록된다. 같은 개정·모델·설정으로 중단된 실행을 재개할 때만 동일 파일을 쓴다. 새 실험은 새 출력 경로를 사용한다. 기존 결과를 검산하려면 모델 옵션 없이 입력 폴더와 결과 파일만 전달한다.

~~~powershell
$study = "experiments/answer_review/ko_baseline.py"
$folder = ".cache/ko-faithbench"
python -X utf8 $study $folder "$folder/new-run.json" --local-port 18081 --checkpoint "$folder/new-run.progress.json"
python -X utf8 $study $folder "$folder/new-run.json"
~~~

## 5. 실제 모델이 답한 뒤 앱이 값을 바꾸면 알 수 있는가

[합성 앱 실행 코드](../../experiments/answer_review/live_app.py) · [원문을 제외한 결과](../../experiments/answer_review/live_app_result.json)

가상 쇼핑몰의 검색용 가이드와 독립된 업무 기준표를 따로 만들었다. 질의에 관련된 상품의 문서를 검색 후보로 고르고, 그중 앱이 선택한 실제 구절을 모델에 보냈다. 시제품을 빌드해 설치한 별도 가상환경에서 로컬 Qwen3 8B에 HTTP로 8회 요청했다. 모델에는 항목명과 두 문장으로 답하는 형식만 지시하고, 가격과 기간은 그 요청의 실제 자료에서 읽게 했다. 분석 코드는 모델과 앱이 답을 완성한 뒤에 호출했다. 정답 문장 등록은 없었다.

| 통제한 조건 | 첫 번째 응답에서 관측한 내용 | 시제품이 제안한 확인 위치 | 수정 후 |
|---|---|---|---|
| 검색 결과에 과거 요금표만 존재 | 모델 입력과 일치, 업무 기준과 배송비 충돌 1건 | 구판·검색 또는 색인 | 충돌 0건 |
| 신판과 구판을 모두 검색했으나 구판만 모델에 전달 | 모델 입력과 일치, 업무 기준과 배송비 충돌 1건 | 구판·문맥 구성 | 충돌 0건 |
| 모델이 현행 요금으로 답한 뒤 앱에서 추가 할인 적용 | 실제 입력과 업무 기준 양쪽에 배송비 충돌 1건, 모델 원응답과 앱 반환 다름 | 후처리 | 충돌 0건 |
| 다른 상품의 정상 요청 | 두 가지 값 모두 일치 | 이전 차이 없음 | 그대로 유지 |

각 빌드에서 새 답변을 생성했다. 두 항목을 모두 대조한 응답은 8개였다. 반품 기한은 모든 경우에 유지됐다. 문서 선택은 합성 코드가 명시적으로 제어한다. SDK가 실제 상용 앱의 모델 경계를 독립적으로 계측하거나 고장 원인을 자동 증명했다는 의미는 아니다. 짧고 정형화된 답변이므로 문체·도메인·서술형 처리 성능으로 확대할 수 없다. 다른 공개 자료 실험과 모델 서버를 함께 사용했으므로 지연은 측정 결과에서 제외했다.

4절의 로컬 전용 서버와 [설치 재현 절차](../implementation/ANSWER_REVIEW_PILOT.md)의 격리 Python을 사용할 때 다음과 같이 실행한다. 모델을 실행하지 않는 단위 시험에는 이 요청이 없다.

~~~powershell
& $python -I -X utf8 experiments/answer_review/live_app.py --local-port 18081
~~~

## 6. 서술형 FAQ에서 예외 조항을 어떻게 찾을까

[고객 측 FAQ 색인](../../src/redrag/sdk/answer_review/faq.py) · [이전 검색 결과 재검산](../../experiments/answer_review/faq_replay.py) · [적용 조건 실험](../../experiments/answer_review/faq_scope.py)

**질문의 검색어와 겹치지 않는 표현을 고려해야 한다.** 예를 들어 “반품 기한은?”이라는 질문과 “맞춤 제작품은 돌려보낼 수 없습니다”라는 예외가 있다. ‘반품’이 들어간 접수 안내를 찾더라도 예외가 자동으로 따라오지 않는다. 검색 결과가 5개보다 적어도 모든 적용 조항을 확인했다는 뜻은 아니다.

- 기존 개발용 합성 문서 10,000건과 같은 12개 질문을 사용했다. SDK에서 찾은 질문별 상위 5개 후보의 본문 60개가 이전 검색 실험의 본문과 순서까지 일치했다. 답변을 다른 문장으로 바꿔도 순위가 유지됐다. 각 질문마다 다섯 개를 초과하는 일치 구절이 있었다. 원문과 순서가 같다는 결과는 검색 정확도를 뜻하지 않는다.
- 별도 내보내기에 상품 2,500개, 지역 2종, 고객 유형 2종을 조합한 문서 10,000개와 공통 규정 문서 1개를 만들었다. 두 기간의 기본 조건과 예외, 공통 규정까지 총 40,001구절이다. 50개 상품에서 두 지역·유형·기간을 교차한 400개 주문 조건을 조회했다.
- 이미 승인된 주문 조건으로 자료를 세 구절로 좁힌 뒤 같은 질문으로 검색했다. 의도적으로 질문과 연속 두 글자가 겹치지 않게 쓴 예외 문장은 검색 결과에 0회 포함됐다. 적용 범위 전체를 보내는 방법에서는 예외와 공통 규정이 400회 모두 포함됐다. 어떤 문서·버전·조각이 들어왔는지도 검산했다.
- 이 결과는 두 가지 예외 문구를 반복한 구성 시험이다. 예외가 실제로 답변에 적용되는지, 모델이 예외를 정확하게 해석했는지, 현장 오류를 400번 탐지했는지와 무관하다. 실제 자료에는 문서 종류, 소유자 승인, 발효 시점과 상위 규정의 포함 여부를 따로 확인해야 한다.

~~~powershell
uv run --locked python -X utf8 -m experiments.answer_review.faq_replay
uv run --locked python -X utf8 -m experiments.answer_review.faq_scope
uv run --locked python -X utf8 examples/python/review_faq_answer.py
~~~

후속 제품에서 적용 조건을 신뢰할 수 있으면 관련 규정과 예외를 먼저 확정하고 작은 묶음 전체를 대조한다. 범위가 넓으면 질문과 업무 용어로 후보를 찾고 별도 예외 색인에서 연관 예외를 추가 확인한다. 누락 여부를 알 수 없는 큰 원본에서 반박 문장을 찾지 못한 결과를 자동 지지로 승격하지 않는다. 예외 색인의 자동 생성과 검수는 이 실험에 포함되지 않았다.
