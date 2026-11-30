# M4 로컬 구현 지도

[고정 목표](../PRODUCT_CHARTER.md) · [실행 지시](M4_GOAL.md) · [추적 #95](https://github.com/yangyu0330/RedRAG/issues/95) · [진행](M4_PROGRESS.md)

기준 main `b6ce76538d734d762b9aae6114f508436df574eb`. 기존 checkout과 사용자 미커밋 검토 문서·`presentation/`을 보존한다.

| 순서 | 작업 | 완료 조건 |
| :-- | :-- | :-- |
| 1 | [#96](https://github.com/yangyu0330/RedRAG/issues/96) F3 전체 통합 | 일반 등록·동결 계획·영속 적재/readback·실제 RAG 도달·독립 정책·정상 대조·복구·장애 반례 |
| 2 | [#97](https://github.com/yangyu0330/RedRAG/issues/97) 사례·수정·비교 | F1~F6 원본 사실·증거·안내, 새 요청 재검사, 동일 조건/변경 사유·사례별 비교 |
| 3 | [#98](https://github.com/yangyu0330/RedRAG/issues/98) 보고서·CI | 버전 JSON/JUnit·필수 분모·위반/미완료 gate·프로젝트 제한 실행/조회·실제 로컬 CI |
| 4 | #95 수용 검산 | 실제 브라우저·격리 PostgreSQL·새 API/worker·정상/결함/수정·비밀 비노출·main 정확한 SHA CI |

M1~M3의 유효한 근거는 버전·출처를 명시해 재사용한다. 공개 HTTPS #21, 외부 개발자 자기 앱 #10, 동등 조건 비교 실험은 별도 후속이다.

위 네 작업은 [수용 표·실제 모델·브라우저·반례](M4_VALIDATION.md)와 main 구현 `613ca71dc1201a8f4613b774de72e15d64934cc0`의 [CI 306개 성공](https://github.com/yangyu0330/RedRAG/actions/runs/46459115503)을 근거로 완료했다. #96~98, 이어 #95를 완료 종료했다. 구현 뒤의 완료 문서 head도 원격 CI를 확인하며 최종 SHA/CI는 #95에 연결한다.
