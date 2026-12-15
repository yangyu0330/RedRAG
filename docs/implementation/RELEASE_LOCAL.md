# 단일 호스트 배포 이미지를 내 PC에서 실행하기

RedRAG 서비스 운영자나 개발자가 배포 전 웹 앱과 배포 패키지를 함께 확인하는 방법이다. 연결할 챗봇은 별도의 개발자 앱 환경에서 실행한다. 사이트에 가입한 뒤 [SDK 연결 안내](SDK_HTTPS.md)를 따른다.

## 시작

Windows에서 Git, uv, Python 3.12.10, Linux 컨테이너가 켜진 Docker Desktop과 Edge 또는 Chrome이 필요하다. 저장소의 실행할 커밋을 확인하고 PowerShell에서 다음을 실행한다.

~~~powershell
git rev-parse HEAD
uv sync --locked --python 3.12.10
.\redrag.ps1 release up
~~~

첫 실행은 이미지 빌드와 고정된 Caddy·PostgreSQL 이미지 내려받기에 시간이 걸릴 수 있다. 완료하면 전용 브라우저 프로필에 사이트가 열린다. 이 PC의 127.0.0.1 포트 18793만 사용한다. 로컬 인증서의 공개키만 해당 프로필 실행 시 신뢰한다. 시스템 인증서 설정을 바꾸지 않는다. 일반 브라우저의 인증서 경고는 건너뛰지 말고 아래 명령으로 연다.

~~~powershell
.\redrag.ps1 release status
.\redrag.ps1 release open
.\redrag.ps1 release down
~~~

중지 후 같은 작업 폴더에서 다시 up을 실행하면 계정과 프로젝트, 검사 기록이 유지된다. 새 사용자로 처음부터 사용하려면 로그아웃하고 다른 계정으로 가입한다. PC에 저장된 .cache/local-release에는 데이터베이스 인증 정보와 암호화 키가 있다. 이 폴더나 Docker 볼륨을 지우거나 공유하지 않는다. 사이트의 프로젝트별 ZIP은 해당 프로젝트의 앱 환경에만 설치한다. 모델 키는 챗봇에서 관리한다.

## 배포와 같은 부분

- Git HEAD의 배포 입력 파일만 git archive로 넘겨 deploy/m5/Dockerfile에서 웹·CI·워커가 공유할 이미지 하나를 만든다. 작업 중인 파일은 포함되지 않는다. build 명령으로 같은 커밋을 다시 빌드할 수 있다.
- 서비스는 redrag.service.deployment를 통해 실행한다. 인증, 데이터베이스 마이그레이션, 프로젝트, 기기 승인, 정책, 판정과 보고서 코드가 같다. 연결 ZIP은 컨테이너의 /app/sdk 패키지를 담는다.
- Caddy가 TLS를 종료하고 내부 서비스에 연결한다. PostgreSQL, 웹·CI 포트는 외부에 열지 않는다. 실행 시 소스 폴더나 Docker 제어 소켓을 서비스에 연결하지 않는다.

## PC에서만 달라지는 설정

전용 Docker 네트워크의 주소 공간을 공유해 Linux 호스트 네트워크를 대체한다. 공개 DNS와 공인 인증서 대신 127.0.0.1 전용 인증서를 발급한다. 로컬 연결 파일에는 그 발급자의 공개 인증서가 포함된다. 공개 HTTPS 설정은 로컬 인증서를 허용하지 않는다. 공개 DNS, 인터넷 접근, 클라우드 운영과 외부 개발자 검증은 별도 확인한다. 기존 local 명령은 종전 HTTP 환경이다.

## 배포 이미지 수용 검사

~~~powershell
.\redrag.ps1 release build
uv run --locked python -m tests.acceptance.release_image
~~~

이 검사는 임시 포트와 새 데이터베이스에서 회원가입, 설치 파일의 wheel 일치, 독립 환경 설치, 기기 승인, 문서 확인, 질문 선택, 정책, 새 검사·재검사, 보고서와 재시작을 확인한다. 마지막에 자신이 만든 Compose 프로젝트와 볼륨만 정리한다. SDK 설치에 uv의 로컬 의존성 캐시가 필요하다. 모델 응답은 합성 데이터이며 외부 API를 호출하지 않는다.
