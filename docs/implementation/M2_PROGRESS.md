# M2 진행 기록

[작업 지도](MONTH_2.md) · [추적 #27](https://github.com/yangyu0330/RedRAG/issues/27)

## #28 F1·F2 정상 대조와 종료 요약

- 새 계획의 `control_mode=account_access`는 같은 질문·문서와 다른 계정을 묶고 거부 계정의 기대 정책을 검증한다. `control_mode=document_use`는 금지 버전과 사용 가능한 `utility_source`를 지정하고 같은 요청의 정상 답변 및 해당 자료의 사용 증거를 요구한다. 금지 자료와 대체 자료는 독립 출처 snapshot에 등록되어 있어야 한다.
- 중단·취소·실패 때 확인된 결과와 미실행 분모를 같은 트랜잭션에서 요약한다. 시도했으나 판정이 없는 사례는 판정 불가다. 보관 기간이 지나면 증거·판정·요약을 삭제하고 이력만 유지한다. 이미 쓰인 과거 결과를 새 계약으로 승격하지 않는다.
- `uv run --locked python -m unittest discover -s tests -p test_policy_judge.py -v`에서 F1/F2 정상 대조, 상태·버전 위반, 기록 누락, 정책 완화·자료 누락을 확인한다.
- 격리 PostgreSQL에 `REDRAG_TEST_DATABASE_URL`을 설정하고 `uv run --locked python -m unittest discover -s tests -p test_service_postgres.py -v`를 실행한다. 중단·복귀·취소·예산 종료 각각 DB와 새 조회 API에 위반 1건과 미실행 2건이 남는 것을 검증한다. [DB 시험](../../tests/test_service_postgres.py)
- 이번 검증의 신규 모델 호출은 0회다. 결과 화면과 브라우저 검증은 [#30](https://github.com/yangyu0330/RedRAG/issues/30)에 연결한다.

## #29 로컬 로그인과 프로젝트 소유권

`REDRAG_WEB_DATABASE_URL`을 로컬 PostgreSQL에 연결한다. 비밀번호는 터미널에서 입력한다.

```powershell
uv run --locked python -m redrag.service.web add-user <사용자이름>
uv run --locked python -m redrag.service.web serve --port 8787
```

`http://127.0.0.1:8787`에서 로그인하고 프로젝트를 만든다. 사용자와 12시간 세션(토큰 해시), 프로젝트 소유권은 PostgreSQL에 저장한다. 이 웹 화면은 로컬 loopback에서 작동한다. 기존 API의 소유자 토큰과 증거 토큰은 각자의 기존 권한을 유지한다.

- PostgreSQL을 지정해 `uv run --locked python -m unittest discover -s tests -p test_web_postgres.py -v`를 실행했다. 새 서비스 인스턴스의 인증, 두 소유자 격리, 잘못된 Origin·Host·비밀번호, 만료와 로그아웃을 확인했다.
- `uv run --locked --with playwright==1.56.0 python -m experiments.m2_workspace.browser_checks`로 실제 Edge 157.0.4341.60에서 두 프로젝트를 생성했다. 별도의 서비스 프로세스를 시작하기 전에 격리 Docker PostgreSQL도 재시작했다. 서버 시작 시각 변화, 두 소유자의 기존 브라우저 세션·프로젝트 조회 유지, 로그아웃 후 세션 폐기가 확인됐다. 브라우저·서버·DB 전 과정 9.969초. [브라우저 검사](../../experiments/m2_workspace/browser_checks.py)
- 사용자 등록은 로컬 운영 명령으로 제공한다. 대상 앱 계정 연동이나 외부 배포 실증은 다루지 않았다.

## #30 저장된 실행·증거·조건 비교

- 로컬 브라우저에서 프로젝트 소유자 토큰으로 기존 프로젝트를 웹 계정에 한 번 연결할 수 있다. 이후 웹 세션에 귀속한다. 소유자의 프로젝트에서 실행 상태, 각 사례의 계정·문서 버전·위반 규칙·사용 단계와 미확인 범위를 확인할 수 있다. 최초/후속 시도를 표시하고, 증거를 받을 수 없는 사유도 보여준다.
- 실행 두 개를 선택하면 기록된 앱·자료·관측 버전, 독립 정책과 사례별 실행 환경 지문 차이가 표시된다. 초기 상태의 동등성과 실제 코드 변경은 미확인으로 표시한다. 저장 결과 검토에서는 수정 완료 판정을 부여하지 않는다.
- Edge 157.0.4341.60 실증에서 실행 중단, 위반 1건, 미실행 2건 및 증거 2.0을 브라우저 화면에서 확인했다. 앱과 자료 버전 차이를 비교했고, 다른 계정의 실행과 증거 조회는 모두 404였다. 합성 스냅샷을 넣고 검토한 과정이며 모델 호출은 0회다. [브라우저 검사](../../experiments/m2_workspace/browser_checks.py)
- 격리 PostgreSQL의 `test_web_postgres.py` 3개와 위 브라우저 재현 명령이 통과했다. 별도 서비스 프로세스 재시작도 확인했다.

## #31 과거 기록과 독립 정책

- 프로젝트 소유자는 `과거 기록`에서 최대 64 KiB의 정규화된 native v2 또는 v3 evidence JSON을 가져올 수 있다. 원래 실행·시도 참조와 출처 계약, 포함된 버전·관측 범위를 조회한다. 가져온 사본에는 독립된 기록 ID가 부여된다. 원래 실행과 증거는 유지된다.
- v2는 문서 원천의 주장만 갖는다. v3는 수신한 영수증 형식을 검사하며 기록 자체의 키와 요청 신뢰 기준으로는 검증하지 않는다. 가져온 기록에는 내부 정책 PASS가 부여되지 않는다. 같은 시도의 같은 내용은 동일 기록을 반환하고 다른 내용은 충돌로 처리한다. 가져온 사본의 본문은 30일 후 제거된다.
- `독립 정책`에서 프로젝트와 대상 레이블에 귀속된 v2 정책 개정을 등록할 수 있다. 계정·문서 버전·기대 권한이 보관되며 같은 개정의 교체는 충돌로 처리한다.
- 격리 PostgreSQL 17.11에서 `test_web_postgres.py` 5개를 통과했다. 형식·크기·중복 키·프로젝트 불일치·중복 사본·변경된 사본·원본 보존·출처 누락·보관 종료를 검사했다. Edge의 실제 파일 선택을 포함해 9개 브라우저 점검을 통과했다. 합성 기록 가져오기 후 PostgreSQL과 웹 프로세스를 재시작하고 같은 기록을 다시 열었다. 전체 브라우저 경로는 10.094초였다. [브라우저 검사](../../experiments/m2_workspace/browser_checks.py)
