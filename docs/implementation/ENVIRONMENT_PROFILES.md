# 로컬·AWS 실행 환경 전환

사용자 결정(2026-12-01): 두 환경의 프로젝트·계정·검사 기록은 분리해도 된다. 프로필 선택은 데이터 이관이나 AWS 자원 생성이 아니다.

저장소에서 PowerShell로 실행한다. Python/서비스 의존성은 `uv sync --locked`, 로컬 DB는 실행 중인 Docker Desktop이 필요하다.

```powershell
# 로컬 웹·DB·CI·worker 켜기 / 상태 / 데이터 유지하며 끄기
.\redrag.ps1 local up
.\redrag.ps1 local status
.\redrag.ps1 local down

# 선택한 환경을 브라우저로 열기 (로컬은 필요하면 먼저 기동)
.\redrag.ps1 use local
.\redrag.ps1 use aws
```

로컬 주소는 **http://127.0.0.1:18789**, 최초 계정은 `local-owner`다. 암호는 `.cache/environments/local/runtime/owner-password` 파일에서 로컬로 확인한다. 채팅이나 명령 인자로 넣지 않는다. `local down`은 volume·키·계정·검사 기록을 삭제하지 않는다. 다시 `local up`하면 같은 DB를 사용한다. 최초 실행은 빈 워크스페이스이며 검사할 앱·실제 계정·독립 정책·관측은 웹에서 등록한다. 기존 M5의 합성 자료나 AWS 검사 기록을 자동 복사하지 않는다.

AWS 시험 자원은 M5 검증 후 정리된 상태다. 새로 승인받아 배포한 서비스의 공개 HTTPS 주소를 등록하면 선택해 접속할 수 있다.

```powershell
.\redrag.ps1 aws set-url -Url https://실제-배포-호스트
.\redrag.ps1 aws status
.\redrag.ps1 use aws
```

`set-url`은 설정만 보존하며 실행 중이라고 표시하지 않는다. `use aws`는 기존 PublicHTTPS의 공개 DNS/실제 peer/CA/443·응답/시간 예산 검증으로 `/healthz`의 ready 응답을 확인한 뒤에만 선택한다. 꺼진 AWS 환경이나 미등록 주소를 자동 생성·복원하지 않는다. 새 AWS 배포는 [M5 배포 절차](M5_DEPLOYMENT.md)에 따라 정확한 구성·비용·가동 기간을 확인하고 자원 생성 직전 승인을 받는다. AWS가 꺼진 동안에는 AWS 사이트에 접속할 수 없다. 프로필을 로컬로 바꿔도 실행 중인 AWS 자원을 자동 종료하지는 않는다.

브라우저를 열지 않고 선택/기동을 확인하려면 `-NoOpen`을 사용한다. 브라우저 쿠키는 HTTP 로컬/HTTPS AWS의 서로 다른 origin에 귀속한다. 프로필은 `.cache/environments/local`·`aws`에 나누어 보존하며 일반 환경 변수로 공개 배포의 HTTPS 검증을 낮추지 않는다. 로컬의 명시적 `redrag-local-deployment-1` 설정은 public_origin을 받지 않고 Windows loopback에서만 웹/CI를 바인딩한다.

로컬 DB는 새 전용 Docker volume·앱 role과 loopback55457, 웹18789·CI18790을 사용한다. 관리자 DB 암호·vault key·웹 암호는 ignored 파일로만 준비한다. 이미 사용하는 포트나 다른 PID를 강제로 점유/종료하지 않는다. `local down`은 신규 작업을 drain하고 상태 복구를 확인한 뒤 worker의 정상 종료를 기다린다. 실패 시 강제 종료하지 않고 기록을 보존한다. PID/생성 시각/명령이 달라지면 종료를 거부한다.

상태 변경 공간의 독립 원장은 `.cache/environments/local/state-enrollment.json`에 보존한다. 정상 종료 시 등록된 공간을 추가할 수 있지만 이전 descriptor의 삭제·재연결을 허용하지 않는다. 복원 baseline이나 quarantine이 있으면 DB에 맞춰 원장을 새로 만들거나 범위를 늘리지 않는다. 원장이 없으면 자동 재생성하지 않고 기동을 중단한다. 상태 공간을 등록한 뒤에는 `local down`으로 정상 종료해 원장을 보존한다. 갑작스러운 중단 전에 원장에 반영되지 않은 등록이나 복원은 기존 [독립 상태 공간 확인·복원 절차](M5_DEPLOYMENT.md)를 따른다.

이 전환은 RedRAG 서비스 접속 환경의 선택이다. 외부 RAG 앱의 주소·인증·문서 정책·상태 공간을 자동으로 바꾸지 않는다. 검사할 앱은 선택한 환경에서 따로 연결한다. 기존 public HTTPS 대상 검증과 F1~F6의 판정/복구 계약을 유지한다.

2026-12-01 Windows 실행 확인: 새 전용 DB에서 로그인·프로젝트 생성 → `local down` → `local up` 후 새 로그인303·동일 프로젝트200, 같은 암호·vault 키, 웹/CI health와 세 서비스 준비 상태를 확인했다. DB만 실행되고 PID 기록이 없는 부분 기동에서도 재시작했다. `use local -NoOpen`의 선택과 미등록 AWS의 `not_configured`도 확인했다. 실행 요약은 로컬 ignored 경로 `.cache/environments/local/restart-check-before.json`·`restart-check-after.json`에 있다. 이 확인의 실제 모델 호출과 새 AWS 자원 생성은 모두 0회다. 새로운 공개 AWS 연결의 end-to-end 전환은 아직 실행하지 않았다.

`tests/test_environment_profiles.py`의 12개 회귀는 환경별 데이터 분리, 공개 설정의 HTTP 강등 거부, 공개 URL·예산 검증, 준비 실패 시 선택 거부, PID 재사용 거부, 부분 기동의 종료·재기동, 독립 원장의 축소·재연결·복원 후 확장·quarantine 덮어쓰기 거부를 확인한다. 실제 외부 RAG 앱의 검사·수정·재검증 근거는 별도의 [M5 수용 기록](M5_VALIDATION.md)을 따른다.
