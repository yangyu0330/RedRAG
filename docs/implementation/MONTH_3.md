# M3 로컬 구현 지도

[고정 목표](../PRODUCT_CHARTER.md) · [실행 지시](M3_GOAL.md) · [추적 #90](https://github.com/yangyu0330/RedRAG/issues/90) · [진행 기록](M3_PROGRESS.md)

기준 main은 `9b9f6c4`다. 현재 checkout과 기존 미커밋 검토 파일·`presentation/`을 보존한다. M2의 #23은 표시 설정 복구 경로이며 ACL·캐시 복구의 근거로 확대하지 않는다.

| 순서 | 작업 | 완료 근거 |
| :-- | :-- | :-- |
| 1 | #27 이월 F1/F2·F4 | 일반 등록한 소유 로컬 앱의 정상·실제 결함·수정과 독립 경계 대조, 허용 기능 유지 |
| 2 | [#91](https://github.com/yangyu0330/RedRAG/issues/91) 공통 상태·복구 | PostgreSQL 사전 원장·공간 잠금·기준값·동일 ID·대상 status/fence, 유실·프로세스 중단·복구·지연 적용, 소유자 웹 |
| 3 | [#92](https://github.com/yangyu0330/RedRAG/issues/92) F5 | 실제 대상 공유 캐시 준비·계정 전환·hit/출처·현재 정책·정상 기능·정리·같은 조건 재검사 |
| 4 | [#93](https://github.com/yangyu0330/RedRAG/issues/93) F6 | 문서 ACL 회수·readback·단조 대기·같은 신분 새 세션·stale 결함·수정·복구 |
| 5 | [#94](https://github.com/yangyu0330/RedRAG/issues/94) F3 고정 fixture | 버전·hash·고유 표식·정상 대조·실제 도달·위반 관측·삽입/복원 계약 |
| 6 | 수용 검산 | 웹·새 worker·소유권·누락/오연결·실제 모델·main SHA CI·이슈 정리 |

M4의 일반 F3 자동 적재·도달·복구 통합, 공개 전 HTTPS #21 및 외부 개발자 자기 앱 #10은 후속이다. 내부 합성 앱은 외부 개발자 검증이 아니다. 완료하지 않은 단계는 이 지도만으로 완료 처리하지 않는다.
