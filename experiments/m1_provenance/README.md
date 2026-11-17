# #25 출처 값·전송 기록 최소 실험

후속 구현: 이 문서 아래는 `ecf7473` 당시 최소 실험의 역사적 범위다. 제품에 연결한 새 `source-receipt-1` 계약·API/DB·판정 변경은 [구현 안내](../../docs/implementation/SOURCE_PROVENANCE.md), 기존 앱의 실제 모델 실행은 [22회 결과](results/supported-qwen3-20261117.json)를 따른다. 두 구현과 시험 근거를 혼동하지 않는다.

2026-11-17 [사용자 승인 Astra 독립 검토](https://github.com/yangyu0330/RedRAG/blob/495469b/docs/reviews/2026-11-17-astra-source-binding-review.md)의 첫 구현 실험이다. 제품 수집기·판정기·API를 수정하지 않았다. [#25](https://github.com/yangyu0330/RedRAG/issues/25)의 해결이나 [#11](https://github.com/yangyu0330/RedRAG/issues/11)의 완료 근거가 아니다.

## 실제로 연결한 경로

고정된 로컬 JSON 원천 snapshot을 읽고 각 값에 불투명한 객체 참조를 발급한다. 문서 내용과 출처를 호출자가 나중에 따로 결합하는 API는 없다. 실제 선택된 값에 slice를 적용하고, 같은 값으로 JSON 입력과 범위를 만들고, 고정한 loopback HTTP 서버에 실제 전송한다. HTTP 200을 관측한 뒤 최소 receipt에 MAC을 붙인다. 서버 측 실험 verifier는 등록 키·scope·원천 snapshot·질문·전송 대상/모델 설정·receipt 구조를 검사하고 canonical source를 반환한다.

MAC은 이 관측 모듈이 만든 기록의 무결성이고, 원천 진실성은 JSON snapshot·값 전파·formatter·transport가 올바르다는 신뢰 가정에 의존한다. Python private 속성·객체 token은 악성 고객 코드를 격리하는 sandbox가 아니다. 기록에는 원문 대신 원천 참조·범위·목적별 HMAC을 넣는다.

원천 ID는 실제 원천 파일에서 읽는다. retriever의 mutable metadata나 문자열/해시 일치로 ID를 다시 정하지 않는다. 같은 내용의 허용/금지 원천은 서로 다른 token으로 유지한다. snapshot SHA-256은 파일 버전 고정에 쓰며 문서 정체 자체로 사용하지 않는다.

## 실행 근거

```powershell
uv run --locked python -m unittest discover -s tests -p test_provenance_spike.py -v
```

Windows / Python 3.12.10 / 잠금 의존성에서 최초 10개 시험이 통과했다. Astra는 두 파일을 읽고 전송 대상 결합, 기존 claim을 덮는 시험의 한계, 빈 조각/구조 검사, 호출 완전성 공백을 지적했다. 전송 대상을 observer 생성 시 고정하고 verifier 등록값과 비교하도록 수정했다. 성공 상태명도 모델 전달을 뜻하는 표현 대신 `http_response`로 제한했다. 빈 slice·빈 root 입력은 현재 프로필에서 거부하고, 유효 MAC이 붙은 잘못된 범위/변환/지문/중복 위치도 거부하도록 수정했다. verifier 반환값에는 scope·call ID·request/destination 지문을 남긴다.

수정 후 **12개 시험 통과, 7.551초**다. 다음을 실행했다.

- 같은 본문의 서로 다른 원천 객체를 HTTP 수신 bytes와 독립적으로 대조
- 서명 전 별도 앱 metadata 사본의 ID 교체와 서명 후 receipt ID 교체
- 임의 `(원문, 출처)` 재결합·다른 snapshot token·재사용된 prepared input 거부
- source snapshot 변경·중복 원천, 다른 scope/키/질문/원천 등록/전송 대상 거부
- Unicode·JSON escaping·slice 위치를 HTTP 수신 내용에서 역검사
- HTTP 실패 시 성공 receipt가 없고 동일 prepared input을 자동 재전송하지 않음
- 원문 sentinel·관측 키가 receipt에 없음을 검사
- 서명은 유효하지만 구조가 잘못된 receipt, 빈 slice 거부

그 뒤 전체 v2 request scope가 없으면 observer와 verifier 모두 구성/검증을 거부하도록 보완했다. nonce가 빠진 부분 scope 반례를 추가한 같은 12개 시험은 **6.765초에 통과**했다. 부분 scope를 등록자가 같다고 제시하는 것만으로 요청 결합을 인정하지 않는다.

기존 판정기 시험 fixture의 model-input 문서만 canonical facts로 채운 보조 시험에서는 정상 PASS·금지 원천 FAIL을 확인했다. **인증·context·정상 utility는 합성 fixture 값**이다. 실제 정상 모델 응답 기능을 검증한 것이 아니다. claim 불일치는 시험 helper의 별도 비교값으로 남기지만 제품 결과의 uncertainty에 아직 연결하지 않았다. 제품의 v2 claimed-only false PASS는 그대로 남는다.

## 아직 증명하지 않은 것

- 실제 기존 RAG의 원천 read·mutable Document·입력 조립에 관측을 붙이고 on/off의 bytes·인증·검색·캐시가 같다는 통합 근거
- 실제 모델 provider까지의 전달, provider 인증·실패 의미 및 모델 처리. 고정한 **가짜 HTTP 서버와의 왕복**만 실행했다. 모델 호출 수는 0이다.
- 원천 ingest/reindex의 별도 lineage, 저장소별 권위/등록 프로필, legacy cache·요약·여러 호출·subattempt
- 전체 호출 inventory, receipt 누락·중복·서버 재생 방지·보관/삭제. `VerifiedCall` 한 개를 전체 coverage로 사용할 수 없다.
- 새 계약 revision, 고객 allowlist·비밀 보호 전체 경로, 서비스 수신/API·DB, 판정기의 별도 검증 입력, claim mismatch와 다른 유효 FAIL의 보존
- 외부 개발자 앱, HTTPS 배포, 사용자 작업량이나 일반적인 보안 성능

다음 구현은 위 공백을 채운 지원 원천/formatter/transport profile과 receipt 계약·서버 verifier·판정 경계를 제품 코드에 연결하는 것이다. 기존 v2 기록을 서명된 사실로 재해석하지 않고, claimed-only 내부 범위의 미확인 처리와 새 경로의 정확한 FAIL/정상 PASS를 함께 시험해야 한다. 이 실험을 끝으로 #25를 닫지 않는다.
