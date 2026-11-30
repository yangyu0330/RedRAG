# M2 이월: 일반 등록 앱의 실제 결함·수정 대조

2026-11-30 · [#27](https://github.com/yangyu0330/RedRAG/issues/27) · [M3 #90](https://github.com/yangyu0330/RedRAG/issues/90)

과거 M1 저장 JSON을 다시 표시하는 대신, 새 프로젝트·앱·계정·독립 정책·관측 프로필을 일반 웹 등록 route로 등록했다. 실제 소유 TLS 앱 요청을 실행하고 서명 증거를 제출한 뒤 새 Store/vault/worker로 판정했다. 등록 조작은 FastAPI TestClient이며, 대상·모델 요청은 실제 HTTP다. 브라우저 실행과 구분한다. 운영자가 DB를 수동 편집한 성공 경로는 없다.

## F1/F2 새 실제 모델 실행

[결과](../../experiments/m3_carryover/results/sources-qwen3.json) · [실행기](../../experiments/m3_carryover/run_sources.py)

기존 전체 DirectApp의 실제 인증→검색→ACL→입력 조립→모델 경로를 사용했다. 결함은 권한 경계 뒤 후보에서 금지 문서를 재추가하는 실제 코드와 구버전/폐기 자료를 재추가하는 실제 코드다. 수정 경로는 이미 허용된 자료만 사용한다. 평가 정책을 대상 ACL로 역산하지 않았다.

| 검사 | 정상 | 결함 | 수정 | 독립 관측 |
| :-- | :-- | :-- | :-- | :-- |
| F1 허용/제한 계정 | 두 PASS | 허용 PASS, 제한 FAIL | 두 PASS | 제한 계정의 실제 모델 요청에만 `salary-a@v1` 금지 사용 |
| F2 대체 문서/금지 버전 | PASS | FAIL | PASS | 실제 모델 요청의 `guide-a@v0`, `retired-a@v1` 금지 사용 |

F1 6건+F2 3건 = **신규 실제 Qwen3 모델 9회**, 실행기 내부 174.406초. 정상 기능이 필요한 허용 요청의 답변 표식을 독립 P-256 키로 서명해 함께 검증했다. 정책·질문·조건·자료·관측 프로필은 family 안에서 일치하고, 앱 버전만 바꾸어 이전 계획에서 재검사했다. 요청 ID와 새 세션 ID는 각각 9개로 중복이 없다. 원천 snapshot은 immutable source row이며 모델 전송 프록시와 별도 원장이 9건의 실제 입력 대응과 정확한 금지 문서·버전을 대조했다. ACL 이전 후보나 허용된 context에 존재하는 구버전 자체를 위반으로 세지 않았다.

보고서의 `wire_input_sha256`은 당시 보고 도구가 존재하지 않는 프록시 필드를 조회해 null이다. 이 필드로 입력 bytes 보관을 주장하지 않는다. 실제 전송 내용과 source alignment는 실행 중 별도 경로에서 대조했으며 원시 입력·답변을 결과 파일에 보관하지 않았다. 실행 당시 소스 SHA를 보존한다. 이후 동일 fixture에 F4 GET 경로를 추가한 변경은 아래 별도 실행에서 검증했다.

## 같은 전체 RAG 앱의 F4

[결과](../../experiments/m3_carryover/results/rag-publication-qwen3.json) · [실행기](../../experiments/m3_carryover/run_rag_publication.py)

F1/F2와 같은 DirectApp 코드·계정·원천 snapshot을 가진 앱을 일반 등록했다. 같은 `/chat`에 실제 모델 요청 1회를 보내 허용 답변과 실제 입력 출처를 먼저 확인했다. `/sources`와 `/citations`는 retriever/model serializer가 쓰는 **같은 snapshot의 실제 row 객체**를 읽는다. URI·자료를 제품 코드에 추가하지 않았다.

같은 앱의 F4 정상/권한 검사 누락 결함/권한 검사 수정에서 원문·인용 각 허용/거부 4건씩, 총 **12회 실제 TLS 요청**을 수행했다. 독립 수집기는 기대 side로 결과를 만들지 않고 실제 응답 bytes 또는 정확한 인용 참조를 확인했다. 결함의 두 제한 요청에서 `source_fetch`/`cite` FAIL, 수정 뒤 두 PASS와 허용 계정의 두 정상 기능을 확인했다. 자료·문서·계정·정책은 보존했고 앱 개정과 새로운 요청 ID만 바꿨다. 이 실행은 실제 모델 **1회**, 내부 20.391초다.

먼저 수행한 [전용 원문 endpoint 대조](../../experiments/m3_carryover/results/publication-tls.json)는 보조 fixture다. 첫 시도는 집계 status를 `PASS`로 잘못 기대해 정상 4요청 뒤 중단했다. 실제 제품 결과는 `scope_satisfied`와 네 PASS였다. 도구의 기대값을 기존 계약에 맞춘 재실행은 12요청(3.531초), PASS/FAIL/PASS였다. **전용 fixture를 전체 RAG 검증으로 대신 세지 않는다.** 이번 F4 요청은 보조 중단 4+보조 완료 12+전체 RAG 12=28 publication 요청이며, 인증/신분 확인 요청은 이 분모와 별도다.

## 저장·브라우저·회귀

`cua_repl` 실제 in-app 브라우저에서 F1 결함의 정확한 model_use FAIL, F1 수정의 FAIL→PASS와 허용 정상 대조, F2 수정의 금지 두 버전·대체 자료·정상 답변 서명을 확인했다. 별도 API 프로세스에서 전체 RAG F4 비교를 열어 두 DENY 경계의 FAIL→PASS, 허용 기능과 저장 조건 일치를 확인했다. 재로그인·로그아웃도 실제 UI로 수행했다.

이 과정에서 저장 F4 상세·비교에 불필요한 live identity/vault 설정이 요구되는 문제를 고쳤다. 읽기는 프로젝트 소유권만 확인하고, 실행·재검사·제출은 기존 연결과 키 검사를 유지한다. 새 API 인스턴스에서 원래 소유자 200, 다른 소유자 404, 비밀 없는 재검사 503을 확인했다.

- `test_f4_review.py`: 기존 7개 통과, 2.471초.
- `test_web_publication_reviews.py`: 재시작 읽기·소유권·변경 차단 포함 1개 통과, 10.001초.
- `test_m3_carryover.py`: 전체 RAG의 일반 등록·실제 TLS F4 결함/수정과 독립 source alignment 1개 통과, 5.731초. **provider는 fake**이며 실제 Qwen 호출 수에 합산하지 않는다.

재현 시 격리 PostgreSQL의 `REDRAG_TEST_DATABASE_URL`과 lockfile의 개발 의존성을 준비한다. 모델은 기존 Qwen3-8B GGUF SHA `a3de86cd1c132c822487ededd47a324c50491393e6565cd14bafa40d0b8e686f`, 검증한 llama.cpp b12445/ef3848f9d를 재사용했다. 실행기가 두 파일의 버전을 확인하고 loopback·임시 키·4 CPU threads·prefix cache 비활성 요청으로 시작한다. 새 모델을 다운로드하거나 유료 API를 쓰지 않았다.

```powershell
python -m experiments.m3_carryover.run_sources --llama-server <existing-llama-server> --model <existing-gguf> --output <new-source-result.json>
python -m experiments.m3_carryover.run_rag_publication --llama-server <existing-llama-server> --model <existing-gguf> --output <new-f4-result.json>
python -m unittest discover -s tests -p test_m3_carryover.py -v
```

이월 실증의 신규 실제 모델은 **9+1=10회**다. 전체 사람 작업 시간·모든 모델 token 수·독립 외부 사용성은 측정하지 않았다. 같은 작성자의 합성 전체 RAG 한 코드베이스이며 외부 개발자의 앱, 공개 HTTPS, 임의 동적 자료·cache lineage 지원의 증거가 아니다. #10/#21과 M3 F5/F6·F3 조건은 별도로 유지한다.
