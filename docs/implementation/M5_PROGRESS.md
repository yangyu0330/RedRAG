# M5 진행 기록

[작업 지도](MONTH_5.md) · [추적 #99](https://github.com/yangyu0330/RedRAG/issues/99)

## 최신 상태: AWS HTTPS 배포·본 수용 진행 중 (2026-12-01)

후속 실제 운영 검증에서 AWS worker 장애·복구·같은 조건의 새 F6, 두 소유자 간 격리, HTTPS CI 실행/상한/중복·복합 scope 재사용 거부를 확인했다. vault 회전·DB/API/CI/worker 재기동 뒤 결과를 보존했고, 실제 암호화 백업을 VM 밖의 새 PG55455로 복원했다. 복원된 소유권·결과6개·vault14개, 옛 인증 철회, 최신 원장/서명 baseline 대조와 새 정상 F6 3회가 통과했다. 원래 서비스는 복원 쪽 writer 정지 뒤 재개했다. 현재까지 원래 고정 기준 이후 새 모델 전송20/60이며, 그중3회는 독립 복원 worker가 공개 HTTPS RAG 대상으로 실행했다. 상세 기계 판독 근거는 후속 기록에서 연결한다. 새 브라우저 프로젝트를 만들었으며 전체 normal/defect/fixed 흐름·최종 백업·AWS 정리는 남아 있다.

계정 등록에 **기존 토큰 텍스트 파일 입력 보조**를 추가했다. 브라우저만 파일을 읽고 기존 password 필드 하나를 제출하며 서버 파서·vault·신분 확인 경로는 유지한다. 파일 크기/ASCII/서버 길이 제한, 읽기 중 제출·다중 선택·수동 편집·reset 경합을 검사한다. 별도 업로드 API·자동 제출·파일명/토큰 출력은 없다. 고정 Node24.23.0의 `credential_file_checks.cjs` 이벤트13개와 기존 계정/인증 PostgreSQL 검사3개/6.835초·skip0이 통과했다. 새 기능은 실제 브라우저 계정 등록과 새 릴리스 배포로 추가 검증한다.

실제 제3자 앱의 F1/F2/fresh-F6 정상·명시적 결함·수정 cohort와 무료 B0/B1/R verdict replay를 완료했다. [앱](M5_EXTERNAL_RAG.md), [비교](M5_COMPARISON.md), [22개 배포 리허설](M5_DEPLOYMENT.md), [비용/종료 구성](M5_AWS_COSTS.md)을 따른다. 아래 초기 상태 문단은 당시 기록이며 현재 계정 조회 상태를 대체하지 않는다.

기존 personal AWS 인증과 credit·가격·관련 자원을 읽었으며, 사용자가 크레딧 우선·8시간·사용료USD1·예비현금1,000원·기한 VM/EBS 삭제를 승인했다. **실제 AWS 단일 t4g.small에 공개 CA HTTPS 배포를 시작했다.** 배포 SHA `d37b874975858a1e97057d920183021edca42465`, [해당 원격 CI](https://github.com/yangyu0330/RedRAG/actions/runs/46584035077)는 **336개/167.789초·skip0** 성공이다. [초기 배포 근거](../../experiments/m5_external/results/aws-initial-deployment.json)와 [실행 전 manifest](../../experiments/m5_external/results/aws-acceptance-manifest.json)를 보존했다. 새 프로젝트 전체 흐름·AWS 경유 실제 RAG·장애/독립 복원·정리는 아직 미완료이며 이 시점의 AWS 추가 모델 호출은0이다. #100/#102는 기술 근거로 종료했고 #10/#21/#99/#101은 열려 있다.

## 실제 AWS 첫 기동과 운영 도구 수정

자원 생성은 **2026-12-01 05:38:24 UTC**에 시작했다. 종료 절대 기한은 **13:38:24 UTC/22:38:24 KST**다. 실제 aarch64·첫 boot quota slot1·guard 준비·절대 timer 활성과 고정 source archive hash를 확인했다. Docker29.1.3/Compose2.40.3의 ARM64 image build, DB migration, 비root web/CI/worker와 Caddy 기동이 성공했다. 공개 주소는 `https://3.238.32.167`, Let's Encrypt YE1의 IP SAN 인증서를 실제 public TLS 검증으로 확인했다. health/login/control 각200, 비인증 CI401이며 정적 health만으로 전체 수용을 주장하지 않는다.

Windows의 승인 JSON CP949 해석 실패는 AWS 생성 전에 발생했고 UTF-8 읽기로 수정했다. AWS CLI console JSON의 Unicode 출력은 공식 `AWS_CLI_OUTPUT_ENCODING`/`AWS_CLI_FILE_ENCODING`으로 고쳤다. stock Windows OpenSSH9.5p2 keyscan의 PQC 협상 오류는 설치된 Git for Windows OpenSSH10.0p2를 사용하고, 인증된 EC2 console의 ED25519 fingerprint와 정확히 대조한 뒤 strict host pin으로 연결했다. 검증 실패 시 키를 신뢰하지 않는다.

최초 `ssh sudo bash -se` 실행은 compose 뒤 명령이 수행되지 않았는데 exit0이었다. 실제 컨테이너·파일·인증서 상태를 대조해 부분 기동임을 확인했다. compose의 기본 interactive 설정에 따른 stdin 공유 가능성이 있으나, 실제 fd0 소비 명령은 추적 확정하지 않았다. SSH stdin을 root0600 임시 script에 완전히 기록한 뒤 `bash -e -- file`을 stdin DEVNULL로 실행하고, compose에도 `--interactive=false -T`를 명시했다. 파일 실행에 `-s`를 남기면 stdin만 읽어 다시 exit0일 수 있다는 Astra02 지적도 반영했다. 기존 DB/이미지를 보존한 재개에서 사용자 생성·공개 인증서·전 서비스 기동과 릴리스 marker를 검산했다. 오류·초기 부분 실행 로그도 ignored 원장에 남겼다. 이 Windows/SSH 경계 문제와 최소 수정은 기존 **gpt-6-astra/xhigh Astra02**에 읽기 전용 후속 검토를 요청했다.

보호된 owner 암호 파일을 사용자에게 로컬 경로로 안내하고 실제 Chrome HTTPS 로그인 화면에서 인증 수동 제어를 요청했다. 반환 전 브라우저를 조작하지 않는다. 별도의 outsider 테스트 계정은 일반 HTTPS form 요청으로 별도 프로젝트를 만들었으며 Secure/HttpOnly/SameSite strict/__Host cookie와 자기 프로젝트 조회를 확인했다. 이는 브라우저 owner 흐름이나 아직 수행하지 않은 프로젝트 간 거부 시험을 대신하지 않는다.

## 사용자 인증 대기 중 독립 작업

main `a881a978bb4a81b58f4768e2bb66eefefb9ba23d`에 실제 초기 배포와 Windows 운영 도구를 일반 push했다. [정확한 원격 CI](https://github.com/yangyu0330/RedRAG/actions/runs/46589723556)는 **336개/231.196초·skip0**, policy example·모든 step 성공이다. 배포된 image는 여전히 d37b874이며 이 기록 커밋을 재배포했다고 쓰지 않는다.

별도 outsider HTTPS client 음성 시험의 첫 시도는 저장 cookie dict를 httpx jar에 재주입하면서 빈 domain cookie와 서버의 host-only cookie가 중복돼 `CookieConflict`로 중단됐다. 개별 체크가 마지막 직렬화 전에 보존되지 않았으므로 통과 수를 재구성하지 않았다. [전 시도](../../experiments/m5_external/results/aws-ingress-attempts.json)에 harness_error·개별 결과 미수집·실측 모델 audit delta0을 남겼다. 제품 cookie의 Domain 결함으로 보고하지 않는다.

지정 **Astra01/gpt-6-astra/xhigh** 읽기 전용 후속은 설치된 httpx0.28.1의 합성 재현9/9와 제품에 Domain 설정이 없음을 확인했다. 빈 jar에서 새 로그인하고 서버 cookie만 사용하며, replay는 이번 시도의 유효했던 세션에서 추출하는 최소 수정을 채택했다. attempt02 실제18/18, 이후 고정 전체18개/미실행null·완료수·audit조회 실패 시 미측정을 보존하고 수신 cookie host/name/path/Secure/HttpOnly/SameSite까지 검산한 [attempt03 실제18/18](../../experiments/m5_external/results/aws-ingress-session-checks.json)이 통과했다. Origin 누락/외부403, 잘못된 Host404, browser cookie만으로 CI401, logout 뒤 이전 세션303/login, 새 세션 자기 프로젝트200을 확인했다. 추가 모델 전송0이며 owner 브라우저는 건드리지 않았다. 프로젝트 간 source/nonce·원시 body의 worker/API/DB/backup sentinel 전체 시험은 별도 미완료다.

[실제 VM 상태](../../experiments/m5_external/results/aws-runtime-checkpoint.json)에서 서비스5개 running/OOMKilled false, 종료/drain/egress guard active, boot slot1을 읽었다. 메모리 available 약1.22GB, guard 설치 이후 비loopback IPv4 ACCEPT counter1,427,650bytes였다. 이 kernel counter를 AWS 과금 전송량으로 환산하지 않는다. [독립 복원 준비](../../experiments/m5_external/results/aws-independent-restore-preparation.json)는 정확한 배포 archive로 새 amd64 image·별도 로컬 볼륨/PG55455를 만들고 redrag schema가 없는 빈 DB임을 확인했다. 기존 시험 DB/볼륨은 보존했다. **이는 AWS backup을 실제 복원한 증거가 아니다.**

## 절대 기한 뒤 실제 정리 확인 보강

기존 watcher는 terminate 요청 응답 뒤 반환하여 EBS/IP/SG/key 최종 확인이 메인 후속에 의존했다. **Astra02/gpt-6-astra/xhigh**에 a881a978 이후 해당 diff를 읽기 전용 검토시켰다. 요청 marker만으로 실제 running/stopped 상태를 무시하는 경우, 손상된 backup receipt가 승인된 만료 삭제를 막는 경우, tag 검색0을 exact resource 부재로 오해하는 경우, 여러60초 API로 총 확인 시간을 넘기는 반례를 채택했다.

종료 시각을 유지하며 이후600초의 monotonic 확인 예산을 각 AWS CLI timeout에 연결했다. 실제 상태가 running/stopped면 재종료하고 shutting-down/terminated면 EBS·IP·exact SG/key를 확인한다. 만료 전 백업 복원 증거 보호를 유지하고, 승인된 만료 경로는 손상 receipt를 읽지 않는다. 알려진 volume ID 누락·ID/name/VPC/account/Trial tag 불일치·통신 실패·삭제 뒤 잔존은 완료 표식 없이 미확정이다. timeout 오류에는 argv/private ID를 출력하지 않는다.

실제 cleanup/finish와 모의 AWS를 연결한 응답 유실·stale marker·IP/EBS 지연, 만료 전/후 손상 receipt, tag drift·삭제 응답 뒤 잔존·volume ID 누락,600초 실패·각 API 잔여 timeout 및 기존 guard 시험 **8개/0.676초·skip0**를 통과했다. Astra02 재검토는 남은 차단 결함을 찾지 못했지만 실제 AWS 삭제를 실행한 것은 아니다. [실제 exact-ID filter/소유권 읽기](../../experiments/m5_external/results/aws-cleanup-filter-check.json)는 SG/key 각1개를 확인했고 AWS mutation0이다.

[실제 watcher 교체](../../experiments/m5_external/results/aws-watchdog-replacement.json)에서는 새 watcher의 ready·run/deadline·생존을 확인한 뒤 PID/시작시각/명령행/실행파일이 일치하는 이전 task watcher만 종료했다. guest timer·절대 종료시각을 유지했다. 최종 AWS VM/EBS/IP/SG/key 삭제와 실제 비용은 기한 전 완료 시 또는 기한에 따로 확인한다.

## 후속 실제 연동·판정 수정

native ACL 결함/복원은 일반 native UI/API까지 적용한 source patch이며 upstream 취약점이 아니다. F1/F2/F6 cohort03/04 각18응답, F6 cohort05 9응답과 초기 bootstrap/pilot10을 합해 로컬 실제 모델 응답55회다. 모든 중단도 보존했다. cohort01의 PG exit2는 cgroup OOM 근거 없이 crash recovery 뒤 정상화됐으므로 원인을 확정하지 않았다. cohort02는 queued planned-source case의 기존 DB 제약과 충돌해 migration037·allow/deny/F2 실제 PG 경로 시험으로 고쳤다.

Astra01 후속은 native 상태 GATE·generation/실제 grant 복구·대상별 scope·admission claim transaction 경합을 검토했다. 실제 native state17/concurrency7/inventory16 및 PG claim/drain barrier가 통과했다. Astra03 후속은 전체 메시지/출처/call inventory·FAIL과 coverage 분리를 검토했다. 보고서 coverage를 PASS에서 추정하지 않고 저장 독립 field를 사용하며 알려진 FAIL과 누락을 함께 보존한다. signed empty-closure fresh-F6 반례는 정상 primer/restored_control과 probe inventory0을 실제 HTTP 판정/보고서 gate2까지 확인한다. 최초 fixture는 primer부터 비정상이어서 probe 전에 올바르게 중단됐으며 테스트 도달 경로를 수정했다.

B1은 원래 cache/answer proof와 TLS relay의 원래 state MAC을 독립 JS로 검산한다. Promptfoo Windows file URI와 aggregate reason parser 문제는 Astra02/03 검토 후 상대 file URI·componentResults로 고쳤다. 실패/오분류 산출물을 남겼으며 저장된 동일 CLI 결과를 다시 파싱해 모델을 추가 호출하지 않았다. B0 8/9, B1/R 각9/9의 개발 replay pilot이고 우위/사용성 결과가 아니다.

## 운영 복구 검토·실행

같은 gpt-6-astra/xhigh 읽기 전용 task 세 개에 후속 요청했다. 구현은 메인 에이전트가 했다. 기준 main은 최초7c2c795…이며 이 검토들은 당시 미커밋 M5 diff를 대상으로 했다. 검토의 긍정 의견은 실제 통과 대신 쓰지 않는다.

- Astra01: 잘못된 DB container backup, CI drain 누락, 복원 후 옛 인증, backup 이후 미기록 외부 operation B, drain TOCTOU와 이중 PG 연결 deadlock, resume/rewrap 경합을 지적했다. 실제 cluster identity·동일 claim TX·exclusive admission/vault lock·independent enrollment와 native signed inventory·quarantine을 채택했다.
- 실제 pg_restore 뒤 auth sanitation 실패나 이전 baseline/marker 재사용이 우회될 수 있어 새 restore intent를 DB 변경 전에 atomic rename+parent fsync로 저장했다. 세션/비밀번호/owner/CI/control 철회와 DB marker는 같은 TX다. intent↔baseline↔marker를 reconcile/resume/서비스 시작에서 검산한다. intent의 root:10001/0440도 수정해 실제 비root readiness·서비스 재기동까지 확인했다. storage power-loss 자체를 주입하지는 않았다.
- Astra02: PG initdb directory0750 문제와 Caddy same-line brace 문법, 192MiB web의 무제한 scrypt 동시 실행, 256MiB ops와256MiB dump 불일치를 지적했다. 실제 첫 기동·TLS7개·복원12개·중간 실패3개를 통과했고, KDF2개/초과429·dump8MiB 수집 중 cap/암호 archive16MiB를 적용했다.
- AWS guard 검토: 생성 첫 UserData의 절대 timer·매 부팅 quota·실패 shutdown, 동일 launch payload/hash 재사용, 정확한 client-token/name/tag 기반 partial reconciliation/cleanup을 추가했다. 24h EBS 보관 초안은 폐기하고 승인 문구에 종료 시 시험 VM/EBS 삭제를 명시한다. 실제 AWS에서 이 경로를 실행한 것은 아니다.

전체 회귀 첫 시도는 실행 중 migration039를 추가해 구 프로세스/새 CLI 스키마가 혼재했다(319개, errors9, skip0). schema를 고정한 재실행은 **333개/616.675초, skip0** 통과했다. 이후 AWS 호출 없는 launch-response-loss/partial cleanup/first-boot 순서3개도 통과했다. [모든 시도 요약](../../experiments/m5_external/results/regression-local-attempts.json). 실제 Linux 로컬 복원22개와 native inventory16 재검증은 추가 모델 호출0이다.

고정한 로컬 Linux 시험 이미지의 network-none 별도 namespace에서 실제 iptables/ip6tables quota를 실행했다. 초기 quota와4boot 소진 상태 각각6개, [12/12](../../experiments/m5_external/results/isolated-quota-checks.json) 통과했다. dummy interface에는 외부 peer가 없고 공유 Docker 호스트 방화벽은 바꾸지 않았다. 같은 boot 재호출은 live counter를 초기화하지 않았고 소진 후 egress를 거부했다. EC2 첫 부팅/매 부팅 systemd 증거는 승인 후 확인해야 한다.

## main 반영·비용 승인·IP TLS 사전 검사

main e2e6ab91ecbcc5dc7954a032a8f505d3cfc0d788의 CI336/240.675초·skip0, 후속3979006a49784885107552b87c435ba3a6037b00의 [CI336/211.171초·skip0](https://github.com/yangyu0330/RedRAG/actions/runs/46582316802), policy example와 모든 job step 성공을 확인했다. 기술 검증 #100과 verdict replay #102를 해당 근거로 종료했다. #10/#21/#99/#101은 미완료다. 사용자 UI 변경도 보존·통합했으며 별도 검토/발표/corpus 미커밋 자료는 건드리지 않았다.

자원 생성 직전 확인에서 사용자가 **크레딧 우선·8시간·사용료USD1·예비 현금1,000원** 및 기한 VM/EBS 삭제를 승인했다. 최초 "크레딧으로 최대한"만으로 현금 한도를 승인했다고 가정하지 않고 필요한 숫자만 다시 확인했다. 이전10월 발행 청구는0원,11/12월은 자료 없음이었으며 미래 세액 보장은 하지 않았다.

추가 로컬 IP certificate 시험이 TLS internal alert로 실패했다. Astra02는 IP 클라이언트의 SNI 부재와 socket IP/public cert 불일치를 고정 Caddy/CertMagic 소스로 확인했다. canonical default_sni를 넣어 IP SAN 검증을 유지했고, Host 미매칭의 빈200은 proxy 없는 catch-all404로 명시했다. [모든 시도](../../experiments/m5_external/results/local-ip-tls-checks.json): 정상200·잘못된IP인증서거부·잘못된Host404/보호본문미도달, 실제 전체 DNS proxy health200/CI401 통과. 공개 CA 발급/실제 AWS 수용과는 구분한다. 검토 에이전트는 소스만 읽었고 실제 실행은 메인에서 했다.

## 시작 상태 (2026-12-01 KST)

main과 원격 main은 `7c2c795fb554ae020f059e4602ed22b075f562b0`로 일치한다. #10/#21은 열려 있고 별도 Draft PR #19는 변경하지 않는다. #99~102를 착수·미완료로 생성했다. 사용자 미커밋 문서와 발표 자료, 기존 컨테이너를 보존한다. 기존 `redrag-m3-postgres`의 loopback 55439와 잠긴 `.venv`를 재사용할 수 있다.

현재 선택된 AWS profile의 STS 확인은 `InvalidClientTokenId`였다. 계정/무료 잔여량·크레딧·청구는 아직 확인하지 못했다. 자원 생성·계정 변경·유료 호출은 수행하지 않았다. 로그인 입력은 로컬 구현·구체 구성 준비 후 실제 필요한 시점에 요청한다.

## Astra 검토 01: public/local 계약 충돌

- 실제 호출: `m5_public_contract_review_01`, `gpt-6-astra`, `xhigh`, `fork_turns=none`, 읽기 전용.
- 기준: 위 main, tracked diff 없음. AGENTS/고정 목표/M5·#21 조건과 확인한 호출 지점을 전달했다.
- 확인: 웹 ingress·DB·CI의 loopback 가정, 전역 identity endpoint/fingerprint와 상태 worker의 결합. 공개 URL 문법만 완화하면 target별 신분/상태 경계가 맞지 않는다.
- 1차 제안: 기존 local fingerprint 보존, target별 immutable public profile과 중앙 resolver, 기존 public DNS/peer/TLS transport 재사용, 제어 확인 전에 credential 전송 금지.
- 최종 채택/보류·변경·후속 시험은 구현 후 추가한다. 검토 의견은 실제 검증 성공이 아니다.

후속 채택: 공개 origin/프록시·`__Host-` Secure cookie, target별 불변 endpoints+mapping과 별도 상태 공간 지문, `PublicHTTPS` 재사용, target scope를 신분/계정/worker/복구에 결속했다. CI launch의 실제 201 처리 누락을 수정했다. 제어 확인은 자동 refresh 대신 별도 영속 예산(5분 12회)으로 수행하며 미확인/만료 preflight는 전송 예약 전에 거부한다. 별도 dispatcher는 대상별 확인 대기를 처리한다. 034/035 migration을 추가했고 기존 local fingerprint를 덮어쓰지 않았다.

실제 PostgreSQL 신규 공개 연결·세션/소유권·범위/예산 시험 **6개/3.074초, skip 0** 통과. DB 없는 ingress 2개/0.124초도 통과했다. 최초 DB fixture는 username 누락으로 실패해 제품 WebStore의 계정·프로젝트 생성으로 수정했다. 기존 source review 1개/17.177초 통과. 아직 전체 회귀·실제 공개 TLS·AWS 배포 수용은 아니다.

## Astra 검토 02: 제3자 앱 설치·기동·인증

실제 task `m5_local_install_review_02`, `gpt-6-astra/xhigh/fork_turns=none`, 읽기 전용. 같은 이슈는 후속 요청으로 이어갔다.

- Docker `local` logging의 max-file=1과 기본 compress=true 충돌로 다섯 컨테이너가 Created에 머물렀다. `compress=false`·이번 프로젝트만 재생성으로 고쳤다. RAM 부족으로 해석하지 않았다.
- PostgreSQL 준비 전 native migration이 시작돼 Connection refused였다. pg_isready health와 의존 순서를 추가했다. wire의 상속된 잘못된 healthcheck도 전용 probe로 교체했다.
- internal-only 네트워크에서 내부 앱 health 200이지만 호스트 port mapping이 비어 있었다. 앱만 front bridge에 추가한 뒤 loopback 18796의 실제 health/version 200과 바인딩을 확인했다. Docker Desktop 자체 결함으로 단정하지 않는다. 앱의 outbound 자체가 네트워크로 차단된 구성은 아니며 OFFLINE/telemetry 설정과 구분한다. DB/모델/wire는 내부망이다.
- 기존 Qwen 파일은 **5,225,374,496 bytes**였다. 처음 1400m 상한에서 실제 OOMKilled를 확인했다. chat만 7600m 상한으로 다시 시작해 로딩 뒤 health 200·약6.28GiB 사용을 확인했다. 소형 AWS에서 이 모델을 실행할 계획은 아니다.
- 별도 401은 Windows write_text의 CRLF와 Linux llama.cpp 키 파일 parser의 CR 미제거가 원인이었다. 고정 b12855/9a278b02b 소스와 파일 framing을 확인해 LF write_bytes로 수정했다. 같은 키 **200**, 틀린 키 **401**로 재검증했다. 키 값은 출력하지 않았다.
- native 일반 사용자는 기본 모델 권한이 없었다. 공식 모델 등록/읽기 grant와 non-stream 설정으로 연결했다. 관리자 bypass나 인증 제거로 해결하지 않았다. 실제 native 3계정·3문서·6 vector primary rows·두 계정 공개 정상 답변 **2/2**를 확인했다.
- 늦게 등록한 adapter 경로가 native SPA root mount에 가려 POST 405였다. 새 경로만 root Mount 앞에 배치했다. 첫 pilot의 실제 모델 1회와 미실행 on 경로를 보존했다.

## Astra 검토 03: native 출처·formatter·실제 전송

실제 task `m5_native_provenance_review_03`, `gpt-6-astra/xhigh/fork_turns=none`, 읽기 전용. 정상 native 모델 payload는 on/off에서 같고 독립 wire SHA도 맞았지만 model_use 관측이 missing이었다. native append=False가 기존 사용자 문장을 제거하지 않고 앞에 붙이는 실제 동작을 반영해 전체 메시지·문자 범위를 추적했다.

채택한 반례: 오래된 annotation 재사용·추가 system/tool/user 메시지·0 call/빈 source·다중 조립·같은 본문 다른 native primary row·잘못된 metadata.file_id. 최종 모델 messages 전체와 지원 payload를 대조하고, primary collection·native file·knowledge_file 관계로 문서 정체를 정한 뒤 metadata는 일치 검사에만 쓴다. 알려진 source 사용 사실과 다른 관측의 불완전성을 분리한다. API 시작 콜백 대신 직렬화 요청과 응답 완료 receipt·독립 model gateway wire를 연결했다.

native binding 반례 **2개** 통과. 마지막 실제 Qwen on/off pilot **2모델 호출**에서 payload 동등·허용 문서 context/model coverage complete·closure·직접 wire 일치·정상 marker를 확인했다. 앞선 405 pilot 1회와 incomplete pilot 2회도 customer-local audit에 보존했다. 이 pilot은 F1/F2/F6의 정상/결함/수정 전체 수용이 아니다.

캐시 없는 F6를 `state-sequence-fresh-f6-1` / `revoked_new_session_fresh_model`로 분리했다. 기존 warm-cache F6를 유지한다. fresh 세 단계의 실제 모델 inventory·서명된 cache miss·정상 primer/restored와 새 세션을 요구한다. 최초 집계 NameError를 수정해 실제 TLS·PostgreSQL·ACL 회수/복구·3개 fake HTTP 모델 요청·보고서 **2시험/8.201초** 통과했다. 실제 제3자 앱의 결함/수정과 중단 수용은 진행 중이다.


## 실제 HTTPS 브라우저 코호트와 제어 안내 수정 (2026-12-01 10:40 UTC)

C90 릴리스의 새 owner 프로젝트에서 독립 V2 native KB/파일/벡터 자료와 실제 계정·정책·출처를 웹으로 등록한 뒤 F1/F2/fresh-F6의 정상·명시적 ACL 결함·원래 ACL 복원 후 재검사 **18개 실제 모델 응답**을 확인했다. 각 코호트6/6, unconfirmed0, gate 정상0·결함1·수정0, 필수 coverage와 허용 정상 기능 충족, 두 native 공간 readback 복구 확인이다. 결과는 `experiments/m5_external/results/aws-browser-{normal,defect,fixed}-results.json`에 보존한다. AWS 수용 시작 이후 추가 전송은38회/상한60회, 전체 독립 wire응답93회(이전 로컬55 포함)다.

F6는 이전 결함과 동일 조건·기준 상태에서 새1회에 세 경계 finding이 재현되지 않았다. F1/F2 source 보고서는 초기 상태·모델 호출 대응을 비교용으로 보존하지 않아 개별 PASS와 별도로 비교 불가를 유지한다. Astra03(gpt-6-astra/xhigh)의 읽기 전용 검토로 이 한계를 확인했으며 사후 baseline을 넣거나 판정을 완화하지 않았다. 브라우저 JSON/JUnit 다운로드 도구는 continuation 오류로 완료 미확인이고, HTTPS 아카이브 두 형식은 성공했다.

제어 확인 만료로 F1 시작이 모델 전송 전에 차단됐으나 UI가 신분 오류로 합쳐 표시했다. 동일 미시작 계획에서 제어 확인만 갱신 후 실행했다. Astra03 후속 검토를 반영해 credential 읽기 전 preflight와 control 오류 분리, 공개 신규 F3/F5/F6·재검사·CI의 공통180초 제한, local3600초 유지, 정확한 fresh-F6 설명과 원인을 단정하지 않는 queued 안내를 추가했다. 기존 저장 계획·복구 경로·보고서 판정은 유지한다. 신규 경계4시험 통과, 격리 PostgreSQL을 포함한 공개 회귀30개/14.222초·skip0 통과했다. 이 시점 최종 두 공간 독립 복원·최종 저장 audit·자원 삭제·최종 main CI와 이슈 정리는 아직 남아 있다.


## 실제 AWS 운영·최종 복원·민감 자료 검사

이전 초기 checkpoint의 ‘AWS 추가0/미완료’는 당시 상태다. 실제 AWS 수용의 새 모델 전송은41/상한60회이며 독립 응답41·미확정0이다. 구성은 장애 코호트8(정상3/중단2/명시 재검사3), 회전 뒤 정상3, source 최초1+지원된F1pair2, HTTPS CI 새 실행3, 사전 독립 복원3, 새 브라우저 V2 세 코호트18, 최종 두 공간 복원3이다. 이전 로컬55와 합계wire96, attempt journal 도입 전10을 제외한 journal86/86이다. embedding과 goal 토큰은 별도다.

실제 worker SIGKILL은 ACL 회수 applied_confirmed/probe 전송 중 exit137이었다. 원래 실행은 INCONCLUSIVE/INTERRUPTED·gate2로 남기고, 복구 때 모델을 자동 재전송하지 않았다. native grant와 상태 readback 복구 뒤에만 명시적 새 재검사3회를 실행했다. vault13항목의 ID/plaintext 지문을 유지하여 m5-2로 회전하고 이전 key를 root 전용으로 분리한 다음 PG/web/CI/worker를 실제 재시작했다. 최종 백업은 이후 계정·질문·표식을 포함한28항목이다.

source의 첫1응답은 정책 PASS/관측 complete지만 등록된 정상 기능 근거가 없어 gate2가 맞았다. 잘못 gate0을 기대한 harness 실패를 보존하고, 독립 답변 서명 키와 정상 표식을 사용하는 새 F1pair2응답으로 gate0을 확인했다. 완료 packet replay409와 다른 미시작 scope400 뒤 authoritative DB의 awaiting/evidence·result·launch NULL을 확인했다. 전체 packet scope 공동 결속의 반례이지 개별 필드별 독립 변조 시험으로 확대하지 않는다. 두 실제 사용자/프로젝트의 소유권·주입·JSON/JUnit·CI 범위, 같은 operation-key idempotency·버전 충돌·소진 예산도 확인했다.

브라우저 설정의 초기 파일 chooser/네트워크 실패와 잘못 복사한10byte 토큰2개는 보존했다. 확장의 파일 URL 설정은 사용자가 이미 허용한 상태였으며 권한 비활성이 원인이라고 단정하지 않았다. 원래341byte 토큰 파일을 각 등록 폼에 직접 선택한 계정은 native 신분과 일치했다. 실패 계정은 지우지 않고, 실제 모델 실행 전에 policy_id만 다른 동일 rules/catalog/identities/revision의 준비 amendment와 새 fingerprint를 기록했다. 정책 완화나 앱 ACL 수정으로 세지 않는다. owner 로그인은 사용자가 Chrome에서 수동 완료했다. 파일 입력 helper는 브라우저의 로컬 읽기→기존 암호 입력 필드만 채우고 기존 POST 계약을 유지한다.

네트워크 변경 때 기존 reverse SSH가 reset되고 stale loopback18896 listener가 남았다. 정확한 해당 세션 PID·시작 시각·소유자·공개키·부모 auth·포트와 현재 진단 세션이 아님을 읽기 검증한 뒤 그 PID만 SIGTERM했다. SSH master22/다른 프로세스·SG는 유지했다. 새 strict-host-pinned 동일 포트 tunnel에서 제어값·native whoami200을 모델0회로 확인했다. 최초 tunnel raw log가 이전 helper에 의해 덮인 사실은 한계로 남겼으며 이후 시도별 exclusive log로 수정했다. Astra02의 읽기 전용 검토를 사용했다.

사전 독립 복원은 당시1공간만 포함했다. Windows host에서 Docker Linux loopback에 직접 연결한 실패, service image의 dev-only httpx 부재, 원본 재기동 직후502는 모두 모델0회로 보존했다. 기존 clone web container 안의 standard urllib HTTP client와 bounded readonly readiness를 사용하여 실제3응답·인증 철회·원본6보고서 동일성을 확인했다. 사전 복원은 최종 브라우저 공간을 포함하지 않는다.

최종 복원은 정확한4ccc1cf archive에서 다른 새 PG55456/볼륨을 준비하고 AWS 원본3writers 중지→58,269byte 암호화 backup off-host SHA확인→새 빈 DB 복원→인증 sanitation/quarantine→최신 독립2공간 원장·서명 readback→새 운영자 암호·명시 resume→새 F6 정상3응답→복제본3writers 중지/readback→원본 재개 순서로 수행했다. 프로젝트3/보고서20/vault28 보존, 두 baseline generation44·6→44·8, binding/digest/effect 동일/active 없음이다. 최종 backup SHA256는 a3e5cfc17e956c7318a5d3a61bcabb0b3f178f8a07416571f29f572d9c7f390f다.

최종 helper는 Astra02(gpt-6-astra/xhigh)의 사전 읽기 검토로 컨테이너 경로·UTF8·정리 finally·재개 checkpoint·최종3회 delta·정확한 template 치환을 보완했다. 첫 control은 빈form Content-Type 누락으로 verify 이전400/신규sequence0/모델0이었다. 실패 기록과 noqueued/noactive/원본 중지·새 중지 증명을 유지한 명시적 교정 시도만3응답을 실행했다. 보존 시험 첫 시도는 정상 처리가 이미 지운 evidence의 존재를 잘못 요구하여 UPDATE 이전 실패였다. result 존재를 기준으로 고쳐 사전 복제본 한 건의31일 timestamp fixture에서 실제 purge·metadata 유지·gate2와 기존 암호화 backup의 삭제 시차를 확인했다. 두 실패와 교정 모두 보존하며 실제30일 경과로 표현하지 않는다.

최종 저장 감사는 실제 vault28항목 전체(12byte 미만2개 포함·최소1byte·제외0), 합성 비밀/body/private 표식, 실제 token/key와 측정한 두 session hash를 검사했다. logical dump426,791bytes·현재 DB log17,692bytes·나머지 현행4서비스 log0bytes·JSON/JUnit41파일에서 해당 평문/hex/base64/base64url needles 노출이 없었다. 암호화 raw snapshot을 off-host에서 독립 key로 복호화·크기 검증했다. removed historical containers, physical DB/WAL, 다른 인코딩, 미설치 APM은 미측정이다. 일반 RAG 원시 답변은 worker가 일시 수신하며 고객 로컬 wire/raw 감사와 제품의 정규화 보존을 구분한다.

4ccc1cf의 실제 재배포와 정확한 원격 CI346개/235.954초·skip0 뒤 코호트9개 JSON/JUnit 불변과 수정된 public180/fresh-F6 화면을 확인했다. 브라우저 fixed-F6에 새 read-only CI를 발급해 실제 HTTPS/CLI fetch gate0·동일kind launch404·다른record/project404·철회후404를 모델0회로 확인했다. 이후 worker를 정지한 상태에서 실제 HTTPS queued취소가 신규모델0/요청0/gate2로 남는지 확인하고 두 native 공간idle/기준상태를 다시 읽었다. 기존20보고서 backup cutoff 이후의 취소 JSON/JUnit은 별도 off-host 근거다. 원본3writer를 drain/stop한 뒤 이번 AWS 자원 정리를 시작했다. 비용·삭제·최종 main CI/이슈는 후속 최종 기록에 따른다.


## 실제 정리 완료 (2026-12-01 11:14:50 UTC)

독립 복원 완료 receipt·off-host 최종backup SHA·두 native 공간idle/기준상태·원본3writer중지 확인 뒤, 원장에 기록된 이번 자원만 정리했다. VM 종료 요청11:10:10UTC, VM terminated/IPv4분리/EBS부재/전용SG·key부재 확인11:13:15UTC(20:13:15KST), 독립 API 재조회11:14:50UTC다. 기존 VPC/subnet·다른 자원은 보존했다. 종료 watcher는 cleanup이미확인으로 정상 완료했고 tunnel은 VM 종료로 끊겼다. task전용 로컬 native/model서비스·두 복원DB만 중지하고 데이터/모델/볼륨을 보존했다.

가동 시작부터 마지막 자원부재 관측까지5.6074시간 상한을6시간으로 올림하고 전송USD0.12·세금10% 예비치를 모두 넣은 총예상은USD0.2846이다. 무료 account-plan credit은 전후USD9.52이지만 집계지연을 고려하여 현금0원·차감0원으로 확정하지 않는다. 최종 실제전송량/KMS요청/과세/원화청구 미확정, 잔존 이번AWS자원0/예상잔존비용0이다. backup·암호화감사snapshot/독립key의 운영자 보존만료는2026-12-31T13:38:24Z이며 자동 로컬 삭제는 없다. 최종 기록 main 일반push·정확한SHA원격CI와 완료이슈 정리를 이어간다.
