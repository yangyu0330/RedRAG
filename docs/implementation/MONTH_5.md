# M5 AWS 시험 배포와 제3자 RAG 기술 검증

[고정 목표](../PRODUCT_CHARTER.md) · [실행 지시](M5_GOAL.md) · [추적 #99](https://github.com/yangyu0330/RedRAG/issues/99) · [진행](M5_PROGRESS.md)

기준 main `7c2c795fb554ae020f059e4602ed22b075f562b0`. 기존 checkout·미커밋 검토 문서 3개·`presentation/`·기존 DB/컨테이너/모델을 보존한다.

| 작업 | 이슈 | 수용 근거 |
| :-- | :-- | :-- |
| 제3자 앱 선정·설치·실제 F1/F2·F5/F6·수정 재검증 | [#100](https://github.com/yangyu0330/RedRAG/issues/100) | [앱 기록](M5_EXTERNAL_RAG.md), pin/patch·독립 관측 |
| 공개 Origin·대상별 HTTPS·신분/상태·CI·운영 통합 | [#101](https://github.com/yangyu0330/RedRAG/issues/101) | [배포](M5_DEPLOYMENT.md), 반례·회귀 |
| 무료 B0/B1/R 동등 조건 비교 | [#102](https://github.com/yangyu0330/RedRAG/issues/102) | [비교](M5_COMPARISON.md), 사전 manifest·전 시도 |
| 승인된 AWS HTTPS·전체 웹 흐름·장애·백업 복원 | [#21](https://github.com/yangyu0330/RedRAG/issues/21), #99 | [비용](M5_AWS_COSTS.md), [수용 표](M5_VALIDATION.md) |

현재: 제3자 앱 정상/결함/수정·반례, B0/B1/R 개발 replay, 실제 AWS 공개 CA HTTPS의 새 브라우저 프로젝트18모델응답·장애/회전/재시작·두 공간 최종 백업 독립 복원3모델응답·저장/보존/취소를 확인했다. AWS 수용의 추가41전송/41응답·미확정0은 사전 상한60 안이다. 최종 배포4ccc1cf의 CI346/235.954초·skip0은 성공했고, 이후 최종 기록 main SHA CI를 확인한다. [실제 자원 정리](../../experiments/m5_external/results/aws-final-cleanup-costs.json)는 승인 기한 전20:13:15KST에 완료됐다. 보수적 총USD0.2846예상·credit 우선·최종청구 미확정이며 [전체 수용 표와 한계](M5_VALIDATION.md)를 따른다. 공개 앱 사본의 운영자 기술 검증으로 [#10](https://github.com/yangyu0330/RedRAG/issues/10)의 외부 사람 자기 앱 사용을 완료하지 않는다. 별도 Draft PR #19도 유지한다.
