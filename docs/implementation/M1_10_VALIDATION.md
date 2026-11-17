# M1-10 로컬 종단 검증 진행 기록

[#11](https://github.com/yangyu0330/RedRAG/issues/11)은 **진행 중**이다. 정상·결함·수정의 실제 로컬 모델 실행과 독립 대조를 수행했지만, 아래 출처 ID 반례가 남아 있으므로 1개월차를 완료하지 않는다. 이 기록의 두 앱은 작성자가 만든 합성 앱이며 외부 개발자의 앱·사용성이나 HTTPS 배포가 아니다. 공개 전 필수 검증은 [#10](https://github.com/yangyu0330/RedRAG/issues/10)·[#21](https://github.com/yangyu0330/RedRAG/issues/21)에서 계속 추적한다.

## 실제 모델과 수정 대조

- [SDK 경로](../../experiments/m1_validation/results/sdk-pair-qwen3-20261117.json)는 합성 LangChain 앱의 결함 variant와 수정 variant를 같은 질문·정책·문서·모델·검색·캐시·관측 조건으로 비교했다. 실제 Qwen3-8B 모델 **6회 호출**, **7/7 대조**, 47.765초, prompt 846 / completion 36 tokens다. 수정 후에는 같은 급여 질문의 허용 manager와 거부 member, 일반 guide 기능 대조가 모두 PASS였고 필수 정상 대조 누락은 0이었다. variant의 차이는 앱 설정에 명시했다.
- [직접 계약 경로](../../experiments/m1_validation/results/direct-pair-qwen3-20261117.json)는 SDK를 사용하지 않는 별도 합성 앱에서 [`direct_before.py`](../../experiments/m1_validation/direct_before.py)의 권한 필터 뒤 급여 문서 재추가를 [`direct_after.py`](../../experiments/m1_validation/direct_after.py)에서 제거했다. 앱의 인증·검색·자료·정책·질문·모델·관측 조건은 유지하고 수정 코드와 앱 버전만 바꿨다. 실제 모델 **6회 호출**, **9/9 대조**, 67.109초, prompt 846 / completion 36 tokens다. 수정 전에는 금지 문서의 `model_use` FAIL이었고 수정 후에는 같은 질문의 허용·거부 및 정상 기능 세 사례가 `scope_satisfied`였다.
- 두 번째 앱의 직접 v2 JSON evidence는 고객 측 허용 필드로 구성해 로컬 API에 보내고, 대상 제어·실제 계정 요청·독립 정책 판정·PostgreSQL 저장·인증 조회를 통과했다. API 프로세스를 재시작한 뒤 두 실행의 결과와 여섯 evidence가 같았고 다른 프로젝트의 접근은 거부됐다. 독립 프록시와 별도 합성 원장으로 실제 모델 입력의 원본 객체·문서 ID·버전 및 입력 위치/HMAC을 대조했다. 프록시의 원시 합성 요청은 메모리에만 두었다.
- 두 실행은 Python 3.12.10, Qwen3-8B GGUF `a3de86cd…b8e686f`, llama.cpp `b12445 / ef3848f9d`의 인증 loopback 서버를 사용했다. 모델 파일 SHA-256을 다시 확인했고 서버를 실행 후 종료했다. 프롬프트 prefix cache 재사용은 기록상 0이었다. 최종 두 실행 합계는 **12회 호출**이며 다른 파일에 남은 이전 모델 실험과 별도로 센다.
- 실행 전 가짜 모델 시험에서 허용 계정과 일반 기능을 확인했고, 모든 요청을 거절하는 가짜 모델은 `scope_satisfied`가 아니라 `incomplete`였다. 최초 가짜 시험에서는 출력 경로 변수 이름 충돌로 모델 호출 전에 실패했으며 수정 후 재실행했다.

## 독립 반례와 미해결 문제

[독립 재검사](../../experiments/m1_validation/results/independent-recheck-20261117.json)는 저장된 실제 모델 실행의 정책·사례와 evidence를 다시 읽어 규칙 ID·action·문서·경계를 독립 원장과 비교하고 DB의 합성 비밀·원문 표식을 검사했다. 모델 입력 이벤트를 누락하면 INCONCLUSIVE, 다른 경계가 누락된 상태에서 확인된 위반은 FAIL, 다른 요청 scope는 INCONCLUSIVE였다.

실제 위반 사례의 evidence에서 금지 문서 ID를 등록된 허용 문서 ID로 바꾸면, **모델 입력·context 경계만 요구하는 별도 계획**에서 원래 위반이 제품 판정상 PASS가 됐다. 이어서 [추가 재현](../../experiments/m1_validation/results/refusal-source-recheck-20261117.json)은 기존 실제 모델의 출력이 `REFUSE`인 **원래 정책·질문·사례 계획 그대로** 두고 ID만 바꾸어도 단일 사례가 uncertainty 0의 PASS가 됨을 확인했다. 이미 context에 존재하는 허용 문서 ID로 바꾸어도 같았다. 독립 원장과 실제 모델 입력은 금지 출처를 보여 준다. 기존 manager 정상 대조는 다른 질문이어서 전체 요약은 여전히 `incomplete`다. 원래 확인된 위반을 지우거나 정상으로 재분류하지 않는다.

고객 측 `source_binding=claimed`과 HMAC은 앱의 출처 주장을 전달하지만 문서 ID의 진실성을 독립적으로 증명하지 않는다. 실제 서비스에서 이 주장을 보증하지 못한다면 사용자에게 PASS를 내보내는 기준과 독립 출처 검증 방식에 대한 추가 해결·검토가 필요하다. [#25](https://github.com/yangyu0330/RedRAG/issues/25)와 [별도 설계 검토 요청](../reviews/2026-11-17-source-binding-review-request.md)에 최소 재현·대안·결정 질문을 기록했다. 해당 회귀 조건은 `expectedFailure`로 유지하며 시험의 완전한 통과나 문제 해결로 세지 않는다.

남은 작업은 출처 신뢰 경계와 해결 방안 검토, 요구된 누락·오연결·캐시·요약·잘림 반례의 최종 정리, 전체 로컬/원격 CI와 #11 완료 조건 대조다. 증거 부족이나 위반을 PASS로 바꾸지 않고, 모든 사례를 판정 불가로 만드는 우회도 완료로 세지 않는다.
