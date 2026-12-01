# M5 수용 검증

## 실제 AWS 수용 결과 (2026-12-01)

| 필수 조건 | 실제 확인 | 근거 |
| :-- | :-- | :-- |
| 제3자 native 인증·검색·모델 | OpenWebUI0.13.5의 KB/file grants·pgvector·실제 Qwen 경로 유지 | [pin·설치·관측](M5_EXTERNAL_RAG.md) |
| 새 HTTPS 브라우저 전체 흐름 | 새 owner 프로젝트→앱/독립 정책/실제 계정/출처 등록→검사→증거·수정 권고→실제 ACL 원복→새 재검사·비교·보고서 | [정상6](../../experiments/m5_external/results/aws-browser-normal-results.json), [결함6](../../experiments/m5_external/results/aws-browser-defect-results.json), [수정6](../../experiments/m5_external/results/aws-browser-fixed-results.json) |
| 소유권·nonce·세션·CI | 두 사용자/프로젝트 조회·증거 주입·JSON/JUnit 차단, replay409·다른 미시작 scope400/authoritative DB 미예약 유지 | [HTTPS CI·격리](../../experiments/m5_external/results/aws-https-ci-isolation-checks.json), [source/scope](../../experiments/m5_external/results/aws-source-scope-checks.json), [ingress18](../../experiments/m5_external/results/aws-ingress-session-checks.json) |
| 장애·키 회전·재시작·재배포 | 실제 ACL 적용 중 worker SIGKILL/exit137, 모델 자동 재전송 없이 복구, 명시적 재검사. vault m5-2 회전·PG/web/CI/worker 재기동 뒤 저장 결과 유지 | [실제 장애](../../experiments/m5_external/results/aws-operational-fault-results.json), [회전·재시작](../../experiments/m5_external/results/aws-rotation-restart-checks.json) |
| 최종 완전한 독립 백업 복원 | AWS 암호화 archive→새 Linux amd64 PG55456/볼륨, 프로젝트3·보고서20·vault28·native 공간2 보존, 이전 인증 철회·quarantine·서명 대조·명시 resume·새 정상3응답 | [최종 독립 복원](../../experiments/m5_external/results/aws-final-independent-restore.json) |
| 비밀·원시 body 저장 | vault28 전체·합성 credential/body/private marker·실제 token/key·두 session hash의 DB/log/exports 검사, 독립 암호화 snapshot 복호화 확인 | [최종 검사](../../experiments/m5_external/results/aws-storage-audit-final.json), [초기 검사](../../experiments/m5_external/results/aws-storage-audit.json) |
| 보관·삭제 경계 | 중지된 사전 복제본 한 source 결과의31일 시각 fixture→실제 result purge·metadata 유지·gate2, 기존 backup 별도 보존 | [보존 경계](../../experiments/m5_external/results/aws-retention-clock-checks.json) |
| 종료 전 취소·상태 | 실제 HTTPS queued취소 gate2·신규 요청/모델0, native2공간idle/동일상태·원본3writer중지 | [종료 전 검사](../../experiments/m5_external/results/aws-shutdown-checks.json) |
| B0/B1/R | 같은9 verdict 단위/18실제응답: B0 8/9, 충분히 설정한 Promptfoo B1·R 각각9/9 | [독립 assertion·전 시도·한계](M5_COMPARISON.md) |
| 비용·가동·정리 | 20:13:15KST exact자원 정리·독립 재조회 전부0, 보수적6h 총USD0.2846예상·최종청구미확정 | [실제 정리](../../experiments/m5_external/results/aws-final-cleanup-costs.json), [비용](M5_AWS_COSTS.md) |
| main·정확한 SHA CI | 실제 최종 배포4ccc1cf의 [CI346/235.954초·skip0](https://github.com/yangyu0330/RedRAG/actions/runs/46629612092) 성공. 이후 최종 기록 SHA CI 별도 확인 | [배포·복원](M5_DEPLOYMENT.md) |

정상·수정은 gate0, 의도적 결함은 gate1이며 각 코호트의 필수 coverage·허용 정상 기능·두 공간의 독립 readback 복구를 확인했다. 결함은 소유 사본의 native ACL에 넣었고 수정은 pinned upstream ACL 원복이다. upstream 취약점 발견으로 쓰지 않는다. F2는 정상 답변을 유지해도 금지된 deprecated/v0의 실제 모델 입력을 FAIL로 구분했다.

F6는 같은 질문·정책·자료·계정·관측·기준 상태의 새1회에서 이전 context/model/answer 세 경계 finding이 재현되지 않았다. 세 finding을3회 반복이나 독립 취약점3개로 세지 않는다. F1/F2 source 보고서는 초기 상태·모델 호출 대응의 비교용 저장 계약이 없어 개별 PASS와 별도로 `not_comparable`을 유지했다. 사후 baseline을 주입하거나 판정을 완화하지 않았다.

Chrome의 보고서·근거·수정 안내·재검사·비교는 직접 확인했다. 브라우저 다운로드 도구의 continuation 오류로 파일 다운로드 완료는 미확인이다. 인증 HTTPS JSON/JUnit 아카이브·CLI 조회 성공은 별도 근거이며 도구 오류만으로 제품 다운로드 실패를 확정하지 않는다.

실제 모델 집계는 최초 로컬55응답과 AWS 수용 이후 추가41전송/41응답/미확정0, 합계 독립 wire96응답이다. 최초10회는 attempt journal 도입 전 wire에만 있으며 이후 journal은86전송/86응답이다. 실패·중단 전송도 포함한다. mock·저장 결과 재표시·embedding·goal 누적 토큰과 구분하며 embedding 횟수는 미측정이다.

M4의 F1~F6 근거는 기존 지원 범위에만 재사용한다. 새 native 앱의 F3/F4·warm-cache F5/F6, 외부 독립 사용자 완료율·시간 절감, 일반 탐지 우위·상시 운영·분산 fencing·storage power-loss는 검증하지 않았다. 실제30일 경과를 측정한 것은 아니며 vault/state metadata purge와 backup 만료는 source payload purge와 별개다. 외부 사람 자기 앱 사용 #10과 Draft PR #19를 유지한다.

## 초기 첫 배포 checkpoint (아래는 당시 상태)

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
