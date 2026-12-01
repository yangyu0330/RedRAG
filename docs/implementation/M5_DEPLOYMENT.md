# M5 HTTPS 배포와 복구

[작업 #101](https://github.com/yangyu0330/RedRAG/issues/101) · [실제 수용 #21](https://github.com/yangyu0330/RedRAG/issues/21). 실제 AWS 시험 주소는 `https://3.238.32.167`, 최종 배포 릴리스는 **`4ccc1cffcc1a1342201a29750cd4cef9dfa233ca`**다. 공개 CA HTTPS의 새 프로젝트 전체 흐름·장애/재시작·최종 두 공간의 독립 복원을 실제 확인했다. [최종 복원](../../experiments/m5_external/results/aws-final-independent-restore.json), [최종 HTTPS/CI](../../experiments/m5_external/results/aws-final-https-ci.json), [전체 수용·한계](M5_VALIDATION.md)를 따른다. 승인된 일회성 시험이며 정리 후 이 주소를 상시 서비스로 안내하지 않는다.

실제 릴리스 이력은 초기 `d37b874975858a1e97057d920183021edca42465` → 기존 토큰 파일 입력을 지원한 `c90ee3c54841f971539248a36e18eaab38fc15e7` → 제어 확인 오류·공개 계획180초·fresh-F6 설명을 맞춘 `4ccc1cf`다. 브라우저18응답은 C90에서 실행했고, 마지막 릴리스에서9개 기존 코호트 보고서와 JSON/JUnit이 그대로임을 확인했다. 4ccc1cf의 실제 archive SHA256는 `5b3c989e54b03a9900a2c3368db97fb269e89c3e1da68262d9287d0c70b0af8e`, web/CI/worker의 실제 image label 모두 해당 SHA이며 UID10001 readiness를 통과했다. [CI346개/235.954초·skip0](https://github.com/yangyu0330/RedRAG/actions/runs/46629612092)는 정확한 배포 SHA의 실행이다. 후속 문서·실험 기록 main SHA는 별도로 확인한다.

공개 ingress의 origin/신뢰 proxy/Secure session/CSRF와 사용자 등록 target의 egress DNS·실제 peer·TLS·제어 확인을 분리한다. 기존 loopback 시험 연결의 fingerprint와 저장 결과를 보존한다. DB·관리·모델 포트는 공개하지 않는다.

## 구성과 준비 명령

deploy/m5/Dockerfile은 digest 고정 Python3.12·Docker CLI와 uv0.9.30/locked service 의존성을 사용한다. 전용 dockerignore로 src/pyproject/uv.lock만 build context에 포함한다. prepare.py는 새 Linux 디렉터리에 root-owned file-only DB/vault/backup keys와 compose/Caddy를 생성한다. 서비스 UID10001·read-only FS·cap drop·no-new-privileges, 운영 ops만 Docker socket을 갖는다. PG는 비superuser 앱 role, loopback55451과 read-only cluster identity grant를 사용한다. app worker는 단일 프로세스 지원이다.

AWS 생성은 aws_trial.py plan→사용자의 구체 승인→watchdog/create→status 순서다. 앱 준비 전 mark-deployment를 기록한다. 승인 전 plan만 AWS 읽기를 수행한다. immutable launch payload, 첫 부팅 기한/egress, partial creation reconciliation은 [비용 계획](M5_AWS_COSTS.md)을 따른다. bootstrap.sh는 승인된 절대 기한과 origin을 받는다. certificate.sh는 pinned Certbot5.10의 IP/shortlived 플래그를 사용한다. 실제 공개 CA 발급은 승인 후에만 수행한다. source archive/릴리스 SHA를 instance에 기록하며 AWS credential을 VM에 복사하지 않는다.

로컬 watchdog은 ready/run/deadline/PID를 ignored 상태 파일에 기록한다. 절대 기한에 종료를 요청한 뒤 각 AWS timeout에 남은600초 예산을 전달해 VM terminal·알려진 EBS IDs 부재·publicIP 미연결·exact SG/key 부재까지 확인한다. 잔존/통신/소유권 불명은 완료로 표시하지 않고 단계와 고정 오류 분류를 남긴다. 만료 전에는 독립 복원 증거가 필요하며, 승인된 만료 삭제는 손상된 receipt 때문에 막히지 않는다. [실제 watcher 교체](../../experiments/m5_external/results/aws-watchdog-replacement.json)는 새 대기/생존을 확인한 뒤 이전 정확한 프로세스만 종료했다. 종료 동작의 모의 반례8개와 [실제 exact filter 읽기](../../experiments/m5_external/results/aws-cleanup-filter-check.json)를 구분한다. [최종 실제 삭제·부재](../../experiments/m5_external/results/aws-final-cleanup-costs.json)는20:13:15KST에 확인했으며 watcher도 cleanup 확인 후 정상 종료했다.

실제 Ubuntu24.04/aarch64·Docker29.1.3·Compose2.40.3에서 build/migrate/서비스 기동을 확인했다. 초기 d37의 archive SHA256는 `e6be0c17ad297853be1890cd01c2a2ea1260f501ac141dfe598633290c80c2ca`였고 최종 archive와 각각 VM에서 대조했다. Let's Encrypt YE1 IP SAN 인증서를 공개 trust store와 Chrome에서 검증했으며 초기 만료는 2026-12-07 21:00:26 GMT다. 인증서 수명과 승인된 VM 가동 기간은 별개다. VM/EBS는 2026-12-01 **22:38:24 KST 이전**에 정리한다. EC2 stop/start 후 동적 공인 주소 변경은 이번 시험에서 실행하지 않았다. 재생성 시 새 주소의 origin/인증서/대상 제어 등록이 필요하며 이전 확인을 재사용하지 않는다.

Windows 운영자는 ignored trial locator의 경로를 `deploy/m5/remote.py --directory`에 전달한다. pin은 AWS 인증 console fingerprint↔ED25519 scan을 대조하며 이후 SSH/SCP/tunnel은 strict known_hosts만 사용한다. run은 root0600 임시 script로 완전히 전달한 뒤 stdin을 닫아 실행한다. 임의 원격 stdout은 보호된 로컬 로그에만 보존한다. owner/outsider 암호와 독립 backup key도 stdout에 표시하지 않고 보호된 ignored 파일로 직접 받는다.

배포 후 별도 outsider 테스트 계정의 일반 HTTPS client로 [ingress/session18개](../../experiments/m5_external/results/aws-ingress-session-checks.json)를 확인했다. 쿠키 재로딩 harness 실패와 재검증은 [전 시도](../../experiments/m5_external/results/aws-ingress-attempts.json)에 보존한다. owner 실제 브라우저·프로젝트 간 source/nonce·worker/원시 body sentinel 전체 흐름을 이 부분 검사로 대신하지 않는다.

## 공개 경계

WebIngress는 canonical HTTPS Host/X-Forwarded-Proto와 loopback peer만 신뢰하고 Forwarded/X-Forwarded-Host를 거부한다. Caddy가 이를 덮어쓰며 앱의 proxy_headers는 꺼져 있다. Secure/HttpOnly/SameSite strict/Path=/의 __Host cookie, 정확한 Origin의 unsafe 요청, HSTS/CSP를 사용한다. 공개 로그인은 global60/min·username5/min의 PG window와 동시 KDF2개를 제한한다. 임의 upstream 예외는 고정 오류만 돌려준다.

PublicConnections는 query/identity/normal/state의 불변 mapping·단일 origin·서로 다른 경로와 target scope를 결속한다. 별도 well-known 제어값을 운영자가 설치한 후에만 credential을 보낸다. 제어 검증12회/5분·유효5분, worker는 자동 갱신하지 않는다. 같은 host의 최대12개 독립 token을 허용한다. public DNS의 모든 주소·실제 peer·공개 CA·443·redirect/proxy/retry 금지를 기존 PublicHTTPS로 검사한다. public state/injection 실행 기한은180초다.

Caddy의 /m5/* 및 제어 경로는 인증된 로컬 native RAG SSH tunnel로 전달하며 Cookie/Set-Cookie를 제거한다. /v1/ci/*만 CI upstream으로 전달한다. legacy owner API 전체를 공개 proxy로 노출하지 않는다. 실제 공개 CA HTTPS의 native 인증·계측·상태 변경·보고서·CI를 검증했다. 브라우저와 별도 CLI/HTTP 검사를 구분한다.

## drain·백업·복원·키 회전

deployment CLI의 migrate/readiness/add-user/reset-user/등록/worker/drain/backup/restore/rewrap/reconcile/resume을 사용한다. 비밀은 파일 또는 로컬 getpass로만 전달한다. register-state는 drain 상태에서만 가능하며, 결과로 받은 최신 enrollment 원장은 DB 밖 로컬에 보존한다. tombstone을 포함한 고정 scope이며 알 수 없는 다른 host를 자동 발견하지 않는다.

drain은 파일 flag와 PG exclusive admission lock으로 새 예약/claim/apply를 막고 기존 cancel·상태 복구는 허용한다. claim의 create/detail/lease는 한 PG transaction이다. backup은 실제 대상 PG의 cluster identity와 loopback port를 대조하고 admission/vault locks 아래 원래 pg_dump를 수집한다. **dump8MiB/암호화 archive16MiB** 지원, pipe 수집 중 상한을 적용한다. AES-GCM 외부 암호화에 DB dump와 vault keys를 함께 넣고 별도의 backup key는 독립 로컬에 보존한다.

restore는 **새 빈 DB**에서만 single-transaction pg_restore를 실행한다. DB를 바꾸기 전에 새 attempt/dump digest intent를 atomic rename+parent fsync로 기록한다. 사용자·소유권은 유지하되 모든 세션/비밀번호/legacy owner/CI credential/control proof를 철회하고 같은 transaction에 sanitation marker를 기록한다. intent·baseline·DB marker가 모두 일치해야 다음 단계로 갈 수 있다. 중간 실패는 quarantine을 유지하고 새 깨끗한 DB에서 재시도한다. 오래된 인증을 되살리는 rollback을 하지 않는다.

사전 복원은 d37 소스의 새 PG55455/전용 볼륨에서 실제 AWS 백업·당시1공간을 복원했다. [사전 실제 복원](../../experiments/m5_external/results/aws-independent-restore-checks.json)은 이후 브라우저 공간을 포함하는 최종 복원을 대신하지 않는다. 마지막에는4ccc1cf 소스의 **다른 새 볼륨·빈 PG55456**에 최종 archive를 실제 복원했다. 원본3writer 중지→58,269byte 암호화 archive의 off-host SHA 대조→single-transaction restore/auth sanitation→quarantine 거부→최신 독립2공간 원장·서명 readback→운영자 새 암호·명시 resume→새 fresh-F6 정상3응답→복제본3writer 중지/readback→원본 HTTPS 재개를 확인했다. 프로젝트3·보고서20·vault28을 유지하고 이전 암호·세션·CI credential을 실제 거부했다. native generation은 기존 공간44 유지/브라우저 공간6→8이며 digest/effect/binding과 idle 상태가 같았다.

재현은 별도 깨끗한 이름/DB/볼륨과 보호된 운영 입력을 준비한 뒤 `python -m experiments.m5_external.aws_final_restore create|restore|reconcile|control|resume-original --directory <ignored-trial-directory>`를 단계별 실행한다. 기존 시작 표식·DB·archive를 덮어쓰지 않는다. 준비 함수는 directory/name/source SHA/archive SHA/DB port를 명시할 수 있다. 원본 재개 이후 읽기 검증만 다시 할 때는 `verify-original`을 사용한다. 복원 HTTP 검사는 기존 Docker Linux network의 urllib로 수행한 운영자 검사이며 두 번째 외부 브라우저 시험으로 세지 않는다.

실패도 보존했다. 사전 복원의 Windows→Linux loopback 불가, service image에 dev-only httpx 부재, 재기동 직후502는 각각 모델0회였다. 최종 복원의 첫 control은 빈 form Content-Type 누락으로 실제 verify 전에400이었고 신규 sequence/모델0회였다. Astra02 검토 후 실패 기록·DB queued/active0·원본 writer 중지·새 중지 증명을 유지하고 clone resume만 명시한 교정 시도로3응답을 완료했다. 모델 전송이 시작된 요청을 자동 재전송하지 않는다.

기존 web/CI/worker·native 관리자 쓰기를 운영자가 중단하고, 독립 최신 enrollment와 서명된 nonce/readback으로 모든 declared native space의 현재 baseline·digest·generation·effect를 검산한다. 복원 DB에 기록이 없는 operation B도 current inventory에 남으면 차단한다. writers-file은 실제 service status를 수집한 **운영자 확인**이며 자동 분산 fencing은 아니다. reconcile 뒤에도 admission은 닫혀 있고, 운영자 비밀번호 재설정→명시 resume→worker 재시작을 요구한다. 백업 이후 유실된 실행은 PASS로 만들지 않는다.

rewrap은 drain과 admission/vault lock, 기존 key fingerprint를 검산하며 vault reference/AAD scope를 유지한다. 작은 시험 DB의 방식이며 대용량/다중 운영자 자동 복구를 지원한다고 주장하지 않는다. 백업 삭제는 live retention purge와 별개다. 이번 VM/EBS는 승인된 시험 종료 시 삭제하고, 독립 암호화 증거와 key의 로컬 보관 기간/삭제는 실제 수용 기록에 남긴다.

실제 회전에서는 vault13항목의 ID/plaintext 지문을 유지한 채 m5-2로 rewrap하고 이전 key를 root 전용으로 분리했다. 현재 런타임에는 m5-2만 있다. 이후 추가된 시험 계정·질문·표식까지 최종 백업의28항목을 복원했다. 종료 후 로컬 암호화 백업·감사 snapshot과 별도 key의 운영자 보존 만료는 **2026-12-31T13:38:24Z**이며 자동 로컬 삭제는 설정하지 않았다. 만료 시 ignored 원장의 정확한 파일·볼륨 목록과 미해결 상태 부재를 확인해 별도로 삭제한다.

source의 정상 처리 직후 evidence/answer_proof는 이미 제거되고 정규화 result를 보존한다. [실제 purge 경계](../../experiments/m5_external/results/aws-retention-clock-checks.json)는 중지된 사전 복제본 한 건의 시각만31일 과거로 바꾸어 result 제거·metadata 유지·gate2를 확인했다. 실제30일 경과 시험은 아니며 vault/state metadata 자동 만료를 입증하지 않는다. 기존 암호화 backup은 live purge 뒤에도 이전 자료를 유지하므로 backup 삭제 시차를 별도로 기록했다. 이번 live DB 전체는 VM/EBS 삭제로 제거한다.

## 실제 로컬 리허설

[22/22 결과](../../experiments/m5_external/results/local-deployment-rehearsal.json): 실제 Caddy/TLS web·CI/cookie/Origin7개, 암호화 pg_dump→새 DB pg_restore/이전 인증 철회/ownership/vault/수동 resume12개, 실제 복원 뒤 config 기록 실패와 stale baseline·marker 우회 차단3개. 복원 후 UID10001 readiness, 실제 web/CI 재기동과 TLS health200/CI401을 확인했다. [실제 native inventory16](../../experiments/m5_external/results/native-inventory-checks.json)은 별도 native space·동시/서명 반례 근거다.

로컬은 Docker Desktop Linux **amd64·사설 시험 CA**, DB 복원 리허설의 native enrollment는 empty다. AWS ARM64·공개 CA는 위의 별도 초기 배포 근거로 확인했지만 새 프로젝트 전체 브라우저 흐름·AWS 장애/분리 복원·sentinel은 이 결과로 대체하지 않는다. storage power-loss를 주입하지 않았다. 전체 로컬 회귀333/616.675초·skip0, 이후 trial guard API fault 모의3개도 통과했다. 실제 배포 SHA의 [원격 CI336/167.789초·skip0](https://github.com/yangyu0330/RedRAG/actions/runs/46584035077)는 성공했고, 이후 최종 main SHA는 별도로 확인한다.
