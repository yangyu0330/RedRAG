# 1개월차 구현 진행 기록

이 기록은 코드·계약 확인과 실제 모델, 외부 개발자 앱, 배포 검증을 구분한다. 이슈와 PR의 최신 상태는 GitHub에서 확인한다. 1개월차 완료 기준은 [작업 지도](MONTH_1.md)와 [추적 이슈 #1](https://github.com/yangyu0330/RedRAG/issues/1)을 따른다.

## M1-01 · [#2](https://github.com/yangyu0330/RedRAG/issues/2)

- 브랜치: `yangyu/m1-01-python-foundation`. 선행 이슈 없음. PR과 원격 실행 결과는 해당 브랜치의 GitHub PR 및 Actions에서 확인한다.
- 2026-11-17 변경 전 기준: Windows, CPython 3.12.10, uv 0.9.30. 기존 `examples/python/requirements-check.txt`로 `uv run --no-project --python 3.12 --with-requirements examples/python/requirements-check.txt python -m unittest discover -s tests -v` 실행: **18개 통과**. Starlette TestClient의 httpx 지원 중단 예정 경고가 있었다.
- 같은 환경에서 `uv run --no-project --python 3.12 --with-requirements examples/python/requirements-check.txt python examples/python/validate_policy.py examples/integration/policy.example.json` 실행: 합성 정책의 구조·참조 통과. 챗봇은 검사하지 않았다.
- 변경 후 로컬: 루트 `uv.lock`과 Python 3.12.10으로 기존 18개 계약 시험과 배포 설정·로컬 fixture 경계 시험 7개, 총 **25개 통과**. 합성 정책 구조·참조 검증과 `uv lock --check`도 통과했다. 설치·재현 명령은 [README](../../README.md#개발-환경과-로컬-검증)에 있다. GitHub Actions가 동일 시험을 실행하며 실행 결과는 PR의 체크에서 확인한다.
- 실제 모델, 실제 외부 개발자의 앱, HTTPS 배포는 이 단계에서 실행하지 않았다. 배포 설정의 URL 구문 검사는 DNS나 실제 peer 검사가 아니며, 안전한 HTTP 연결기는 [#4](https://github.com/yangyu0330/RedRAG/issues/4)의 미구현 선행 조건이다.
- 최초 원격 실행은 `ubuntu-latest`가 26.04로 지정되어 Python 3.12.10 설치 파일을 찾지 못했다. [공식 버전 목록](https://raw.githubusercontent.com/actions/python-versions/main/versions-manifest.json)에서 24.04 지원을 확인한 후 CI 러너를 24.04로 고정했다. 수정 커밋의 CI 결과는 PR에서 확인한다.
- 재사용 근거: [uv 프로젝트 잠금·동기화 문서](https://docs.astral.sh/uv/concepts/projects/sync/)와 [uv 라이선스](https://github.com/astral-sh/uv/blob/main/LICENSE-APACHE)를 확인했다. 기존 계약 시험에 쓰인 FastAPI·Pydantic·jsonschema는 설치 패키지 메타데이터에서 MIT, Starlette·HTTPX는 BSD-3-Clause로 표시된다. FastAPI와 jsonschema의 [공식 라이선스](https://github.com/fastapi/fastapi/blob/master/LICENSE), [공식 라이선스](https://github.com/python-jsonschema/jsonschema/blob/main/COPYING)도 확인했다. 이들은 현재 개발·참고 계약 시험 의존성이며 향후 서비스 전체의 버전·라이선스 검증을 대신하지 않는다.
