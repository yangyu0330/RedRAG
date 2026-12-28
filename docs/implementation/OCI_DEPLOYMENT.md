# RedRAG 공개 배포와 운영 인수인계

2026-12-29 [RedRAG](https://redrag.yangyu.click/)의 공개 HTTPS 배포를 확인했다. 당시 실행한 코드는 [32f669b](https://github.com/yangyu0330/RedRAG/commit/32f669b1322e84db361d4e4ac2b38f1a29e2cf19)다. GitHub에 푸시해도 운영 서버는 자동으로 갱신되지 않는다.

## 운영 환경

- Oracle Cloud의 공유 VM에서 Nginx가 도메인별로 HTTPS 요청을 분기한다. RedRAG는 전용 실행 계정, Python 가상환경, systemd 서비스와 별도의 PostgreSQL 인스턴스를 사용한다. 앱과 DB는 서버 내부에서만 수신한다.
- 브라우저와 개발자 환경의 SDK가 각각 HTTPS로 접속한다. MOA 챗봇, 검색 색인과 모델은 시연 PC에서 실행한다.
- [로컬 Docker 실행](RELEASE_LOCAL.md)과 [과거 AWS 시험 배포](M5_VALIDATION.md)는 별도 환경이다. 해당 스크립트를 운영 서버에 적용하지 않는다.
- 운영 PC에서는 저장소 루트의 `.cache/oci/OPERATIONS.local.md`에서 접속 방법, 서비스별 경로와 명령을 확인한다. 이 파일과 SSH 설정은 Git에서 제외된다. 다른 기기에서는 서버 소유자에게 최신 운영 정보와 접근 권한을 확인한다.

## 배포 전후 점검

~~~powershell
git status -sb
git rev-parse HEAD
curl.exe -fsS https://redrag.yangyu.click/healthz
curl.exe -sS -o NUL -w "%{http_code} %{redirect_url}" https://redrag.yangyu.click/
~~~

상태 응답은 `{"status":"ready"}`, 비로그인 첫 접속은 로그인 화면으로 303 이동이 기준이다. 웹과 DB의 상태를 확인한 뒤 별도로 워커, 기기 연결, SDK 검사와 재검사를 확인한다. 같은 서버의 기존 사이트도 배포 전후 응답을 비교한다.

## 릴리스 교체와 복구

최초 배포는 수동으로 진행했다. 아래 교체와 복구 절차는 실서버에서 리허설하지 않았다. 전환 중 RedRAG 요청이 잠시 중단될 수 있다.

1. 실제 실행 중인 커밋과 배포 후보를 비교한다. DB 마이그레이션, 기존 SDK와의 호환성, 진행 중인 검사와 예약을 검토한다.
2. 테스트한 커밋에서 실행 코드와 빌드 입력만 묶는다. 로컬 설정, 계정, 키, 시연 자료는 제외한다. 전송 전후 SHA-256을 대조하고 새 릴리스 경로에서 빌드한다.

~~~bash
git archive --format=tar.gz -o redrag-release.tar.gz HEAD src deploy/build_sdk.py pyproject.toml uv.lock
~~~

3. 서버에서 압축을 푼 새 디렉터리에서 아래 명령을 실행한다. 빌드한 SDK의 파일명과 해시를 기록한다.

~~~bash
uv sync --locked --no-dev --extra service --no-editable --python 3.12
SOURCE_DATE_EPOCH=1704067200 python3 -m deploy.build_sdk --out-dir sdk
sha256sum sdk/*.whl
~~~

4. 기존 릴리스와 서비스 설정을 보존하고 DB와 암호화 키의 보호된 복구본을 확보한다. DB 변경 전 별도 환경에서 복구 가능성을 확인한다. 앱 시작 시에도 마이그레이션이 실행된다.
5. 작업 디렉터리, Python 실행 파일과 SDK 경로를 함께 전환한다. RedRAG 서비스만 중지하고 마이그레이션 성공 후 새 설정으로 기동한다. 프록시를 변경한 경우에만 설정 검사 후 다시 읽는다. 기존 사이트와 DB 설정은 유지한다.
6. 배포 전후 점검을 반복하고 결과와 실제 커밋을 기록한다. 실패 시 DB가 이전 코드와 호환되면 기존 서비스 설정과 릴리스로 복귀한다. 호환되지 않으면 쓰기를 중단하고 격리된 DB에 복원해 검증한 뒤 전환한다.

## 검증 범위

공개 서버와 MOA 시연 사본으로 가입, 기기 승인, 독립 정책 등록, 검사, 앱 수정과 재검사를 확인했다. 방문자의 피플팀 자료 사용과 구판 출장 규정 사용을 각각 재현했다. 수정한 빌드에 같은 CSV를 다시 승인한 뒤 두 검사 모두 FAIL에서 PASS로 바뀌었다. 동일 조건에서 이전 위반이 관측되지 않았고 PC에서 실행한 CI 스크립트의 종료 코드도 각각 1에서 0으로 바뀌었다.

정기 백업, 서버 외부 복구 훈련, 장애 알림, 부하 대응, [독립 외부 개발자 검증](https://github.com/yangyu0330/RedRAG/issues/10)은 별도로 확인해야 한다.
