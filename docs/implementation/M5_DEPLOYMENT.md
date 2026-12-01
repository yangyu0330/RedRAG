# M5 HTTPS 배포와 복구

[작업 #101](https://github.com/yangyu0330/RedRAG/issues/101) · [실제 수용 #21](https://github.com/yangyu0330/RedRAG/issues/21). 로컬 구현/리허설 완료, AWS 수용 미실행. 실제 주소·배포 SHA는 아직 없다.

공개 ingress의 origin/신뢰 proxy/Secure session/CSRF와 사용자 등록 target의 egress DNS·실제 peer·TLS·제어 확인을 분리한다. 기존 loopback 시험 연결의 fingerprint와 저장 결과를 보존한다. DB·관리·모델 포트는 공개하지 않는다.

## 구성과 준비 명령

deploy/m5/Dockerfile은 digest 고정 Python3.12·Docker CLI와 uv0.9.30/locked service 의존성을 사용한다. 전용 dockerignore로 src/pyproject/uv.lock만 build context에 포함한다. prepare.py는 새 Linux 디렉터리에 root-owned file-only DB/vault/backup keys와 compose/Caddy를 생성한다. 서비스 UID10001·read-only FS·cap drop·no-new-privileges, 운영 ops만 Docker socket을 갖는다. PG는 비superuser 앱 role, loopback55451과 read-only cluster identity grant를 사용한다. app worker는 단일 프로세스 지원이다.

AWS 생성은 aws_trial.py plan→사용자의 구체 승인→watchdog/create→status 순서다. 앱 준비 전 mark-deployment를 기록한다. 승인 전 plan만 AWS 읽기를 수행한다. immutable launch payload, 첫 부팅 기한/egress, partial creation reconciliation은 [비용 계획](M5_AWS_COSTS.md)을 따른다. bootstrap.sh는 승인된 절대 기한과 origin을 받는다. certificate.sh는 pinned Certbot5.10의 IP/shortlived 플래그를 사용한다. 실제 공개 CA 발급은 승인 후에만 수행한다. source archive/릴리스 SHA를 instance에 기록하며 AWS credential을 VM에 복사하지 않는다.

## 공개 경계

WebIngress는 canonical HTTPS Host/X-Forwarded-Proto와 loopback peer만 신뢰하고 Forwarded/X-Forwarded-Host를 거부한다. Caddy가 이를 덮어쓰며 앱의 proxy_headers는 꺼져 있다. Secure/HttpOnly/SameSite strict/Path=/의 __Host cookie, 정확한 Origin의 unsafe 요청, HSTS/CSP를 사용한다. 공개 로그인은 global60/min·username5/min의 PG window와 동시 KDF2개를 제한한다. 임의 upstream 예외는 고정 오류만 돌려준다.

PublicConnections는 query/identity/normal/state의 불변 mapping·단일 origin·서로 다른 경로와 target scope를 결속한다. 별도 well-known 제어값을 운영자가 설치한 후에만 credential을 보낸다. 제어 검증12회/5분·유효5분, worker는 자동 갱신하지 않는다. 같은 host의 최대12개 독립 token을 허용한다. public DNS의 모든 주소·실제 peer·공개 CA·443·redirect/proxy/retry 금지를 기존 PublicHTTPS로 검사한다. public state/injection 실행 기한은180초다.

Caddy의 /m5/* 및 제어 경로는 인증된 로컬 native RAG SSH tunnel로 전달하며 Cookie/Set-Cookie를 제거한다. /v1/ci/*만 CI upstream으로 전달한다. legacy owner API 전체를 공개 proxy로 노출하지 않는다. trusted public HTTPS 시험은 아직 하지 않았다.

## drain·백업·복원·키 회전

deployment CLI의 migrate/readiness/add-user/reset-user/등록/worker/drain/backup/restore/rewrap/reconcile/resume을 사용한다. 비밀은 파일 또는 로컬 getpass로만 전달한다. register-state는 drain 상태에서만 가능하며, 결과로 받은 최신 enrollment 원장은 DB 밖 로컬에 보존한다. tombstone을 포함한 고정 scope이며 알 수 없는 다른 host를 자동 발견하지 않는다.

drain은 파일 flag와 PG exclusive admission lock으로 새 예약/claim/apply를 막고 기존 cancel·상태 복구는 허용한다. claim의 create/detail/lease는 한 PG transaction이다. backup은 실제 대상 PG의 cluster identity와 loopback port를 대조하고 admission/vault locks 아래 원래 pg_dump를 수집한다. **dump8MiB/암호화 archive16MiB** 지원, pipe 수집 중 상한을 적용한다. AES-GCM 외부 암호화에 DB dump와 vault keys를 함께 넣고 별도의 backup key는 독립 로컬에 보존한다.

restore는 **새 빈 DB**에서만 single-transaction pg_restore를 실행한다. DB를 바꾸기 전에 새 attempt/dump digest intent를 atomic rename+parent fsync로 기록한다. 사용자·소유권은 유지하되 모든 세션/비밀번호/legacy owner/CI credential/control proof를 철회하고 같은 transaction에 sanitation marker를 기록한다. intent·baseline·DB marker가 모두 일치해야 다음 단계로 갈 수 있다. 중간 실패는 quarantine을 유지하고 새 깨끗한 DB에서 재시도한다. 오래된 인증을 되살리는 rollback을 하지 않는다.

기존 web/CI/worker·native 관리자 쓰기를 운영자가 중단하고, 독립 최신 enrollment와 서명된 nonce/readback으로 모든 declared native space의 현재 baseline·digest·generation·effect를 검산한다. 복원 DB에 기록이 없는 operation B도 current inventory에 남으면 차단한다. writers-file은 실제 service status를 수집한 **운영자 확인**이며 자동 분산 fencing은 아니다. reconcile 뒤에도 admission은 닫혀 있고, 운영자 비밀번호 재설정→명시 resume→worker 재시작을 요구한다. 백업 이후 유실된 실행은 PASS로 만들지 않는다.

rewrap은 drain과 admission/vault lock, 기존 key fingerprint를 검산하며 vault reference/AAD scope를 유지한다. 작은 시험 DB의 방식이며 대용량/다중 운영자 자동 복구를 지원한다고 주장하지 않는다. 백업 삭제는 live retention purge와 별개다. 이번 VM/EBS는 승인된 시험 종료 시 삭제하고, 독립 암호화 증거와 key의 로컬 보관 기간/삭제는 실제 수용 기록에 남긴다.

## 실제 로컬 리허설

[22/22 결과](../../experiments/m5_external/results/local-deployment-rehearsal.json): 실제 Caddy/TLS web·CI/cookie/Origin7개, 암호화 pg_dump→새 DB pg_restore/이전 인증 철회/ownership/vault/수동 resume12개, 실제 복원 뒤 config 기록 실패와 stale baseline·marker 우회 차단3개. 복원 후 UID10001 readiness, 실제 web/CI 재기동과 TLS health200/CI401을 확인했다. [실제 native inventory16](../../experiments/m5_external/results/native-inventory-checks.json)은 별도 native space·동시/서명 반례 근거다.

로컬은 Docker Desktop Linux **amd64·사설 시험 CA**, DB 복원 리허설의 native enrollment는 empty다. AWS ARM64·공개 CA·새 프로젝트 전체 브라우저 흐름·AWS 장애/분리 복원·sentinel은 이 결과로 대체하지 않는다. storage power-loss를 주입하지 않았다. 전체 로컬 회귀333/616.675초·skip0, 이후 trial guard API fault 모의3개도 통과했다. 원격 정확한 SHA CI는 아직 미확인이다.
