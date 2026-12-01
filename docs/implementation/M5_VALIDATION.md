# M5 수용 검증

[작업 지도](MONTH_5.md) · [진행](M5_PROGRESS.md)

| 필수 조건 | 현재 상태 | 필요한 근거 |
| :-- | :-- | :-- |
| 제3자 앱 pin·원래 인증/검색/모델 | 로컬 기술 검증 완료 | [Open WebUI pin/실제 native 계정·wire](M5_EXTERNAL_RAG.md) |
| F1/F2·F5/F6 정상/결함/수정·반례 | F1/F2/fresh-F6 완료 | cohort03/04/05, 정상 기능·coverage·state17/concurrency7/inventory16 |
| 공개 HTTPS 전체 웹 흐름 | 첫 기동·공개 CA 확인, 전체 흐름 미완료 | [AWS 첫 배포](../../experiments/m5_external/results/aws-initial-deployment.json), 새 브라우저 프로젝트는 남음 |
| 소유권·nonce·세션·비밀/원문 | HTTPS ingress/session18개 통과, 나머지 미완료 | [실제18/18](../../experiments/m5_external/results/aws-ingress-session-checks.json), 프로젝트 간 nonce/원시 body sentinel은 남음 |
| 재시작·장애·분리 백업 복원 | 로컬22개 통과, AWS 미완료 | [실제 pg_dump/새 DB 복원·UID10001 기동](M5_DEPLOYMENT.md) |
| B0/B1/R 동등 조건 | 개발 verdict replay 완료 | [동일9단위, B0 8/B1 9/R9, 독립 assertion·전 시도](M5_COMPARISON.md) |
| 비용/가동·정리/잔존 | 승인·실제 가동 중, 정리 미완료 | 8h/USD1/예비1,000원·22:38:24 KST 기한·청구 미확정 |
| main·정확한 최종 SHA 원격 CI | 배포/기록 SHA 성공, 최종 미완료 | d37b874 CI336/167.789초와 a881a978 CI336/231.196초·skip0, 최종 SHA 별도 확인 |

M4의 [유효 근거](M4_VALIDATION.md)는 기존 F1~F6 지원 범위의 재사용 근거다. 새 AWS·외부 앱 실행으로 세지 않는다. #10의 외부 사람 참여·사용성은 별도 공개 전 후속이다.

이 초기 AWS checkpoint에서 로컬 실제 모델 응답55회, embedding 수 미측정, **AWS 신규 VM1/EBS12GiB/일반 IPv4 1개**이며 AWS 경유 추가 모델 호출0이다. 전체 로컬 회귀333/616.675초·skip0과 후속 trial guard 모의3개, 배포 SHA의 원격 CI336/167.789초·skip0을 통과했다. AWS 공개 CA·서비스 첫 기동·별도 outsider HTTPS 프로젝트/cookie를 확인했다. [실행 전 manifest](../../experiments/m5_external/results/aws-acceptance-manifest.json)로 새 모델 전송60회 상한과 실패/중단 포함 조건을 고정했다. 새 owner 프로젝트 전체 브라우저 흐름·AWS 경유 실제 RAG·격리/재사용·배포 sentinel/복원·종료 비용은 아직 수용하지 않았다.
