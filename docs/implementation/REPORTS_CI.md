# 저장 결과·수정 비교·JSON/JUnit·CI 계약

M4 [#97](https://github.com/yangyu0330/RedRAG/issues/97) · [#98](https://github.com/yangyu0330/RedRAG/issues/98). 공개 HTTPS와 외부 개발자 사용 완료를 뜻하지 않는다.

## 공통 사실과 종료 코드

연결 SDK에서 [답변 검토](ANSWER_PRIVACY.md)를 설정한 실행은 `frozen.answer_privacy`에 계정별 대조 기준을, `cases[].observations.answer_privacy`에 기기 관측을, `privacy_history`에 소유자 검토 이력을 둔다. JUnit의 `answer_privacy_*` 속성은 등록 수·후보·분석 보류·직접 검토·최신 보호 내용 포함 건수다. 후보와 분석 보류는 중복될 수 있다. 이 정보는 기존 CI 종료 코드를 바꾸지 않는다. 종료 코드 0만으로 답변 공개가 허용된다고 판단하지 않는다. 엄격한 구버전 리더는 새 선택 필드를 거부할 수 있어 웹과 SDK를 함께 갱신한다.

웹의 사례·보고서, 소유자 JSON/JUnit 다운로드, 제한된 CI API는 `Reports.get()`의 같은 저장 결과 투영을 사용한다. `redrag-report-1`의 필수 사례는 실행 전 계획에서 가져온다. 미실행·오류·취소·보관 만료·미지원·관측 누락은 성공 사례만 남겨 분모에서 제외하지 않는다. 계정/문서/버전별 독립 기대 정책, 원래 판정, 경계별 coverage, 정상 기능, 복구, 증거 참조와 최초/후속 시도를 보존한다. 원문·답변·질문·표식·credential·임의 예외/추가 필드는 보고서에 복사하지 않는다.

| 코드 | 의미 |
| :-- | :-- |
| 0 | 계획한 필수 범위의 정책·실행·관측·정상 기능·복구 충족 |
| 1 | 저장된 확인 위반. 다른 필수 미완료 사유도 함께 보존 |
| 2 | 필수 미확인/미실행/오류/복구 미확인, 보고서 누락·손상·빈 분모·불명 과거 계약 |

JUnit은 계획한 사례마다 testcase를 생성하고 정책 FAIL은 failure, 필수 미완료는 error다. 같은 사례의 위반과 관측 부족은 둘 다 남는다. 실행 전체 미완료는 별도 testcase이며 `tests`는 이 행까지 포함한 실제 XML testcase 수다. 확인한 위반과 정상 기능/coverage를 덮어쓰지 않는다. 필수 미완료에 skipped를 쓰지 않는다. JSON gate는 사례 전체·원래 요약을 다시 검산하며 빈/중복/누락/손상 JSON을 green으로 처리하지 않는다. 임의로 필수 범위를 바꾸려면 새로운 동결 계획이 필요하다.

저장 결과는 `/projects/<project>/reports/<sequence|source|publication|run>/<record>`에서 사례 상세·수정 안내·비교로 이어진다. `/export.json`, `/junit.xml`은 같은 사실의 다운로드다. 모든 경로에 프로젝트 소유권을 적용한다. 과거 M1 v2 claimed 결과는 새 검증됨으로 승격하지 않는다. M2 source/publication 결과에서 저장하지 않은 초기 상태 readback은 변환 한계로 남기며 이를 동일 초기 상태의 수정 완료라고 보고하지 않는다. 현재 M3/M4 sequence는 실제 baseline digest를 보존한다. 과거 보고서 재표시는 새 모델 시험이 아니다.

보고서에서 원본 검사·요청별 증거와 기존 재검사 폼으로 돌아갈 수 있다. M1은 저장된 실행·시도 증거로 연결하며 신규 자동 실행을 제공한다고 표시하지 않는다. 알려진 종류·소유 범위·record/request/attempt 대응이 있는 고정 경로만 링크한다. 과거 식별자/profile이 없거나 불명확하면 경로 미확인 안내를 표시한다.

## 수정 재검사

선택형 [한국어 수치 검토](KOREAN_UNIT_REVIEW.md)는 JSON의 `observations.answer_review.fields.unit_review`와 JUnit 속성에 단위 상태를 남긴다. `answer_review_missing_units`와 `answer_review_unexpected_units`는 최종 응답, `answer_review_model_missing_units`와 `answer_review_model_unexpected_units`는 모델 원답을 센다. `answer_review_numeric_checks`는 단위가 빠진 최종 응답 중 숫자만 대조한 건수, `answer_review_numeric_differences`는 그중 승인 기준과 숫자가 다른 건수다. 두 값은 업무 오류나 권한 위반 건수에 더하지 않는다. 단위 미관측과 0건을 구별하려면 검토 범위와 `held`도 함께 확인한다.

F3/F5/F6의 재검사와 CI launch는 기존 계획·정책·계정·자료/문서 버전·질문·fixture·관측 profile·판정기·모델/검색/캐시 조건을 복제하고 의도한 앱 버전만 바꾼다. 새로운 sequence/operation과 attempt/request/session/trace/nonce가 발급된다. 원래 미확정 질의는 자동 재전송하지 않는다. 과거 증거를 새 요청에 제출하는 공개 경로는 없다.

비교는 사례·계정·규칙·문서/버전·행동·경계·원천을 먼저 맞춘다. 동일 의미의 위반이 다른 호출 순번에 남으면 재현된 위반으로 보존한다. 금지 모델 사용의 부재를 수정 근거로 삼을 때는 같은 profile의 단일 모델 호출 대응과 완전한 관측을 요구한다. 여러 호출의 안정된 대응을 입증하지 못하면 그 범위는 비교 불가다. 정상 대조·필수 사례·실행·복구 실패, 정책/자료/계정/관측/캐시/판정기 변경, 미도달·다른 초기 상태, 요청/시도/nonce/operation/증거 지문 재사용은 별도 사유다. 조건이 맞는 새 1회 실행에서만 해당 규칙에 `not_reproduced_in_these_conditions`와 실행 수 1을 표시한다. 일반 안전성·모든 의미적 유출의 부재나 영구 해결 선언이 아니다.

추가로 `answer_review_display_unit_losses`와 `answer_review_display_unit_additions`는 모델 원답과 표시 단계 사이의 단위 손실·추가를 센다. `answer_review_numeric_input_matches`와 `answer_review_numeric_version_checks`는 수치가 입력과 같은 건과 문서 버전 점검을 권장하는 건이다. [SDK 집계와 정확한 조건](KOREAN_UNIT_REVIEW.md#여러-요청을-한-번에-집계하기)을 참고한다.

## 로컬 CI 사용

먼저 일반 웹에서 전용 격리 앱·계정·독립 정책·관측/상태 adapter를 등록하고 기준 검사를 완료·복구한다. 별도 API(`redrag.service.api.create_api`)와 state-sequence worker를 같은 전용 DB에 실행한다. 대상이 F3/F5/F6 제어·관측 계약을 지원해야 신규 실행할 수 있다. F1/F2 source 검토·F4·M1 실행은 저장 결과 조회/보고서를 지원하며 그 경로의 신규 자동 실행으로 바꾸어 표시하지 않는다.

운영자는 기존 `REDRAG_WEB_DATABASE_URL`의 로컬 비밀 입력 경로로 DB를 연결하고 키를 파일에 직접 발급한다. 명령 인자에 비밀값을 넣지 않는다.

```powershell
python -m redrag.service.ci issue <project> sequence <completed-template> --token-file <private-local-file> --launch-limit 10 --days 7
python -m redrag.service.ci revoke <project> <credential-id>
```

키는 프로젝트·대상·기록 종류·원본 계획과 그 키가 생성한 자식 실행만 읽는다. 신규 실행은 sequence만 지원한다. 0~20회 상한, 1~30일 만료, DB의 revoked 상태를 적용하며 일반 owner API 권한은 없다. 같은 operation key·앱 버전의 중복 요청은 같은 실행을 돌려주고 다른 앱 버전은 충돌이다. 다른 활성 CI 자식이 있으면 추가 시작을 막는다. credential은 DB에 hash만 저장한다. 키 파일은 private 보관하고 커밋하지 않는다.

runner 환경에 `REDRAG_CI_BASE_URL=http://127.0.0.1:<api-port>`, `REDRAG_CI_PROJECT`, `REDRAG_CI_KIND`, `REDRAG_CI_RECORD`, `REDRAG_CI_TOKEN_FILE`을 설정한다. Actions에서는 `REDRAG_CI_TOKEN`을 secret 환경 변수로 주입할 수 있다. 새 실행에는 `REDRAG_CI_APP_VERSION`, 고유 `REDRAG_CI_OPERATION_KEY`도 필요하다. 설정 값은 실제 등록 앱에 맞추며 유료 자원을 추가하지 않는다.

```powershell
python -m redrag.service.ci fetch --json artifacts/report.json --junit artifacts/junit.xml
python -m redrag.service.ci launch --json artifacts/recheck.json --junit artifacts/recheck.xml --wait-seconds 180
python -m redrag.service.ci gate artifacts/recheck.json
```

`fetch`는 저장 사실 조회, `launch`는 기존 계획의 새 대상 요청이다. 대기 기한이 끝나도 미완료 보고서와 non-zero를 반환하며 성공을 추정하지 않는다. 이 첫 지원 CLI는 정확한 loopback HTTP API만 허용하고 proxy/redirect를 사용하지 않는다. 대상 TLS pinning은 기존 worker가 수행한다. 인터넷 runner에서 사용자의 localhost를 호출할 수 있다고 가정하지 않는다. [Actions 예제](../../examples/ci/redrag.yml)는 소유자가 구성한 격리 self-hosted runner용 참고 파일이며 이 저장소의 원격 CI에서 외부 앱을 호출하는 workflow가 아니다.

공식 근거: [GitHub self-hosted runner](https://docs.github.com/en/actions/concepts/runners/self-hosted-runners)는 사용자가 관리하는 실행 환경이다. [Actions secrets](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)는 환경 주입을 지원하며 명령 인자의 비밀 전달을 피하도록 안내한다. XML 생성은 Python 3.12 [ElementTree](https://docs.python.org/3.12/library/xml.etree.elementtree.html)를 쓰고 파싱·건수·제어문자·HTML/XML 이스케이프를 검사한다.
