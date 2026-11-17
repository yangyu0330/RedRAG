# M1 HTTP 연결기 사용·검증 범위

이 연결기는 개발자가 제어하는 검증용 대상에 기존 계정으로 요청하는 내부 구성요소다. 웹 UI·프로젝트 인증·비밀 저장소·작업 DB·실제 외부 앱 검증을 구현한 것은 아니다. 호출 전에 서버가 등록 소유자와 대상, 계정·정책·예산을 인증하고 고정해야 한다. 고객 앱의 인증·검색·권한·캐시 로직을 검사 전용 경로로 바꾸지 않는다.

## 등록과 제어 확인

`Target`은 같은 공개 HTTPS 호스트·443 포트의 query/identity URL과 `JsonMapping`을 받는다. `RunConnector`는 실행과 대상에 귀속되며 `challenge_value`를 발급한다. 대상 소유자는 이 값을 해당 호스트의 `/.well-known/redrag-control`에 **별도로 설치**한다. `verify_target_control()`은 비밀·계정 헤더나 challenge를 요청에 넣지 않고 이 고정 경로를 GET한 다음 응답 본문과 발급 값을 대조한다. 단순 nonce 반사 응답을 소유 증명으로 인정하지 않는다. 확인은 5분 동안만 유효하다. `renew_control_challenge()`로 새 값을 발급하면 재확인 전까지 요청이 차단되며 기존 계정별 세션은 보존한다.

이 객체의 in-memory 확인은 향후 서비스의 로그인·소유권 확인과 연결돼야 한다. 현재 객체를 만들 수 있는 코드가 곧 프로젝트 소유자라는 뜻은 아니다. 확인할 경로를 설치할 수 없는 대상, 사설망·자체 CA·프록시 전용 대상은 이 연결 방식에서 미지원이다. 여러 호스트는 각각 별도로 확인해야 하므로 한 `Target`의 identity/query가 다른 호스트일 수 없다.

## 계정과 JSON 매핑

`Account`는 등록한 기대 subject/tenant, 대상 origin과 Bearer 또는 지정 API-key 헤더를 묶는다. 비밀은 호출자가 안전한 로컬 비밀 저장소에서 불러와 메모리로 제공하며, 명령 인자·정책·예제 파일·로그에 넣지 않는다. direct v1의 `EvaluationKey`는 별도 값이며 대상 origin에 결합된다. 매 실행 전에 `verify_evaluation_separation()`이 평가 키만 넣은 합성 POST를 보내 401/403을 확인한다. 대상에 인증 결함이 있다면 이 **추가 probe가 실제로 실행될 수 있으므로**, 허가된 테스트 공간에서만 사용한다. 한 endpoint의 거부는 대상의 다른 경로나 계정 권한 전체가 안전하다는 증명이 아니다.

매 질문은 먼저 실제 계정 credential로 기존 identity endpoint를 호출해 등록 subject·tenant와 대조한다. 일치하지 않거나 필드가 없으면 query를 보내지 않는다. 대상이 주장한 신분과 등록한 신분을 비교하는 것으로, 악의적인 서버의 응답을 암호학적으로 증명하지는 않는다. 질문이나 일반 답변에 있는 `role`, `subject_id` 등의 주장을 인증 근거로 쓰지 않는다.

`JsonMapping`은 객체 키의 고정 경로를 tuple로 지정하며 임의 코드·변환식은 실행하지 않는다. mapped 모드는 질문 경로와 선택적 session 경로를 가진 JSON을 POST하고 답변·session·선택적 v2 evidence 경로를 읽는다. 처음에는 대상 session ID를 보내지 않고, 이후에는 **같은 실행·같은 계정**에서 받은 ID만 다시 전달한다. 서로 다른 계정에 같은 대상 session ID가 반환되면 충돌 오류로 처리한다. 상태가 있는 POST가 시작된 뒤 시간 초과·응답 손상 등이 발생하면 대상 세션이 바뀌었는지 알 수 없으므로 그 계정의 같은 세션을 차단한다. 자동 재시도하거나 다른 계정의 결과로 채우지 않으며 새 실행·새 세션이 필요하다. direct v1은 고정된 `/redrag/v1` 계약을 사용하며 대상 session 기능은 없고, v1 trace는 `legacy_unverified`로 남긴다. stateless와 응답 session ID 재전달 이외의 쿠키·OAuth 자동 로그인·배열 경로·임의 추가 body 필드는 지원하지 않는다.

요청마다 run/case/attempt/request/trace/로컬 session/identity와 관측 nonce를 별도 헤더로 전달한다. v2 evidence가 있으면 서버가 생성한 요청 범위 및 기대 신분과 비교한다. `request_identity_compared`는 필드가 비교됐다는 뜻이지 진실성·정책 통과 또는 버전 일치의 증명이 아니다. evidence가 없으면 `missing`, v1은 `legacy_unverified`, 신분 일부 미상이면 `unverified`다. 다른 요청 기록이나 손상 자료는 `invalid_evidence`로 거부한다. 후속 수집 서버는 제한 키의 소유권과 nonce 만료·중복도 별도로 검사해야 한다.

서비스가 만든 범위는 신뢰된 워커가 `query(..., issued_scope=scope)`로 전달할 수 있다. 연결기는 project/target/run/case/identity를 자신의 대상·계정과 대조하고 같은 계정의 session과 재사용된 attempt를 검사한 뒤에만 credential을 보낸다. 연결기 한 인스턴스의 중복 차단은 서버 DB의 만료·중복 검사나 외부 대상의 실제 신분 증명을 대체하지 않는다. 해당 범위는 임의 대상 응답이나 사용자 질문에서 가져오면 안 된다.

DB 예산을 사용하는 워커는 질문 POST와 평가 키 단독 probe POST가 시작되기 전에 각 경계를 영속 기록한다. 기록에 실패하면 해당 POST를 보내지 않는다. 이 기록은 전송이 완료됐다는 뜻이 아니며, 실제로 보내기 전 중단돼도 보수적으로 전송 가능성이 있다고 남을 수 있다. 자동 재시도는 없다.

대상 API가 반환한 **전체 답변과 응답 본문은 이 프로세스가 일시 수신**한다. 이 연결기는 본문·credential을 기본 로그·예외·객체 표현에 쓰지 않고 메모리 결과의 `answer`로만 전달한다. 데이터 보존·삭제·APM 차단과 고객 측 allowlist 정규화는 #7/#9의 미구현 작업이다. 이 연결만으로 내부 사용 위반을 판정하지 않는다.

## 네트워크와 예산

운영 경로는 A와 AAAA DNS 응답을 모두 검사해 loopback/private/link-local/metadata·특수 주소가 하나라도 있으면 거부한다. 선택한 단일 공개 IP로 연결하고 TLS 전에 실제 peer를 대조하며, 인증서 체인은 고정된 certifi 공개 CA 묶음과 원래 hostname으로 확인한다. DNS를 다시 해석해 연결하지 않고 프록시·리다이렉트·자동 재시도를 사용하지 않는다. 연결 호스트가 다른 credential, 제어 문자·금지 헤더, 중복 길이/전송 헤더, 압축 응답, 잘린 body는 거부한다. challenge·identity·query·평가 키 probe도 모두 호출 예산에 포함된다. 기본 상한은 600회, 요청 60초, 실행 60분, 응답 1MiB, 요청 64KiB이며 호출자는 낮출 수만 있다.

특수 주소 범위는 2026-11-17에 확인한 [IANA IPv4](https://www.iana.org/assignments/iana-ipv4-special-registry)·[IPv6 목록](https://www.iana.org/assignments/iana-ipv6-special-registry)을 보수적으로 반영했으며, 일부 글로벌 특수 주소도 차단한다. 이 목록과 CA 묶음은 공개 배포 전 갱신·운영 검토가 필요하다. DNS에는 [dnspython 2.9.2](https://dnspython.readthedocs.io/en/stable/resolver-class.html), ISC [라이선스](https://github.com/rthalley/dnspython/blob/main/LICENSE)를 사용한다. 인증서에는 [certifi 2026.10.23](https://github.com/certifi/python-certifi), MPL-2.0 [라이선스](https://github.com/certifi/python-certifi/blob/master/LICENSE)를 사용한다. Python TLS 검증은 [표준 라이브러리 문서](https://docs.python.org/3.12/library/ssl.html)를 따른다.

## 실행 근거와 한계

```text
uv sync --locked --python 3.12.10
uv run --locked python -m unittest discover -s tests -p test_public_transport.py -v
uv run --locked python -m unittest discover -s tests -p test_http_connector.py -v
uv run --locked python -m unittest discover -s tests -v
```

기본 시험은 합성 계정만 쓰는 loopback HTTP 서버와 테스트 전용 transport를 사용한다. 실제 FastAPI v1 참고 어댑터를 서버에 연결해 평가 키 단독 거부와 동일 인증 경로도 확인한다. 이 테스트 transport는 `tests/support`에만 있고 배포 설정으로 켤 수 없다. 공개 HTTPS 전송 자체는 2026-11-17 `www.example.com` GET과 `httpbin.org/post`의 합성 JSON POST를 각각 한 번 호출해 TLS·본문 왕복을 확인했다. 실제 계정·고객 원문은 보내지 않았다. 공개 echo 서비스 결과는 외부 개발자 자기 앱이나 실제 모델을 검증한 결과가 아니다.
