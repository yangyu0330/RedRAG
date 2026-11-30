# 격리 공간 상태 제어 계약 redrag-state-control-1

[M3 #91](https://github.com/yangyu0330/RedRAG/issues/91) · [제품 설계](../PRODUCT_DESIGN.md#상태-변화와-미관찰-경로)

이 계약은 명시적으로 승인한 **소유 로컬 TLS 대상**의 격리 시험 공간만 제어한다. 일반 고객 앱에는 대상 측 adapter가 필요하다. 제품은 임의 코드·URL·문서 속 명령을 실행하지 않는다. 공개/사설망 runner·외부 개발자 연동 완료를 뜻하지 않는다.

## 등록과 실행

기존 `REDRAG_WEB_DATABASE_URL`, `REDRAG_WEB_APP_IDENTITY_URL`, `REDRAG_WEB_APP_CERT_FILE`, `REDRAG_WEB_VAULT_KEY_FILE`에 `REDRAG_WEB_APP_STATE_URL`을 추가한다. 상태 URL은 승인 identity endpoint와 같은 loopback TLS 포트다. 인증서와 정확한 경로에 바인딩한 지문을 저장한다. 리디렉션·프록시·압축은 사용하지 않으며 요청/응답은 각각 8 KiB 이내, 호출 deadline은 10초다.

```powershell
python -m redrag.service.web register-state-space <project> <target> <space> acl_revoke,cache_reset <credential-file> <readback-key-file>
python -m redrag.service.web state-recovery-worker --once
```

두 키 파일은 서로 다른 32바이트 원시 값이다. 제어 credential과 readback MAC 키를 각각 프로젝트·대상 vault에 암호화해 저장한다. 계정 토큰·관측 서명 키와도 분리해야 한다. 운영 설정/파일을 사용하며 키 자체를 CLI 인자나 이슈에 적지 않는다. 등록은 기존 대상과 vault 참조가 있어야 가능하다. 중복/충돌은 오류다.

F5/F6 시퀀스 준비에는 추가 `--effect-readback` 지원을 명시해 등록한다. 대상은 아래 동작별 실제 효과도 서명해야 한다. 기존 effect 없는 계약을 M3 시퀀스 준비 완료로 승격하지 않는다.

일반 실행기는 `StateControl.create()`에서 동작·identity/doc/version/fixture revision을 검증해 원장과 공간 잠금을 같은 트랜잭션에 쓴다. 현재 공통 동작은 `cache_reset`, `acl_revoke`, `fixture_insert`만 허용한다. 대상 adapter는 이보다 더 좁은 공간·계정·문서·슬롯 allowlist를 강제한다. `fixture_insert`를 지원한다고 일반 F3 자동 통합이 완료되는 것은 아니다. 기준 상태는 target-side snapshot의 opaque 참조와 digest로 보관하며 문서 원문·캐시 답변은 제품 DB에 넣지 않는다.

## HTTP 메시지와 readback

고정 URL에 POST JSON을 보내고 `Authorization: Bearer <credential의 hex>`를 사용한다. 서버는 이 credential을 일반 RAG 계정 인증으로 받아들이면 안 된다. 요청은 다음 필드만 가진다.

- `format`: `redrag-state-control-1`
- `scope`: `project_id,target_id,space_id,operation_id,restore_id,request_fingerprint`
- `action`: `inspect | apply | status | restore`
- `request`: 허용 동작과 고정된 `identity_id,doc_id,version,fixture_revision`
- `generation`: inspect 전에는 null, 이후 적용 generation
- `baseline`: inspect 전에는 null, 이후 `baseline_ref,baseline_digest`

요청 지문은 고정 request canonical JSON의 SHA-256이며 operation ID와 함께 대상 원장에 결속한다. 같은 ID의 다른 요청·범위는 충돌이다. inspect는 해당 ID의 기준 snapshot을 최초 1회 캡처하고 재요청에는 같은 snapshot을 돌려준다. snapshot 캡처는 ACL·캐시를 변경하지 않는다. status 역시 RAG 상태를 변경하지 않는다.

응답은 `{body,mac}`만 갖는다. body는 `format,scope,action,status,fence,baseline_ref,baseline_digest,current_digest`만 허용한다. status는 `absent | applied | restored | fenced`다. MAC은 `redrag-state-readback-1` ASCII, NUL, body canonical JSON 순서에 대한 HMAC-SHA256 hex다. canonical JSON은 key 정렬·ASCII escaping·쉼표/콜론 공백 없음·NaN 금지다. 알 수 없는 필드, 다른 scope/action/key, 잘못된 타입·MAC은 불명 상태로 남기며 원문 필드를 저장하지 않는다.

동작별 readback 확장은 정확한 `effect` 필드 하나만 추가로 허용한다. `acl_revoke`는 고정한 identity/doc/version과 실제 `allowed` Boolean, `cache_reset`은 실제 `cache_entries` 정수, `fixture_insert`는 실제 `slot_revision`이다. inspect의 effect를 DB 기준값에도 보관한다. effect 지원 대상으로 등록했는데 누락됐거나, applied 상태라도 ACL이 여전히 허용/캐시가 비워지지 않았으면 적용 확인을 거부한다. 복구는 원래 effect와 전체 snapshot digest 모두를 대조한다. 기대 정책은 이 readback과 독립적으로 등록한다.

## 원자성·fencing과 복구

대상은 snapshot/idempotency/fence 갱신과 실제 변경을 **같은 영속 트랜잭션**에 적용해야 한다. apply는 inspect의 fence보다 1 큰 generation을 쓴다. restore는 사전에 저장한 별도 restore ID와 적용 generation+1을 쓴다. 복구는 원래 요청이 아직 도착하지 않았어도 이를 영구적으로 fence해야 한다. 복구 뒤 늦은 apply는 거부하고, 중복 apply/restore는 변경 횟수를 늘리지 않아야 한다. lease 만료를 대상 적용 실패로 해석하지 않는다.

변경 전에 `sent`와 호출 이력을 PostgreSQL에 commit한다. 프로세스가 대상 응답 직후 죽어도 새 worker는 이전 operation을 조회해 복구하며 apply를 새 ID로 반복하지 않는다. 복구 응답을 잃으면 같은 operation/restore ID의 status로 확인한다. `restored` status, 원래 generation보다 새로운 fence, 기준 digest와 같은 현재 digest가 모두 확인돼야 공간 잠금을 해제한다. 실패·취소·응답 유실·복구 예산 소진은 공간을 잠근 채 남긴다.

일반 호출 예산(2–40)과 별도 복구 예약 예산(16)을 저장한다. 호출 시작·확인/불명·readback 이력은 모두 보존한다. 복구 예산이 끝나면 대상 운영자가 원장을 확인하고 지원 절차를 마련해야 하며 제품이 임의로 잠금을 해제하지 않는다. 웹의 복구 버튼은 소유권 확인 뒤 중단 요청을 저장하고 승인 worker를 호출한다. 활성 lease가 있으면 lease가 끝난 뒤 재확인한다.

복구 worker는 만료된 **같은 endpoint 지문**의 미완료 작업만 조회한다. 공간을 사용하는 시나리오 worker는 전체 상태 시퀀스 동안 lease를 유지해야 한다. 현재 공통 `apply`/`recover`는 단일 제어 작업 API다. F5/F6의 긴 시퀀스 lease 갱신·전파 대기는 별도 통합 단계에서 구현해야 한다.

시퀀스 기반 추가 API는 미리 저장한 operation ID로 `create`를 재호출해도 새 변경을 만들지 않는다. 같은 ID의 다른 계획은 충돌이다. lease 갱신은 현재 유효한 소유 토큰을 요구한다. `restored_check_pending`에서는 상태 복구 후 정상 대조·최종 readback까지 공간을 계속 잠그며, 그 사이 중단돼도 새 복구 worker가 같은 원장으로 확인할 수 있다. 긴 시퀀스 전체 worker는 [연결 작업 기록](STATE_SEQUENCES.md)의 진행 상태를 따른다.

## 검증과 신뢰 한계

`tests/test_state_control.py`는 격리 PostgreSQL, 실제 TLS 대상, 독립 SQLite 원장을 사용한다. 정상·중복·취소·전송 전 중단·실제 호출 예산 종료·기준/적용/복구 응답 유실·복구 실패·위조/오연결 readback·동시 생성·강제 프로세스 종료·lease 만료·늦은 apply와 소유자 웹 격리를 대조한다. lease 만료는 시험 operation의 시각만 앞당긴다. 실제 브라우저 근거는 `experiments/m3_state/results/browser-state-recovery.json`이다.

MAC은 등록된 관측자의 메시지 무결성을 확인한다. 악성 대상, 잘못 등록한 공간, 관리자가 별도 경로로 바꾼 ACL, 비원자적 target adapter의 진실성을 원격 증명하지 않는다. 합성 target의 추가 adapter 코드는 `experiments/m3_state/target.py`이며 제품 exporter·source-binding·judge를 사용하지 않는 자체 원장으로 실제 상태와 적용 횟수를 확인한다.
