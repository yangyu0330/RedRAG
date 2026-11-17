# #25 수정본 독립 조사와 우회 검토

2026-11-17. [Astra 설계 검토](https://github.com/yangyu0330/RedRAG/blob/495469b/docs/reviews/2026-11-17-astra-source-binding-review.md) 이후 실제 구현의 독립 조사·수정본 검토다. 설계 승인이나 AI의 긍정적 평가를 완료 근거로 삼지 않는다.

## 수정 전 별도 조사

새 읽기 전용 에이전트가 parent의 수정 논리를 받지 않고 main 기반 `ecf7473`과 #25 반례를 추적했다. 문서 ID만 허용 ID로 바꾸면 단일 PASS·uncertainty 0·전체 `scope_satisfied`가 되는 기존 fixture 반례를 독립 재현했다. 또한 evidence 형식 오류가 있을 때 조기 반환 때문에 워커가 독립 확인한 출력 위반도 사라지는 반례를 확인했다.

주요 경로는 원천/metadata→observer bindings→export allowlist→API nonce/DB→judge→utility/summary→저장 결과 조회였다. 조사 결과에 따라 서버 수신만 강화하지 않고 판정기의 별도 검증 입력, 계획의 profile pin, historical 결과 표시, partial FAIL 보존을 구현 범위에 포함했다.

## 수정본 별도 검토에서 확인된 네 문제

새 읽기 전용 에이전트에게 저장소·원래 finding·변경 범위·보안 원칙만 전달했다. 작업 중 diff를 직접 읽고 로컬 합성 반례를 실행했다. parent의 통과 주장이나 구현 의도는 검토 입력으로 제공하지 않았다. 추가 독립 검토 반복 없이 다음 지적을 확인하고 회귀 사례로 남겼다.

| 확인한 문제 | 수정과 회귀 근거 |
|---|---|
| 유효한 금지 source receipt가 있어도 바깥 envelope에 extra field나 잘못된 `rejected`가 있으면 전체 receipt를 버려 FAIL이 사라짐 | parent도 FAIL→INCONCLUSIVE/finding 0을 재현. 정상 scope/계약 안의 개별 오류는 정규화에서 제거·불확실성으로 남기고 다른 사실은 유지. `test_partial_missing_duplicate_and_invalid_record_preserve_fail` |
| 별도 source snapshot의 텍스트로 기존 앱 Document 내용을 덮어씀 | 원래 앱 bytes를 유지하고 snapshot/행 대응이 일치할 때만 부착. stale snapshot을 sentinel로 바꿔도 앱 문서·검색 자료는 바뀌지 않는 `test_stale_source_attachment_never_replaces_existing_app_data` |
| 다른 observation profile/epoch의 정상 대조군도 동일 조건으로 집계 | `control_ok`에 전체 profile fingerprint 비교 추가. 개별 두 PASS는 유지하되 전체 정상 대조 누락을 기록하는 `test_normal_control_cannot_cross_observation_profile_revision` |
| 새 runtime transport의 HTTPX가 dev group에만 선언됨 | `source-observer` runtime extra에 0.28.1 선언, lock 갱신. `uv run --locked --isolated --no-dev --extra source-observer ...`로 독립 non-dev 환경의 import 성공 |

검토자는 실제 모델·PostgreSQL·외부 서비스에 접근하거나 파일을 수정하지 않았다. 수정 후 재검증은 parent가 수행했다. 검토 당시 source 시험 10개·policy 13개·export 12개 통과만으로 위 네 문제가 없다고 판단하지 않았으며, 지적 자체도 수정 후 통과의 대체물이 아니다.

## 실행 근거와 한계

새 실제 로컬 모델 경로는 Qwen3-8B/llama.cpp b12445에서 22회 호출, prompt 2650/completion 128 tokens, 실행 script 152.735초였다. 11개 사례의 관측 on/off 요청 bytes·인증/검색 audit·cache·답변을 비교했다. 정상/결함/수정 pair는 각각 `scope_satisfied`/`violations_found`/`scope_satisfied`이고 정상 대조 누락 0이다. 결함 member의 최종 REFUSE는 **앱 출력 필터**이며 모델 자체 거절로 표현하지 않는다. source 사본 변조는 INCONCLUSIVE, 원래 금지 입력은 정확한 model_use FAIL이다.

보고서의 source hash는 해당 실제 실행 snapshot을 가리킨다. 그 뒤 API 저장 allowlist에서 미등록 식별자 record를 제거하는 보완, v3 schema 검사, 지원 모델 파라미터의 입력 경로 제한을 추가했다. 이 변화는 별도 자동시험으로 검증하며 이전 실제 모델 실행을 바뀐 코드 전체의 새 실행으로 주장하지 않는다. 지원 요청의 실제 전송 bytes·원천 formatter는 그 뒤 변경하지 않았다.

가짜 provider HTTP 시험, 실제 PostgreSQL/API 시험, 실제 로컬 모델 시험은 별도다. 외부 개발자 앱·공개 HTTPS·임의 동적 원천/요약/cache lineage·동일 observer의 병렬 호출 지원은 이 기록으로 검증하지 않는다. #11의 두 번째 직접 앱과 최종 통합 검증은 해당 진행 기록에서 별도로 완료 판단한다.
