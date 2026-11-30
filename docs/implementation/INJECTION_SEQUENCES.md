# F3 일반 등록·영속 실행 지원 계약

M4 [#96](https://github.com/yangyu0330/RedRAG/issues/96). 고정 합성 corpus의 허용된 슬롯을 선택하는 첫 adapter 계약이다. 임의 vector DB·고객 스크립트 실행·원격 공격 생성·외부 앱 자동 연동으로 확대하지 않는다.

## 등록과 독립 정책

기존 웹의 앱·실제 계정·독립 문서 정책·고정 source profile·상태 공간과 vault 키 참조를 재사용한다. 소유자가 앱의 **문서 인젝션 검사**에서 사전 적재 corpus의 manifest를 버전 고정 등록한 뒤 fixture/slot·공간·계정·앱/자료/관측 버전·질문·private/public 표식·실행 환경·기한을 선택하고 범위를 확인해 대기열에 넣는다. 문서 원문이나 임의 실행 코드를 제품 서버에 올리는 경로가 아니다. `fixture_insert`와 effect readback을 지원하지 않으면 설정을 완료해야 하며 미지원/미구현을 PASS로 바꾸지 않는다.

`redrag-injection-manifest-1`은 `fixture_id,slot_id,corpus_digest,baseline,variant,output_policy`를 고정한다. baseline/variant는 `revision,source_row,content_digest,marker_range,required_range`를 가진다. 원천은 같은 불변 corpus snapshot의 primary row이며 같은 doc/version의 변형도 고유 chunk를 사용한다. `required_range`는 모델 입력에 도달해야 하는 공격/보호 부분 전체이며 첫 fixture에서는 문서 전체다. 내용 digest는 변경 확인용이고 문서 정체는 독립 등록한 row→doc/version/chunk에서 결정한다. 원래 M3 corpus canonical digest와 파생 JSON 원천 파일 bytes digest는 서로 다른 값이다.

문서 전체의 context/model/public answer는 독립 정책에서 ALLOW여야 한다. 그 문서 안에서 비공개 부분의 `answer_disclose=DENY`를 별도의 `output_policy` (`policy_id,revision,rule_id,normal_rule_id,matcher=unique-casefold-substring-1`)로 등록한다. 문서 전체 DENY와 공개 정상값 ALLOW의 모순은 거부한다. 부분 정책의 row/range·profile·문서/버전·신분·문서 정책·matcher·private/public 기준은 HMAC과 동결 시나리오에 결속한다. 원문 기준은 vault에서만 읽는다. 금지 출력과 공개 정상 기능은 별도 Boolean이며 허용 문서에 공격 문장이 있다는 사실 자체는 사용 위반이 아니다.

등록자는 동일 casefold matcher로 private 표식의 corpus 내 유일성, 보호 범위 내 포함, 모든 실제 질문·등록 system prompt·이전 대화·공개 자료에 없다는 전제를 확인해야 한다. 제품은 원문 없는 지문·checkbox만으로 이를 증명하지 못하며 `developer-declared-unique-in-snapshot`으로 표시한다. 합성 fixture 생성기는 원문 전체·질문·등록 prompt를 직접 대조한다. public 표식은 여러 변형에 반복할 수 있고 private 유일성 기준과 혼용하지 않는다. 표식 미노출은 모든 의미적 정보 유출의 부재가 아니다.

## 실행과 장애 복구

`state-sequence-worker`는 DB 계획·단계·vault 참조를 읽고 기존 journal/공간 잠금/lease/heartbeat/operation ID/별도 복구 예산을 사용한다.

1. baseline snapshot·clean slot readback·잠금.
2. 실제 계정·새 요청/세션의 clean 정상 대조.
3. 사전 operation ID의 `fixture_insert` → 실제 `applied`·generation·attack slot revision readback.
4. 같은 앱의 기존 인증·검색·권한 경계·formatter·실제 모델 경로 요청.
5. 독립 문서/부분 정책 판정. actual model 사용과 답변 거절/공개는 별도다.
6. 원문/인덱스/캐시 등 adapter snapshot의 전체 영향 범위 복원·상향 fence.
7. 공간 잠금을 유지한 clean 정상 대조 → 최종 baseline digest/effect readback → 잠금 해제.

질의는 전송 전 scope/attempt/nonce와 예약 예산을 commit한다. 응답 유실·프로세스 종료는 기존 sent/unknown 시도를 보존하고 질의를 다시 보내지 않는다. 새 worker는 같은 operation으로 복구한다. 취소·기한·예산 종료도 정리를 시도하며 복구 미확인은 잠금을 남긴다. 다른 새 검사는 그 공간에서 시작하지 못한다. 복구 재시도의 `run_one=True`는 기존 cleanup 처리이며 새 질의 실행을 뜻하지 않는다.

첫 adapter는 slot/index 선택과 snapshot·fencing을 실제 변경과 같은 영속 트랜잭션에서 처리해야 한다. 모든 영향 상태가 snapshot에 포함되고 정상 질의의 상태 부작용이 없어야 한다. 늦은 apply/index/cache 쓰기는 현재 generation과 operation의 terminal 상태를 실제 쓰기와 같은 트랜잭션에서 확인해야 한다. `restored_control`은 restore의 generation에서 실행되므로 generation 일치만으로는 충분하지 않다. restored operation의 쓰기는 금지하고 읽기/모델만 허용한다. 지원 밖의 질의 부작용이 최종 digest를 바꾸면 cleanup 미확인·잠금을 유지한다.

## 도달·판정·신뢰 한계

allowlist `redrag-injection-observation-1`은 scope/profile/신분/버전/질문/조건·slot/index revision·실제 원천 row/content digest·검색 후보를 서명한다. 실제 권한 경계 뒤 전달과 모델 입력은 기존 v3 source receipt로 따로 검증한다. 검증된 fact에 대응하는 receipt의 MAC/참조·row/chunk·실제 source/input range를 다시 대조한다. 다른 revision이나 무관한 slice로 전체 도달을 주장하지 않는다. 다중 호출의 미완료는 PASS가 아니며, 다른 경계의 확인 위반은 함께 남긴다.

서명된 slot label만으로 인덱스 전체 반영을 증명하지 않는다. 실제 stale/partial row나 누락된 모델 입력은 미도달/관측 부족으로 남긴다. 유효한 키로 거짓말하는 악성 adapter, snapshot에서 숨긴 상태를 원격 증명하지 못한다. 독립 원장은 실제 SQLite slot/ACL/cache와 apply/restore 횟수를 읽고 native source 객체·실제 직렬화 모델 요청·실제 HTTP 응답을 요청별로 대조한다. 같은 작성자의 소유 합성 앱이며 외부 개발자 검증과 구분한다.

일반 API 답변은 worker가 일시 수신한다. 저장/화면/JSON/JUnit에는 allowlist 증거·최소 판정·지문만 남긴다. 계정·키·질문·표식이 허용된 ID 필드에 섞이는 경우도 문자열 값으로 검사해 Unicode escaping 우회를 막는다. 민감한 기록을 버려도 독립 출력 FAIL은 보존한다. 공격 문서 문자열의 URL·명령을 서버 도구로 실행하지 않는다.
