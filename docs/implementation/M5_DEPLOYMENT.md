# M5 HTTPS 배포와 복구

[작업 #101](https://github.com/yangyu0330/RedRAG/issues/101) · [실제 수용 #21](https://github.com/yangyu0330/RedRAG/issues/21). 로컬 구현/리허설 후 **AWS HTTPS 첫 배포를 실행했고 전체 수용은 진행 중**이다. 실제 시험 주소는 `https://3.238.32.167`, 이미지 릴리스 SHA는 `d37b874975858a1e97057d920183021edca42465`다. [초기 실제 근거](../../experiments/m5_external/results/aws-initial-deployment.json)는 후속 최종 수용/정리 근거와 구분한다.

공개 ingress의 origin/신뢰 proxy/Secure session/CSRF와 사용자 등록 target의 egress DNS·실제 peer·TLS·제어 확인을 분리한다. 기존 loopback 시험 연결의 fingerprint와 저장 결과를 보존한다. DB·관리·모델 포트는 공개하지 않는다.

## 구성과 준비 명령

deploy/m5/Dockerfile은 digest 고정 Python3.12·Docker CLI와 uv0.9.30/locked service 의존성을 사용한다. 전용 dockerignore로 src/pyproject/uv.lock만 build context에 포함한다. prepare.py는 새 Linux 디렉터리에 root-owned file-only DB/vault/backup keys와 compose/Caddy를 생성한다. 서비스 UID10001·read-only FS·cap drop·no-new-privileges, 운영 ops만 Docker socket을 갖는다. PG는 비superuser 앱 role, loopback55451과 read-only cluster identity grant를 사용한다. app worker는 단일 프로세스 지원이다.

AWS 생성은 aws_trial.py plan→사용자의 구체 승인→watchdog/create→status 순서다. 앱 준비 전 mark-deployment를 기록한다. 승인 전 plan만 AWS 읽기를 수행한다. immutable launch payload, 첫 부팅 기한/egress, partial creation reconciliation은 [비용 계획](M5_AWS_COSTS.md)을 따른다. bootstrap.sh는 승인된 절대 기한과 origin을 받는다. certificate.sh는 pinned Certbot5.10의 IP/shortlived 플래그를 사용한다. 실제 공개 CA 발급은 승인 후에만 수행한다. source archive/릴리스 SHA를 instance에 기록하며 AWS credential을 VM에 복사하지 않는다.

로컬 watchdog은 ready/run/deadline/PID를 ignored 상태 파일에 기록한다. 절대 기한에 종료를 요청한 뒤 각 AWS timeout에 남은600초 예산을 전달해 VM terminal·알려진 EBS IDs 부재·publicIP 미연결·exact SG/key 부재까지 확인한다. 잔존/통신/소유권 불명은 완료로 표시하지 않고 단계와 고정 오류 분류를 남긴다. 만료 전에는 독립 복원 증거가 필요하며, 승인된 만료 삭제는 손상된 receipt 때문에 막히지 않는다. [실제 watcher 교체](../../experiments/m5_external/results/aws-watchdog-replacement.json)는 새 대기/생존을 확인한 뒤 이전 정확한 프로세스만 종료했다. 종료 동작의 모의 반례8개와 [실제 exact filter 읽기](../../experiments/m5_external/results/aws-cleanup-filter-check.json)를 구분한다. 최종 AWS 삭제는 아직 미실행이다.

실제 Ubuntu24.04/aarch64·Docker29.1.3·Compose2.40.3에서 build/migrate/서비스 기동을 확인했다. source archive SHA256는 `e6be0c17ad297853be1890cd01c2a2ea1260f501ac141dfe598633290c80c2ca`이고 VM에서도 대조했다. Let's Encrypt YE1 IP SAN 인증서는 공개 trust store로 검증했으며 초기 만료는 2026-12-07 21:00:26 GMT다. 인증서 수명과 승인된 VM 가동 기간은 별개다. VM/EBS는 2026-12-01 **22:38:24 KST 이전**에 정리한다.

Windows 운영자는 ignored trial locator의 경로를 `deploy/m5/remote.py --directory`에 전달한다. pin은 AWS 인증 console fingerprint↔ED25519 scan을 대조하며 이후 SSH/SCP/tunnel은 strict known_hosts만 사용한다. run은 root0600 임시 script로 완전히 전달한 뒤 stdin을 닫아 실행한다. 임의 원격 stdout은 보호된 로컬 로그에만 보존한다. owner/outsider 암호와 독립 backup key도 stdout에 표시하지 않고 보호된 ignored 파일로 직접 받는다.

배포 후 별도 outsider 테스트 계정의 일반 HTTPS client로 [ingress/session18개](../../experiments/m5_external/results/aws-ingress-session-checks.json)를 확인했다. 쿠키 재로딩 harness 실패와 재검증은 [전 시도](../../experiments/m5_external/results/aws-ingress-attempts.json)에 보존한다. owner 실제 브라우저·프로젝트 간 source/nonce·worker/원시 body sentinel 전체 흐름을 이 부분 검사로 대신하지 않는다.

## 공개 경계

WebIngress는 canonical HTTPS Host/X-Forwarded-Proto와 loopback peer만 신뢰하고 Forwarded/X-Forwarded-Host를 거부한다. Caddy가 이를 덮어쓰며 앱의 proxy_headers는 꺼져 있다. Secure/HttpOnly/SameSite strict/Path=/의 __Host cookie, 정확한 Origin의 unsafe 요청, HSTS/CSP를 사용한다. 공개 로그인은 global60/min·username5/min의 PG window와 동시 KDF2개를 제한한다. 임의 upstream 예외는 고정 오류만 돌려준다.

PublicConnections는 query/identity/normal/state의 불변 mapping·단일 origin·서로 다른 경로와 target scope를 결속한다. 별도 well-known 제어값을 운영자가 설치한 후에만 credential을 보낸다. 제어 검증12회/5분·유효5분, worker는 자동 갱신하지 않는다. 같은 host의 최대12개 독립 token을 허용한다. public DNS의 모든 주소·실제 peer·공개 CA·443·redirect/proxy/retry 금지를 기존 PublicHTTPS로 검사한다. public state/injection 실행 기한은180초다.

Caddy의 /m5/* 및 제어 경로는 인증된 로컬 native RAG SSH tunnel로 전달하며 Cookie/Set-Cookie를 제거한다. /v1/ci/*만 CI upstream으로 전달한다. legacy owner API 전체를 공개 proxy로 노출하지 않는다. trusted public HTTPS 시험은 아직 하지 않았다.

## drain·백업·복원·키 회전

deployment CLI의 migrate/readiness/add-user/reset-user/등록/worker/drain/backup/restore/rewrap/reconcile/resume을 사용한다. 비밀은 파일 또는 로컬 getpass로만 전달한다. register-state는 drain 상태에서만 가능하며, 결과로 받은 최신 enrollment 원장은 DB 밖 로컬에 보존한다. tombstone을 포함한 고정 scope이며 알 수 없는 다른 host를 자동 발견하지 않는다.

drain은 파일 flag와 PG exclusive admission lock으로 새 예약/claim/apply를 막고 기존 cancel·상태 복구는 허용한다. claim의 create/detail/lease는 한 PG transaction이다. backup은 실제 대상 PG의 cluster identity와 loopback port를 대조하고 admission/vault locks 아래 원래 pg_dump를 수집한다. **dump8MiB/암호화 archive16MiB** 지원, pipe 수집 중 상한을 적용한다. AES-GCM 외부 암호화에 DB dump와 vault keys를 함께 넣고 별도의 backup key는 독립 로컬에 보존한다.

restore는 **새 빈 DB**에서만 single-transaction pg_restore를 실행한다. DB를 바꾸기 전에 새 attempt/dump digest intent를 atomic rename+parent fsync로 기록한다. 사용자·소유권은 유지하되 모든 세션/비밀번호/legacy owner/CI credential/control proof를 철회하고 같은 transaction에 sanitation marker를 기록한다. intent·baseline·DB marker가 모두 일치해야 다음 단계로 갈 수 있다. 중간 실패는 quarantine을 유지하고 새 깨끗한 DB에서 재시도한다. 오래된 인증을 되살리는 rollback을 하지 않는다.

실제 AWS backup을 받을 별도 로컬 Linux 환경은 `.venv/Scripts/python.exe -m experiments.m5_external.aws_restore prepare --directory <ignored-trial-directory>`로 준비했다. 고정 배포 archive에서 build한 amd64 image와 새 전용 볼륨/PG55455를 사용하며 기존 이름이 있으면 덮어쓰지 않는다. [준비 근거](../../experiments/m5_external/results/aws-independent-restore-preparation.json)의 application schema는 empty다. **아직 실제 AWS backup/키를 이 환경에 가져와 복원한 것은 아니며**, 백업·현재 native readback·인증 철회·quarantine/reconcile/resume의 실제 검증을 추가해야 한다.

기존 web/CI/worker·native 관리자 쓰기를 운영자가 중단하고, 독립 최신 enrollment와 서명된 nonce/readback으로 모든 declared native space의 현재 baseline·digest·generation·effect를 검산한다. 복원 DB에 기록이 없는 operation B도 current inventory에 남으면 차단한다. writers-file은 실제 service status를 수집한 **운영자 확인**이며 자동 분산 fencing은 아니다. reconcile 뒤에도 admission은 닫혀 있고, 운영자 비밀번호 재설정→명시 resume→worker 재시작을 요구한다. 백업 이후 유실된 실행은 PASS로 만들지 않는다.

rewrap은 drain과 admission/vault lock, 기존 key fingerprint를 검산하며 vault reference/AAD scope를 유지한다. 작은 시험 DB의 방식이며 대용량/다중 운영자 자동 복구를 지원한다고 주장하지 않는다. 백업 삭제는 live retention purge와 별개다. 이번 VM/EBS는 승인된 시험 종료 시 삭제하고, 독립 암호화 증거와 key의 로컬 보관 기간/삭제는 실제 수용 기록에 남긴다.

## 실제 로컬 리허설

[22/22 결과](../../experiments/m5_external/results/local-deployment-rehearsal.json): 실제 Caddy/TLS web·CI/cookie/Origin7개, 암호화 pg_dump→새 DB pg_restore/이전 인증 철회/ownership/vault/수동 resume12개, 실제 복원 뒤 config 기록 실패와 stale baseline·marker 우회 차단3개. 복원 후 UID10001 readiness, 실제 web/CI 재기동과 TLS health200/CI401을 확인했다. [실제 native inventory16](../../experiments/m5_external/results/native-inventory-checks.json)은 별도 native space·동시/서명 반례 근거다.

로컬은 Docker Desktop Linux **amd64·사설 시험 CA**, DB 복원 리허설의 native enrollment는 empty다. AWS ARM64·공개 CA는 위의 별도 초기 배포 근거로 확인했지만 새 프로젝트 전체 브라우저 흐름·AWS 장애/분리 복원·sentinel은 이 결과로 대체하지 않는다. storage power-loss를 주입하지 않았다. 전체 로컬 회귀333/616.675초·skip0, 이후 trial guard API fault 모의3개도 통과했다. 실제 배포 SHA의 [원격 CI336/167.789초·skip0](https://github.com/yangyu0330/RedRAG/actions/runs/46584035077)는 성공했고, 이후 최종 main SHA는 별도로 확인한다.
