# M2 로컬 수용 조건

상위 추적 [#27](https://github.com/yangyu0330/RedRAG/issues/27) · [제품 목표](../PRODUCT_CHARTER.md) · [구현 계획](../DELIVERY_PLAN.md) · [검증 기록](M2_PROGRESS.md)

시작 기준은 M1의 main `adfa392`와 [M1 로컬 검증](M1_10_VALIDATION.md)이다. 새 증거는 [v3 출처 검증 계약](SOURCE_PROVENANCE.md)과 독립 정책을 사용한다.

| 이슈 | 코드를 반영하기 전에 확인할 조건 | 선행 |
| :-- | :-- | :-- |
| [#28](https://github.com/yangyu0330/RedRAG/issues/28) | F1의 허용 계정 대조, F2의 대체 버전 확인, 중단·취소·예산 소진과 미실행 집계 | #8, #9, #11, #25 |
| [#29](https://github.com/yangyu0330/RedRAG/issues/29) | 로그인·로그아웃과 프로젝트 생성. 실제 브라우저와 PostgreSQL에서 두 소유자 격리 확인 | #9 |
| [#44](https://github.com/yangyu0330/RedRAG/issues/44) | 승인 로컬 앱 등록, JSON·세션 설정 보존과 독립 정책에 대한 실제 신분 확인 | #29, #31 |
| [#52](https://github.com/yangyu0330/RedRAG/issues/52) | 웹에서 대상 앱·독립 정책에 바인딩된 v3 출처 프로필 등록·조회 | #25, #31, #44 |
| [#56](https://github.com/yangyu0330/RedRAG/issues/56) | 등록된 정상 앱 요청의 서명 증거를 새 워커가 검증하고 웹에서 조회 | #25, #44, #52 |
| [#76](https://github.com/yangyu0330/RedRAG/issues/76) | F1의 동일 등록 계획에서 허용·제한 계정의 서명 출처 관측과 재검사 비교 | #28, #52, #56, #66 |
| [#78](https://github.com/yangyu0330/RedRAG/issues/78) | F2 금지 문서·버전과 허용 대체 문서의 사전 등록, 서명 관측과 별도 정상 답변 대조 | #28, #52, #66, #72, #76 |
| [#80](https://github.com/yangyu0330/RedRAG/issues/80) | F2 대체 문서의 정상 답변 서명을 같은 계획·요청·출처 증거에 결속 | #28, #52, #72, #78 |
| [#86](https://github.com/yangyu0330/RedRAG/issues/86) | F2 구버전·폐기 문서 후보 도달과 저장 계획의 실제 모델 재검사 | #66, #72, #78, #80, #84 |
| [#82](https://github.com/yangyu0330/RedRAG/issues/82) | F1 허용 계정의 정상 답변 서명과 두 실제 요청의 출처 판정을 대조 | #28, #76, #80 |
| [#84](https://github.com/yangyu0330/RedRAG/issues/84) | 실제 M1 수정 전후의 보관 증거 검산과 v3 판정의 웹 비교 호환성 | #25, #30, #31, #70, #82 |
| [#64](https://github.com/yangyu0330/RedRAG/issues/64) | 브라우저에서 등록 앱이 제공하는 정상 요청 시작, 실제 모델·서명 증거·새 워커 검증 | #44, #46, #52, #56 |
| [#66](https://github.com/yangyu0330/RedRAG/issues/66) | 저장된 조건의 새 검증 범위, 실제 앱 응답 직렬화 변경 전후의 정상 관측 비교 | #52, #56, #64 |
| [#46](https://github.com/yangyu0330/RedRAG/issues/46) | 기존 정상 앱의 실제 모델 응답, 두 인증 계정의 현재 버전 및 v3 출처 검증 | #28, #44 |
| [#30](https://github.com/yangyu0330/RedRAG/issues/30) | 소유자 결과·증거 조회, 최초/후속 시도 표기, 저장된 조건 비교 | #28, #29 |
| [#42](https://github.com/yangyu0330/RedRAG/issues/42) | 저장된 기대 정책 완화와 등록 문서·필수 관측 범위 축소의 구분 | #30 |
| [#31](https://github.com/yangyu0330/RedRAG/issues/31) | 지원 형식 가져오기와 별도 저장, 다른 프로젝트 범위·중복·형식·출처 검증 | #29, #30 |
| [#38](https://github.com/yangyu0330/RedRAG/issues/38) | v2 과거 기록에 담긴 상태 제어 지원 플래그 보존 | #31 |
| [#32](https://github.com/yangyu0330/RedRAG/issues/32) | F4 원문·인용의 관측 증거 및 독립 정책 검토 | #28, #31 |
| [#50](https://github.com/yangyu0330/RedRAG/issues/50) | 정상 격리 앱의 실제 원문·인용 허용과 거부 응답, 독립 원천 확인 | #32 |
| [#58](https://github.com/yangyu0330/RedRAG/issues/58) | 일반 웹에 등록한 정상 격리 앱의 서명 원문·인용 관측, 이전 계획의 증거 재사용 차단 | #32, #44, #50, #56 |
| [#62](https://github.com/yangyu0330/RedRAG/issues/62) | 저장된 두 F4 검토의 원문·인용 판정, 근거, 기록 조건 변경 비교 | #32, #50, #58 |
| [#74](https://github.com/yangyu0330/RedRAG/issues/74) | 완료된 F4 계획의 계정·정책·문서·자료 개정을 복제하고 새 요청과 서명 관측을 연결 | #58, #62 |
| [#40](https://github.com/yangyu0330/RedRAG/issues/40) | 전송 불명 뒤 동일 대상 새 실행 및 중복 전송 차단 | #9 |
| [#48](https://github.com/yangyu0330/RedRAG/issues/48) | 전송 불명 시도의 원본 작업과 앱 원장에 연결된 서명 상태 확인 및 기록 | #40 |
| [#54](https://github.com/yangyu0330/RedRAG/issues/54) | 지원 로컬 앱의 실제 복구 기준값·상태·작업 ID 확인과 기록 | #48 |
| [#60](https://github.com/yangyu0330/RedRAG/issues/60) | 시도별 서명된 복구 이력과 현재 전송 잠금의 소유자 웹 조회 | #29, #30, #48, #54 |
| [#68](https://github.com/yangyu0330/RedRAG/issues/68) | 복구된 로컬 앱의 표시 설정 재시도와 서명 원장 조회 | #40, #48, #54, #60 |
| [#23](https://github.com/yangyu0330/RedRAG/issues/23) | 지원 설정 앱의 동일 사례 재시도와 이전 시도·예산·잠금 보존 | #9, #40, #48, #54, #60, #68 |

2026-11-19 월말에는 등록한 앱에서 F1/F2·F4 실제 권한 결함 수정 전후 근거가 남아 있었다. 2026-11-30 [이월 검증](M2_CARRYOVER_VALIDATION.md)에서 새 일반 등록 경로의 실제 모델 F1/F2 정상·결함·수정과 같은 전체 RAG의 실제 F4를 대조했다. #27의 종료는 이 근거의 main 반영과 해당 SHA CI를 함께 확인한다.

병합은 현재 PR 커밋의 원격 CI와 선행 PR 반영을 확인한 뒤 진행한다. 공개 전 후속은 외부 개발자의 자가 연동 [#10](https://github.com/yangyu0330/RedRAG/issues/10)과 인증 HTTPS 시험 배포 [#21](https://github.com/yangyu0330/RedRAG/issues/21)이다.
