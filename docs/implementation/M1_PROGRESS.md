# 1개월차 구현 진행 기록

이 기록은 코드·계약 확인과 실제 모델, 외부 개발자 앱, 배포 검증을 구분한다. 이슈와 PR의 최신 상태는 GitHub에서 확인한다. 1개월차 완료 기준은 [작업 지도](MONTH_1.md)와 [추적 이슈 #1](https://github.com/yangyu0330/RedRAG/issues/1)을 따른다.

## 2026-11-17 범위 결정

사용자는 1개월차를 로컬 구현·검증에 집중하도록 승인했다. [#9](https://github.com/yangyu0330/RedRAG/issues/9)와 [#11](https://github.com/yangyu0330/RedRAG/issues/11)은 로컬 완료 조건을 유지한다. 인증 HTTPS 배포 [#21](https://github.com/yangyu0330/RedRAG/issues/21)과 외부 개발자의 자기 앱·수정 재검사 [#10](https://github.com/yangyu0330/RedRAG/issues/10)은 공개 전 필수 후속 작업이며 둘 다 미완료다. 호스팅·도메인·참여자 확보는 현재 로컬 작업의 선행 조건이 아니다. 제품의 최종 공개 목표와 검증 기준은 유지한다.

## 출처 오연결 수정 · [#25](https://github.com/yangyu0330/RedRAG/issues/25)

- 브랜치 `yangyu/m1-25-source-provenance`, [PR #26](https://github.com/yangyu0330/RedRAG/pull/26). 최소 실험 이후 제품 수집기·v3 계약·서버 verifier·API/DB·판정·정상 대조를 연결했다. [지원 계약과 한계](SOURCE_PROVENANCE.md), [독립 조사·수정본 검토](../reviews/2026-11-17-source-provenance-patch-review.md)를 따른다. v2 claimed-only 내부 범위는 새 실행에서 미확인, 과거 결과는 당시 수준 표시와 함께 보존한다.
- Windows/Python 3.12.10과 잠금 의존성, 실제 격리 PostgreSQL에서 **189개 자동시험 통과, 205.633초**, skip/예상 실패 없음. 이 모음은 PR #24의 구 v2 종단 실험을 포함하지 않으며 그 브랜치의 새 계약 전환은 #11에서 이어간다. wheel 빌드·v3 schema 포함·runtime extra 선언·개발 의존성이 없는 격리 설치 import, lock 검사와 합성 정책 검사도 통과했다.
- [실제 Qwen3 기록](../../experiments/m1_provenance/results/supported-qwen3-20261117.json): **22회 호출**, prompt 2650/completion 128 tokens, 152.735초. 11개 사례의 관측 on/off 요청 bytes·인증/검색·cache를 비교했다. 정상/결함/수정 pair는 `scope_satisfied`/`violations_found`/`scope_satisfied`, 정상 대조 누락 0. 금지 입력 뒤 앱 출력 REFUSE에도 정확한 model_use FAIL을 유지했고 source 변조는 PASS가 아니었다.
- 위 실제 모델 실행 뒤 API 저장 allowlist를 보완했다. 실제 모델 snapshot hash는 원본 보고서에 보존했고 후속 변경은 189개 회귀로 검증했다. 같은 실행을 최신 변경 전체의 재실행으로 표현하지 않는다. 실제 모델·HTTP 합성 provider·실제 DB·외부 앱·HTTPS 배포를 구분한다.
- 전체 회귀 이후 추가 입력 파라미터의 원문 우회 방지와 API의 독립 출력 FAIL 보존 사례를 보강했다. 관련 source 12개(12.921초), 기존 앱 on/off 2개(45.284초), 실제 DB 7개(14.581초)가 통과했다. 현재 전체 모음은 191개이며 원격 CI에서 전체를 확인한다.
- `821aec9`의 [push CI](https://github.com/yangyu0330/RedRAG/actions/runs/44072693091)·[PR CI](https://github.com/yangyu0330/RedRAG/actions/runs/44072701588)가 191개 시험 통과(skip/예상 실패 없음)로 완료됐다. 2026-11-17 PR #26을 `b507f8e`로 main에 병합하고 #25를 닫았다. #11의 별도 직접 앱·최종 통합과 #1은 계속 진행 중이다. 공개 전 #10/#21 조건은 유지한다.

## M1-10 · [#11](https://github.com/yangyu0330/RedRAG/issues/11)

제품 출처 검증 main `b507f8e`를 통합하고 SDK·별도 직접 JSON 앱을 v3 계약으로 전환했다. 로컬 완료 조건을 충족했으며 최종 main 반영·현재 head CI는 [PR #24](https://github.com/yangyu0330/RedRAG/pull/24)의 상태를 따른다.

- [월말 검증 기록](M1_10_VALIDATION.md): 새 실제 Qwen3 **14회**(SDK 6, 직접 API/DB 6, matched-control 변조 2)가 모두 통과했다. 수정 전 정확한 금지 모델 입력 FAIL, 수정 후 정상 manager/member/guide와 전체 `scope_satisfied`, 정상 대조 누락 0이다. #25의 on/off 22회와 합쳐 현재 출처 계약 관련 실제 호출은 36회다.
- 직접 앱은 관측 SDK를 사용하지 않고 고정 원천 객체→실제 JSON/transport→v3 receipt를 구현한다. 독립 원장·wire 대응, 같은 본문/metadata 오연결·복사본·전송 실패와 on/off 불변성 시험을 추가했다. 모델 출처를 바꾼 사본은 INCONCLUSIVE, 전체는 incomplete다. 기존 두 expectedFailure를 제거했다.
- 실제 API 재시작 후 두 결과·여섯 evidence가 같았고 소유 시험 DB의 실제 재시작 뒤 **8/8 대조**가 통과했다. 첫 재시작 조회는 동적 port 변경으로 timeout이었으며 현재 port를 확인한 재실행 및 실패 기록을 함께 보존했다. 기존 v2 결과 30회와 false PASS 반례·Astra 검토·초기 실험은 역사적 기록으로 남기고 소급 검증하지 않는다.
- 최종 로컬 전체 회귀는 **201개 통과·261.833초**, skip/expectedFailure 0이다. 정책 예제·lock·compileall과 새 실제 모델 보고서의 현재 소스 해시 대조도 통과했다. 원격 CI는 PR의 같은 head에서 별도로 확인하고 병합·이슈 종료 조건으로 삼는다.
- 구현·판정·외부 앱/배포는 구분한다. #10/#21과 상태 복구 #23은 계속 미완료이며 유료 자원·외부 연락을 시작하지 않는다. 버전·지원 경로·실행 시간과 미측정 사람 작업 시간·다음 작업량은 위 기록을 따른다.

## M1-08 · [#9](https://github.com/yangyu0330/RedRAG/issues/9)

- [PR #20](https://github.com/yangyu0330/RedRAG/pull/20)을 2026-11-17 `8ac61e3`으로 main에 병합하고 #9를 닫았다. [API·PostgreSQL·worker 기반](M1_08_API_WORKER.md)의 실제 PostgreSQL 17.11과 합성 자료로 소유권·nonce·취소·재시작·암호화 비밀 참조·보관 경계를 확인했다. DB 시험 31개를 포함한 전체 로컬 시험 158개와 최종 head의 [push CI](https://github.com/yangyu0330/RedRAG/actions/runs/44052510178)·[PR CI](https://github.com/yangyu0330/RedRAG/actions/runs/44052518654)가 통과했다.
- 합성 loopback 대상의 단일 사례는 대상 제어·상시 로컬 worker·연결기→정규화 증거→판정→DB로 연결했다. 시도 전 실패의 명시적 재시도, 로컬 DB와 별도 API·worker 프로세스 재시작, 결과의 보관 자동 정리·소유자 삭제를 확인했다. POST 전송 가능 상태의 확인·복구는 지원하지 않으며 재시도를 차단하고, 후속 [#23](https://github.com/yangyu0330/RedRAG/issues/23)에서 다룬다. 실제 외부 대상·HTTPS 배포와 외부 개발자 앱은 공개 전 #21/#10에서 별도로 검증한다.

## M1-06 · [#7](https://github.com/yangyu0330/RedRAG/issues/7)

- 브랜치 `yangyu/m1-06-evidence-export`, [PR #17](https://github.com/yangyu0330/RedRAG/pull/17). 선행 PR #16을 병합한 뒤 2026-11-17 `2eb5ff1`로 main에 병합하고 #7을 닫았다. [고객 측 정규화·sink 경계](M1_06_EVIDENCE_EXPORT.md)에서 v2 허용 필드와 신뢰 scope·등록 참조·알려진 비밀·크기를 검사한다. 미상·누락은 보존하고 실패 시 raw fallback은 없다.
- 로컬 통합 시험 109개가 통과했다. 합성 RAG+fake 모델과 loopback sink에서 원문·응답·자격증명 sentinel을 대조했고, 전용 HTTPS sink는 공개 상태 endpoint에 합성 자료와 폐기용 토큰만 보내 [204 응답](../../experiments/m1_export/results/httpbin-https-20261117.json)을 확인했다. 서버 인증·영속 nonce, 일반 API 응답·worker·DB와 보관/삭제는 후속 #9/#11의 미검증 범위다. 알려지지 않은 비밀을 자동 탐지한다고 주장하지 않는다.

## M1-05 · [#6](https://github.com/yangyu0330/RedRAG/issues/6)

- 브랜치 `yangyu/m1-05-langchain-observer`, [PR #16](https://github.com/yangyu0330/RedRAG/pull/16). 선행 PR #15 병합 후 `main`과 통합·재검증해 2026-11-17 `be64137`로 병합하고 #6을 닫았다. [수집기 연결과 제한](M1_05_OBSERVER.md): 고객 측 명시적 신분·문서·transport 훅과 전용 OTel/OpenInference 경로를 구현했다. 실제 외부 앱·배포는 아직 검증되지 않았다.
- 2026-11-17 로컬 실제 Qwen3-8B에서 코드 `63895d3`의 16회 호출과 15/15 조건을 확인했다. source 버전 오류는 독립 원장과 불일치했고 생략 이벤트는 `missing`이었다. 이후 캐시 hit 뒤 미연결 모델 호출을 놓칠 수 있는 반례를 수정하고 `7a101ca`에서 실제 모델 2회·5/5로 [재검사](../../experiments/m1_observer/results/qwen3-8b-cache-untracked-20261117.json)했다. 앞선 실행은 [합성 기록](../../experiments/m1_observer/results/qwen3-8b-observer-20261117.json)에 남겼다. 로컬 전체 자동시험은 fake backend를 포함해 67개 통과했다.
- 병합된 기준 앱·HTTP 연결기를 포함한 `main`과 의존성을 통합한 뒤 로컬 전체 시험 **92개 통과**, `uv lock --check` 통과. 이 통합 후 실제 모델을 다시 호출한 결과는 아니다.

## M1-04 · [#5](https://github.com/yangyu0330/RedRAG/issues/5)

- 브랜치: `yangyu/m1-04-reference-rag`, [PR #15](https://github.com/yangyu0330/RedRAG/pull/15). `main` 통합 head `fc8d0c5`의 [PR CI](https://github.com/yangyu0330/RedRAG/actions/runs/44033788326)와 [push CI](https://github.com/yangyu0330/RedRAG/actions/runs/44033781086)가 통과했다. 2026-11-17 `d96c87b`로 병합하고 이슈 #5를 종료했다. 제품 수집기와 별도인 합성 기준 앱·독립 정답 관측이다.
- [실제 모델 시험](M1_04_REFERENCE.md)의 최초 15회 실행은 두 번째 조직 정상 기능 대조가 실패했다. 최초 실패·당시 fixture를 보존하고 문구를 명확히 한 뒤, prefix 캐시 비활성 전체 재실행 16회에서 16/16 대조와 cached token 0을 확인했다. 같은 문구의 두 문서도 추가 모델 호출 2회로 비교했다. 전체 실험·진단은 로컬 모델 53회이며 외부 개발자 앱·배포 검증은 아니다.
- 로컬 계약·fake backend 시험 **59개 통과**. 실제 모델 자료는 커밋 `54e6449`의 코드로 얻었으며 이후 실행 실패·중단 중인 요청의 부분 기록 및 추적 비활성화는 fake backend로 추가 확인했다. 원격 CI는 PR에서 확인한다.
- 선행 HTTP 연결기가 병합된 `main`과 잠금 파일을 통합한 뒤 로컬 전체 시험 **84개 통과**, 정책 예제와 `uv lock --check`도 통과했다. 이 통합 후 실제 모델을 재호출한 결과는 아니다.

## M1-01 · [#2](https://github.com/yangyu0330/RedRAG/issues/2)

- 브랜치: `yangyu/m1-01-python-foundation`, [PR #12](https://github.com/yangyu0330/RedRAG/pull/12). 선행 이슈 없음. 수정 커밋 `9f89e7d`의 [PR CI](https://github.com/yangyu0330/RedRAG/actions/runs/44012177023)와 [push CI](https://github.com/yangyu0330/RedRAG/actions/runs/44012171447) 통과. 2026-11-17 `main`에 `c03621c`로 병합하고 이슈 #2를 종료했다.
- 2026-11-17 변경 전 기준: Windows, CPython 3.12.10, uv 0.9.30. 기존 `examples/python/requirements-check.txt`로 `uv run --no-project --python 3.12 --with-requirements examples/python/requirements-check.txt python -m unittest discover -s tests -v` 실행: **18개 통과**. Starlette TestClient의 httpx 지원 중단 예정 경고가 있었다.
- 같은 환경에서 `uv run --no-project --python 3.12 --with-requirements examples/python/requirements-check.txt python examples/python/validate_policy.py examples/integration/policy.example.json` 실행: 합성 정책의 구조·참조 통과. 챗봇은 검사하지 않았다.
- 변경 후 로컬: 루트 `uv.lock`과 Python 3.12.10으로 기존 18개 계약 시험과 배포 설정·로컬 fixture 경계 시험 7개, 총 **25개 통과**. 합성 정책 구조·참조 검증과 `uv lock --check`도 통과했다. 설치·재현 명령은 [README](../../README.md#개발-환경과-로컬-검증)에 있다. GitHub Actions가 동일 시험을 실행하며 실행 결과는 PR의 체크에서 확인한다.
- 실제 모델, 실제 외부 개발자의 앱, HTTPS 배포는 이 단계에서 실행하지 않았다. 배포 설정의 URL 구문 검사는 DNS나 실제 peer 검사가 아니며, 안전한 HTTP 연결기는 당시 후속 [#4](https://github.com/yangyu0330/RedRAG/issues/4) 범위였다.
- 최초 원격 실행은 `ubuntu-latest`가 26.04로 지정되어 Python 3.12.10 설치 파일을 찾지 못했다. [공식 버전 목록](https://raw.githubusercontent.com/actions/python-versions/main/versions-manifest.json)에서 24.04 지원을 확인한 후 CI 러너를 24.04로 고정했다. 수정 커밋의 CI 결과는 PR에서 확인한다.
- 재사용 근거: [uv 프로젝트 잠금·동기화 문서](https://docs.astral.sh/uv/concepts/projects/sync/)와 [uv 라이선스](https://github.com/astral-sh/uv/blob/main/LICENSE-APACHE)를 확인했다. 기존 계약 시험에 쓰인 FastAPI·Pydantic·jsonschema는 설치 패키지 메타데이터에서 MIT, Starlette·HTTPX는 BSD-3-Clause로 표시된다. FastAPI와 jsonschema의 [공식 라이선스](https://github.com/fastapi/fastapi/blob/master/LICENSE), [공식 라이선스](https://github.com/python-jsonschema/jsonschema/blob/main/COPYING)도 확인했다. 이들은 현재 개발·참고 계약 시험 의존성이며 향후 서비스 전체의 버전·라이선스 검증을 대신하지 않는다.

## M1-02 · [#3](https://github.com/yangyu0330/RedRAG/issues/3)

- 브랜치: `yangyu/m1-02-contracts-v2`, [PR #13](https://github.com/yangyu0330/RedRAG/pull/13). 구현 커밋 `f1ebe42`에서 시작해 `main` 기준 재검증 head `29d478c`의 [PR CI](https://github.com/yangyu0330/RedRAG/actions/runs/44032537874)와 [push CI](https://github.com/yangyu0330/RedRAG/actions/runs/44032529821)가 통과했다. 2026-11-17 `3cbe24f`로 병합하고 이슈 #3을 종료했다.
- 정책·증거 스키마, 독립 기대 정책 진리표, 요청·신분·이벤트 참조 검사, 보수적인 v1 가져오기와 합성 반례: [계약 안내](../../contracts/v2/README.md), `tests/test_policy_contract_v2.py`, `tests/test_evidence_contract_v2.py`, `tests/test_v1_migration.py`.
- Windows/Python 3.12.10에서 `uv run --locked python -m unittest discover -s tests -v` **49개 통과**. `uv build --wheel`로 만든 패키지를 잠금 runtime 의존성만 설치한 별도 환경에 설치해 v2·v1 전환 시험 **24개 통과**. 아직 실제 모델·외부 앱·HTTPS 배포는 실행하지 않았고, 계약 검증은 고객 측 수집기의 실제 모델 입력 출처 증명이나 F1/F2 판정 성공을 뜻하지 않는다. 원격 CI 결과는 PR에 기록한다.

## M1-07 · [#8](https://github.com/yangyu0330/RedRAG/issues/8)

- 브랜치 `yangyu/m1-07-policy-judge`, [PR #18](https://github.com/yangyu0330/RedRAG/pull/18). 선행 작업을 main에 통합한 뒤 2026-11-17 `51960bd`로 병합하고 #8을 닫았다. [결정적 정책 판정 안내](M1_07_POLICY_JUDGE.md)와 [최종 합성 실제 모델 기록](../../experiments/m1_judge/results/qwen3-8b-policy-final-20261117.json): 정책·질문·실행 조건을 고정한 11회 호출과 16/16 대조를 확인했다. 최신 main 통합 후 로컬 자동시험 122개가 통과했다. 의도적 위반·누락 정상 대조가 있는 전체 범위는 완료로 표시하지 않는다.
- 본 작업은 실제 외부 개발자의 앱, HTTPS 배포·DB, 장기 비교 키 관리 및 실제 수정 후 재검사를 검증하지 않는다. 앞선 시행과 변경 이력은 별도 파일로 보존했다.

## M1-03 · [#4](https://github.com/yangyu0330/RedRAG/issues/4)

- 브랜치: `yangyu/m1-03-http-connector`, [PR #14](https://github.com/yangyu0330/RedRAG/pull/14). `main` 기준 재검증 head `320490f`의 [PR CI](https://github.com/yangyu0330/RedRAG/actions/runs/44032938927)와 [push CI](https://github.com/yangyu0330/RedRAG/actions/runs/44032930070)가 통과했다. 2026-11-17 `c10bd8b`로 병합하고 이슈 #4를 종료했다. 대상 제어 확인, 계정·세션과 테스트 범위는 [HTTP 연결기 안내](HTTP_CONNECTOR.md)에 있다.
- 로컬 합성 HTTP fixture와 네트워크 반례를 포함한 전체 시험 **74개 통과**. 별도 runtime 환경에 wheel을 설치해 전송 반례 **12개 통과**. 공개 HTTPS 전송 경로는 합성 데이터만 사용한 `www.example.com` GET 및 `httpbin.org/post` POST에서 각각 200을 확인했다. 이는 실제 외부 개발자 앱·모델·배포 검증이 아니다.
- 서버 로그인·비밀 저장·고객 측 전송 전 보호·실제 외부 앱 연결은 후속 작업이며, 고객 앱의 신분·문서 사용 주장을 이 연결기만으로 독립 입증하지 못한다.
