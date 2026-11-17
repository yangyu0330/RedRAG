# M1-06 고객 측 evidence 전송 경계

관련 작업은 [#7](https://github.com/yangyu0330/RedRAG/issues/7), 선행 수집기는 [#6 / PR #16](https://github.com/yangyu0330/RedRAG/pull/16)이다. 이 단계는 고객 프로세스 안의 정규화와 제한된 HTTPS 전송 경계를 구현한다. 실제 RedRAG 서비스 수신기·DB·인증 HTTPS 배포까지 검증한 것은 아니다.

## 데이터 경로

1. 고객의 기존 인증·검색·입력 조립·모델 transport 훅이 [M1-05 수집기](M1_05_OBSERVER.md)에 원문과 출처 관계를 프로세스 내부에서 전달한다. 수집기는 문서 ID·버전·청크, 문자 위치, 프로젝트 키 HMAC과 단계 사건으로 구성된 v2 evidence를 생성한다. HMAC은 익명성 보장이 아니다.
2. `ExportPolicy`는 해당 attempt를 위해 별도로 신뢰한 project/target/run/attempt/request/trace/session/identity/nonce, 신분과 버전, 고객 측에서 등록한 문서 참조·호출 ID·HMAC 키 개정·선택적 marker ID를 받는다. 이 목록은 evidence payload에서 자동으로 신뢰하지 않는다. 전송 자격증명을 포함해 고객 프로세스가 아는 비밀값을 `forbidden_values`로 전달한다. 비밀값을 CLI 인자·로그·예외 문자열에 넣지 않는다.
3. `normalize_evidence`는 plain JSON 자료를 제한된 크기의 독립 snapshot으로 복사하고, 알려진 비밀을 필드와 직렬화 결과에서 검사한다. native v2 스키마의 허용 필드·순서·scope 관계와 신뢰한 참조의 일치를 검사하고 등록하지 않은 필드나 식별자를 거부한다. 오류가 나면 고정 오류 코드만 반환하며 raw 자료로 재시도하지 않는다. 누락·미상 근거는 누락·미상 그대로 남긴다.
4. `EvidenceExporter`는 검증된 JSON 바이트만 명시적으로 제공한 `EvidenceHttpsSink`에 한 번 넘긴다. HTTPS sink도 직접 호출을 포함해 같은 정책으로 JSON을 재검사하고, 별도로 허용한 origin과 credential을 결합한다. 공개 HTTPS/443의 DNS·실제 peer·TLS hostname 확인, 리다이렉트 차단과 1회 호출 예산은 [HTTP 연결기](HTTP_CONNECTOR.md)를 재사용한다. 실패나 타임아웃 뒤 자동 재전송하지 않는다. `handed_to_sink`와 2xx 응답은 이 전송의 응답이지 서버 측 인증·DB 영속화의 증거가 아니다.

연결 코드의 모양은 아래와 같다. 변수들은 신뢰된 고객 측 설정과 해당 실행의 연결 코드에서 준비하며, 예제는 독립 실행 가능한 서비스가 아니다.

```python
from redrag.observer.export import EvidenceExporter, ExportPolicy
from redrag.observer.https_sink import EvidenceHttpsSink

policy = ExportPolicy(
    trusted_scope=issued_scope,
    trusted_identity=expected_principal,
    trusted_versions=run_versions,
    registered_sources=customer_source_ids,
    registered_calls=run_call_ids,
    registered_key_versions={fingerprint_key_version},
    registered_markers=registered_marker_ids,
    forbidden_values=(evidence_token, fingerprint_key, *test_account_tokens),
)
sink = EvidenceHttpsSink(evidence_endpoint, evidence_token, policy, permitted_origin=trusted_service_origin)
status = EvidenceExporter(policy, sink).export(evidence)
```

이번 지원 범위의 등록 식별자는 최대 128자의 공백 없는 ASCII opaque ID (`A-Z`, `a-z`, `0-9`, `_ . : @ / -`)다. 원본 시스템의 다른 식별자는 고객 측에서 안정적인 opaque ID로 대응해야 하며, 대응하지 못하면 전송을 거부한다. 원문이나 비밀을 식별자로 삼지 않는다. 정규화기는 한 evidence 본문 최대 1 MiB, 이벤트 각각 64 KiB, 개수 1,024개까지 허용하지만 현재 HTTPS 전송은 연결기 예산에 따라 **전체 요청 64 KiB 이하**만 지원한다. 제한 초과 시 잘라서 정상으로 바꾸지 않는다. URL-safe credential은 32~256자여야 하며 실제 발급 시 충분한 난수와 프로젝트별 범위가 필요하다.

비밀 탐지는 **고객이 전달한 알려진 값의 정확한 일치**를 검사한다. 알려지지 않은 비밀, 변환·분할한 비밀, 민감한 식별자 전체를 자동으로 찾아낸다는 약속이 아니다. ID 등록과 비밀 목록은 고객 프로세스의 신뢰된 연결 코드에서 관리해야 한다. 악의적으로 허위 HMAC·출처를 만들거나 통제 밖 sink가 별도 데이터를 보내는 행위는 이 경계가 증명하거나 막지 못한다. 고객의 기존 OTel exporter도 RedRAG 전용 sink와 별개다.

## 아직 연결되지 않은 운영 경계

- 배포된 RedRAG evidence API와 이 HTTPS sink의 실제 연결, 서버 인증·프로젝트 소유권, 서버가 발급한 nonce의 영속 중복 방지는 #9에서 구현하고 검증해야 한다. 한 인스턴스의 1회 제한은 서버 측 재전송 방지의 대체물이 아니다. 허용 origin과 endpoint는 신뢰된 설정에서 제공해야 하며 evidence payload가 결정하지 않는다.
- 기본 계획은 정규화 증거 30일, 별도 선택한 원문·답변 증거 7일 보관과 사용자 삭제 지원이지만, 이 브랜치에는 DB 보관·삭제나 백업 삭제가 구현돼 있지 않다.
- 계측 최소화와 **일반 API 답변 수신은 다른 경로**다. RedRAG 워커가 일반 API를 직접 호출하면 전체 답변을 일시 수신할 수 있다. body 로그·APM 차단, 처리 후 최소 저장과 보관·삭제는 API/worker/DB 종단에서 구현·시험해야 한다. 고객 측에서 답변을 가리는 직접 어댑터는 제공한 표식·식별 범위 밖의 의미적 유출을 판정하지 못한다.

## 검증과 재현

```powershell
uv run --locked python -m unittest discover -s tests -p test_evidence_export.py -v
uv run --locked python -m unittest discover -s tests -p test_https_evidence_sink.py -v
uv run --locked python -m unittest discover -s tests -v
```

합성 비밀을 auth header·prompt·document·중첩 metadata·exception·모델 API 응답에 두고, 허용하지 않은 필드와 등록되지 않은 ID, 다른 project/target/attempt/nonce, 잘못된 순서, 크기 초과·순환 객체, sink 실패와 병행 중복 전달을 시험한다. 합성 RAG+fake 모델에서 원문 표식은 내부 모델 요청에, 응답 표식은 앱이 받은 답변에 있었지만 loopback 수신기의 정규화 evidence에는 자격증명·prompt·document·응답 표식이 없었다. 해당 합성 실행의 표준 출력·오류에도 응답 표식이 없었으며, 실제 워커 로그나 DB 저장에 대한 검증은 아니다. HTTPS sink의 origin 혼입·credential body 혼입·리다이렉트·실패 후 재시도도 반례로 확인한다.

2026-11-17 코드 `a0aa08e`의 [실제 공개 HTTPS 단일 호출](../../experiments/m1_export/results/httpbin-https-20261117.json)은 합성 evidence와 즉석에서 만든 폐기용 토큰만 사용해 무료 상태 endpoint에서 HTTP 204를 받았다. 이 서버는 RedRAG 인증·저장을 제공하지 않으며 고객 정보나 실제 credential은 보내지 않았다. 재현은 `uv run --locked python -m experiments.m1_export.probe_https --output '<new-result.json>'`이다. 실제 모델·고객 앱·RedRAG 배포 API·worker·APM·DB의 종단 시험은 아니다.
