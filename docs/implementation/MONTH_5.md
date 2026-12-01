# M5 AWS 시험 배포와 제3자 RAG 기술 검증

[고정 목표](../PRODUCT_CHARTER.md) · [실행 지시](M5_GOAL.md) · [추적 #99](https://github.com/yangyu0330/RedRAG/issues/99) · [진행](M5_PROGRESS.md)

기준 main `7c2c795fb554ae020f059e4602ed22b075f562b0`. 기존 checkout·미커밋 검토 문서 3개·`presentation/`·기존 DB/컨테이너/모델을 보존한다.

| 작업 | 이슈 | 수용 근거 |
| :-- | :-- | :-- |
| 제3자 앱 선정·설치·실제 F1/F2·F5/F6·수정 재검증 | [#100](https://github.com/yangyu0330/RedRAG/issues/100) | [앱 기록](M5_EXTERNAL_RAG.md), pin/patch·독립 관측 |
| 공개 Origin·대상별 HTTPS·신분/상태·CI·운영 통합 | [#101](https://github.com/yangyu0330/RedRAG/issues/101) | [배포](M5_DEPLOYMENT.md), 반례·회귀 |
| 무료 B0/B1/R 동등 조건 비교 | [#102](https://github.com/yangyu0330/RedRAG/issues/102) | [비교](M5_COMPARISON.md), 사전 manifest·전 시도 |
| 승인된 AWS HTTPS·전체 웹 흐름·장애·백업 복원 | [#21](https://github.com/yangyu0330/RedRAG/issues/21), #99 | [비용](M5_AWS_COSTS.md), [수용 표](M5_VALIDATION.md) |

현재: 제3자 앱 정상/결함/수정·반례, 개발 verdict replay와 로컬 배포 복원 리허설을 완료했고 #100/#102를 종료했다. 자원 생성 직전 [구체 구성·비용](M5_AWS_COSTS.md)에 대해 크레딧 우선·8시간·사용료USD1·예비현금1,000원을 승인받아 **AWS ARM64/공개 CA HTTPS 첫 배포**를 실행했다. 배포 SHA d37b874의 CI336/167.789초·skip0은 성공했다. [전체 수용 표](M5_VALIDATION.md)의 새 프로젝트·AWS 실제 RAG·장애/복원·정리와 이후 최종 main CI는 남아 있다. 공개 앱 사본의 기술 검증으로 [#10](https://github.com/yangyu0330/RedRAG/issues/10)의 외부 사람 사용 조건을 완료하지 않는다. 별도 Draft PR #19는 유지한다.
