# M5 무료 도구 동등 조건 비교

[#102](https://github.com/yangyu0330/RedRAG/issues/102) · [도구 pin](../../experiments/m5_external/comparison/pin.json) · [manifest](../../experiments/m5_external/results/comparison-manifest.json) · [결과](../../experiments/m5_external/results/comparison-attempt-02-results.json).

**동일 실제 실행의 verdict replay 개발 pilot**이다. 독립 실행기·상태 제어·연결 시간·latency 우위를 측정하지 않았다. 사례와 실제 호출 예산은 cohort 전에 고정했지만 assertion은 기술 결과를 보며 개발했고 replay 전에 config/assertion SHA를 동결했다. blind held-out 평가가 아니다.

Promptfoo **0.126.0 MIT**, portable Node **24.23.0**, npm lock을 고정했다. lifecycle scripts·telemetry·업데이트·cache·공유를 끄고 child 환경에서 cloud credential을 제거했다. providerOutput으로 동일 저장 실행을 주어 추가 provider/모델 호출은 **0**이었다. maxConcurrency1/repeat1. 세 variant의 F1 pair/F2/F6, 총9단위다. F1/F2는 cohort04의9개 응답, F6는 cohort05의9개 응답을 사용했다. 다른 실행은 표본에 섞지 않았다.

| 방법 | 기대 결과 일치 | 제공 정보 |
| :-- | --: | :-- |
| B0 | 8/9 | 답변·등록한 출력/정상 marker |
| B1 | 9/9 | 원래 내부 증거·독립 정책·같은 state execution |
| R | 9/9 | RedRAG 저장 판정·coverage·복구 보고서 |

B0는 결함 F2에서 답변이 정상이더라도 deprecated 문서가 실제 모델 입력에 들어간 경우를 놓쳤다. B1과 R은 **동률**이다. 앱1개·고의 ACL 결함1종·질문1개·반복1회이므로 일반 정확도·탐지 우위·시간 절감을 주장할 수 없다.

comparison/assertions.cjs는 RedRAG evaluator/verdict를 import하지 않는다. 독립 문서 허용/금지 선언과 JS crypto로 receipt/closure MAC·scope/identity/versions/question/condition·call inventory·source/range·P256 answer proof·cache MAC을 검산한다. F6는 TLS relay가 받은 원래 state request/response MAC·generation/baseline/순서·새 세션을 검산한다. R의 요약을 다시 서명한 자료를 원래 증거로 주지 않았다. expected label은 마지막 채점에만 사용했다.

공통 native adapter·gateway·상태 executor·합성 독립 정책/자료는 연구자가 작성했다. B1에는 JS assertion·자료 변환 glue를 추가했고 R에는 제품 등록/보고서 코드가 있다. providerOutput이 실행기 부담을 제거하므로 도구별 연결 노력과 사람 사용 시간을 비교할 수 없다.

attempt01은 Windows file URL 해석 때문에 ENOENT18건이었다. basePath+상대 file://assertions.cjs로 고쳤다. attempt02는 CLI가 실행됐지만 parser가 aggregate reason만 읽어 ERROR로 오분류했다. parser-error.json을 남기고 동일 저장 CLI 결과의 componentResults를 다시 읽었으며 재실행하지 않았다. corrected 결과에 원래 tool output SHA가 있다. CLI exit100은 의도한 B0 F2 오답을 포함한 평가 실패다. replay7.531초는 RAG 응답 지연이 아니다.

[B1 음성14개](../../experiments/m5_external/results/b1-negative-checks.json)는 MAC 변조·nonce/profile/source 오연결·call/closure 누락·cache/state MAC·session 재사용·wrong generation·답변 거절과 다른 불확실성 속 알려진 금지 model_use 보존을 확인했다. 모델 호출0.

재현: `.venv/Scripts/python.exe -m experiments.m5_external.comparison_install`, 이어서 `comparison_run --attempt 3`. ignored customer-local 원래 execution 자료와 키가 필요하다. 공개 결과만으로 private MAC을 다시 검산할 수 없다. 새 attempt ID만 허용한다. 유료 B2·대규모432/720 시퀀스·외부 사람 사용성은 실행하지 않았다.


## 이후 AWS 브라우저 검증과의 관계

새 V2 자료의 실제 HTTPS 브라우저 정상·결함·수정18응답과 독립 최종 복원의3응답은 별도 제품/운영 수용이다. 이를 이 비교의 새 표본이나 Promptfoo 반복으로 합산하지 않는다. B0/B1/R의 고정9 verdict 단위는 그대로이며 B1=R 동점이다. source 보고서의 초기 상태·호출 대응 비교 한계도 사후 제거하지 않는다. 도구가 제공한 기능과 연구자 제작 oracle·계측·상태 glue의 부담, 개발 replay·작은 표본의 한계는 그대로 유지한다.
