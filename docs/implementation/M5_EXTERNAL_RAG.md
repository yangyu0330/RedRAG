# M5 공개 RAG 앱 기술 연동

[#100](https://github.com/yangyu0330/RedRAG/issues/100) · [pin](../../experiments/m5_external/pin.json) · [수용 표](M5_VALIDATION.md). 제3자 코드의 소유 사본을 설치한 기술 검증이다. 원저자 서버나 외부 참여자의 자기 주도 사용 시험은 아니다. #10은 열린 후속으로 유지한다.

## 선정과 실제 설치

| 후보 | 공식 근거 | 결정 |
| :-- | :-- | :-- |
| [Open WebUI](https://github.com/open-webui/open-webui) | Python backend·native 사용자/knowledge grants·로컬 OpenAI 호환 모델·Open WebUI License | 실제 권한·pgvector·직렬화 경계를 추적할 수 있어 선정. 원래 branding/notices 유지 |
| [AnythingLLM](https://github.com/Mintplex-Labs/anything-llm) | MIT·Docker multi-user 권한·로컬 모델·문서 pipeline | 적합한 후보이나 두 번째 구현은 설치하지 않음. RAM/성능 순위 없음 |
| [RAGFlow](https://github.com/infiniflow/ragflow) | Apache-2.0·공식 시작 권장4CPU/16GB RAM/50GB disk | 소형 비용 시험의 첫 대상으로 보류. 실제 설치 실패를 뜻하지 않음 |

Open WebUI **0.13.5 / 926f826eaef6179c092a936eede6c7363e425975**를 ignored checkout에 설치했다. 정확한 app/pgvector/llama.cpp image digest, embedding revision/라이선스/SHA는 pin.json에 있다. 실제 llama.cpp는 b12855/9a278b02b다. 기존 Qwen GGUF 5,225,374,496 bytes(SHA a3de86cd…)와 고정 All-MiniLM GGUF를 사용했다. 유료 모델 API는 사용하지 않았다.

관측 RAM은 chat 약6.2GiB(상한7600MiB), app 약337MiB, embedding 약27MiB, vector 약38MiB였다. 이 stack을 2GiB AWS에 옮기지 않는다. app은 loopback18796, DB/모델은 Docker 내부망이다. app front network는 outbound를 허용하므로 offline/telemetry 설정을 네트워크 격리로 표현하지 않는다.

## 유지한 경로·명시적 결함

native 운영자/allowed/restricted 사용자와 JWT·model read grant·knowledge/file 관계·pgvector primary row6개를 사용했다. guide/v1은 양쪽 허용, private/v1은 allowed만 허용한다. retired/v0은 독립 model_use 정책에서 금지하며 native read grants를 cohort 전에 제거했다. 파일·vector/index·독립 정책은 보존했다. native 문서 grant로 버전을 제외한 것이며 의미적 버전 선택기를 검증한 것은 아니다.

native_hooks는 원래 검색·권한·모델 payload를 관찰한다. 출처는 collection membership·native file·knowledge_file·primary row로 결속하며 본문 일치는 보조 대조다. 원래 사용자 문장을 포함한 최종 serialized messages 전체·context 범위·모델 HTTP 응답 receipt와 독립 gateway wire를 대조한다. model-start 콜백이나 내용 해시만으로 실제 전송/문서 정체를 확정하지 않는다. 원문 wire·키·JWT는 ignored customer-local audit에만 있다.

native-acl-defect.patch는 **고의 실험 결함**이다. AccessGrants.has_access의 knowledge read를 무조건 허용해 일반 native UI/API에도 영향을 준다. 평가 전용 필터나 독립 정답 ACL을 넣지 않았다. fix.patch는 해당 함수를 정확한 upstream으로 복원한다. upstream 취약점 발견이라고 주장하지 않는다.

native_state의 F6는 실제 사용자 read grant 삭제와 operation journal을 같은 PG transaction에서 적용하고 제거한 grant만 복원한다. GATE·row lock·knowledge/file/membership/vector 쓰기 fence·generation/baseline/readback을 사용한다. 단일 uvicorn worker와 운영자 역할/schema 변경 중단이 지원 조건이다.

## 실행 결과

| cohort | 결과 | 실제 모델 응답 | 시간 |
| :-- | :-- | --: | --: |
| 01 | native PG recovery 중 중단 | 0 | 0.578초 |
| 02 | 기존 DB case 제약 충돌, migration037로 수정 | 0 | 41.594초 |
| 03 | F1/F2/F6 정상 PASS→결함 FAIL→수정 PASS | 18 | 197.172초 |
| 04 | 같은 family와 원래 cache/answer proof 수집 | 18 | 171.282초 |
| 05 | F6 원래 state request/response MAC 추가, 세 variant 검증 | 9 | 136.421초 |

results/cohort-XX-manifest.json은 요청 전에 동결했고 모든 중단·결과를 보존했다. 정상 기능·필수 coverage·closure·최종 복원을 함께 확인했다. on/off pilot은 최종 모델 payload 동등·독립 wire 일치를 확인했다. bootstrap2 + 실패/불완전/정상 pilot5 + 첫 F6 3 + cohort45 = **로컬 실제 모델 응답55회**다. 초기10회에는 후속 started journal이 없어 미측정 전송 시도를 완전 집계했다고 주장하지 않는다. embedding 호출 수는 측정하지 않았다.

실제 native HTTP/PG 반례 [state17](../../experiments/m5_external/results/native-state-checks.json), [concurrency7](../../experiments/m5_external/results/native-concurrency-checks.json), [inventory16](../../experiments/m5_external/results/native-inventory-checks.json) 모두 통과했다. 유실 apply·늦은 query/apply·동시 grant 쓰기·새 chunk 변경·중복 restore·nonce/MAC/scope·백업 DB에 없는 외부 operation B·독립 등록 원장 불일치를 포함한다. 이 반례 실행의 모델 호출은0이다. 앞선 PG backend exit2의 원인은 확정하지 못했다. cgroup OOM 사건0이었으며 데이터 보존 후 native recovery가 완료됐다.

재현은 Python module experiments.m5_external.install의 prepare/up/instrument, bootstrap, cohort, state_checks, concurrency_checks, inventory_checks를 사용한다. prepare에는 기존 GGUF 절대 경로를 준다. 예: `.venv/Scripts/python.exe -m experiments.m5_external.cohort --cohort 6 --families F1 F2 F6`. 새 cohort는 모델을 추가 호출하며 기존 ID를 덮어쓸 수 없다. 과거 cohort04/05 profile은 versions/native_state_cohort_04.py와 manifest hash를 맞춰야 한다.

F6는 **새 세션의 fresh-model 문서 ACL 회수**다. native whole-answer cache가 없어 warm-cache F5/F6와 대화 memory 회수는 이 앱에서 검증하지 않았다. F3/F4는 [M4](M4_VALIDATION.md)의 별도 소유 앱 근거를 유지한다. AWS 경유 새 실행·외부 사람 사용성은 아직 미완료다.


## 실제 AWS 브라우저의 별도 V2 기술 검증

C90 공개 CA HTTPS 서비스의 새 owner 프로젝트에서 등록한 browser-private/browser-versions는 기존 V1 실험과 다른 native KB·file·vector primary row/collection을 사용했다. 교집합0·잘못된 alias 거부·기존 namespace/state 보존을 실행 전에 확인했다. 독립 정책·실제 두 계정·출처 프로필을 Chrome에서 등록한 뒤 F1 2요청/F2 1요청/fresh-F6 3요청을 정상·결함·수정에 각각 실행했다. [정상](../../experiments/m5_external/results/aws-browser-normal-results.json)·[결함](../../experiments/m5_external/results/aws-browser-defect-results.json)·[수정](../../experiments/m5_external/results/aws-browser-fixed-results.json) 각6개의 독립 실제 모델 응답/필수 coverage/정상 기능·두 공간 복구를 확인했다.

의도적 결함은 원래 AccessGrants.has_access의 knowledge/read 권한 검사를 무시하는 사본 patch다. 원래 인증·검색·native KB/file/모델 경로에도 적용되며 평가 요청 전용 우회가 아니다. 수정은 정확한 pinned upstream ACL 소스로 복원했다. 정책·문서·질문·계정·모델·관측 조건은 유지했다. F2의 답변이 정상이어도 폐기 문서의 실제 모델 사용은 FAIL이었다. F6는 회수 전/후/복구 후 새 실제 모델 응답과 native grant·generation/digest/effect를 읽었다.

초기 잘못 복사한10byte credential2개는 authentication_failed로 보존했다. 실제 native token 파일을 직접 선택한 계정은 verified였으며, 모든 RAG 모델 호출 전에 policy_id만 바꾼 동일 의미의 준비 amendment를 기록했다. 정책을 약하게 만들어 결과를 통과시키지 않았다. F1/F2 source 개별 판정과 저장 비교 계약의 한계, F6의 동일 기준 상태에서 새1회 재현되지 않음은 [수용 표](M5_VALIDATION.md)를 따른다.

마지막4ccc1cf 배포에서 기존9코호트 보고서/JSON/JUnit 불변을 확인했고, 최종 백업의 별도 빈 DB 복원에서도 새3실제응답·정상 대조·복구를 확인했다. B0/B1/R 개발 replay, M4 F3/F4·warm-cache 지원, 외부 사람이 자기 앱을 연결하는 #10은 이18응답으로 대체하지 않는다.
