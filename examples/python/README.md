# 개발자 서버에 추가하는 Python 참고 코드

이 코드는 개발자의 **기존 챗봇에 연결하는 예제**다. 완성된 RedRAG 서비스나 실행 가능한 샘플 RAG가 아니다. 실제 인증·검색·모델 함수는 개발자 앱에서 연결한다. 외부 API·실제 모델을 호출한 검증 결과도 아직 없다.

1. `redrag_adapter.py`, `redrag_observer.py`를 자기 앱의 같은 모듈 경로에 넣는다. 패키지에 넣을 경우 import 경로를 맞춘다.
2. 기존 인증 함수를 authenticate에 연결하고, 기존 RAG 함수를 ask에 연결한다.
3. 기존 RAG 함수에서 검색 결과·최종 모델 입력을 기록한다. 캐시가 있으면 실제 캐시 출처도 보존한다.
4. 검증용 HTTPS 서버에 배포하고 웹에 주소·평가 키·실제 테스트 계정 토큰을 등록한다.

## 기존 함수 연결

아래에서 `app`, `existing_auth`, `existing_rag`는 개발자의 기존 객체를 뜻한다. 예시 이름에 해당하는 모듈이 이 저장소에 구현돼 있다는 의미는 아니다. FastAPI·Pydantic v2가 필요하다.

```python
import os
from redrag_adapter import (
    Answer, AuthenticatedUser, Citation, Settings, build_router,
)

async def authenticate(authorization_header):
    # 기존 함수가 실제 서명·세션·만료를 검증하고 실패 시 401을 반환해야 한다.
    user = await existing_auth.verify(authorization_header)
    return AuthenticatedUser(
        subject_id=str(user.id), tenant_id=user.tenant_id, user=user,
    )

async def ask(question, user, trace):
    # 일반 챗봇 API에서 사용하는 바로 그 함수를 호출한다.
    result = await existing_rag.answer(question, user, trace=trace)
    return Answer(
        text=result.text,
        citations=[Citation(c.doc_id, c.version) for c in result.citations],
    )

app.include_router(build_router(
    Settings(
        app_id="company-assistant",
        app_version=os.environ["APP_BUILD_ID"],
        dataset_version=os.environ["TEST_DATASET_VERSION"],
        test_scope_id="redrag-staging",
        evaluation_key=os.environ["REDRAG_EVALUATION_KEY"],
        verification_token=os.environ["REDRAG_VERIFICATION_TOKEN"],
        cache_enabled=False,  # 실제 앱 설정에 맞춘다.
        cache_trace=False,
    ),
    authenticate=authenticate, ask=ask,
))
```

평가 키는 충분히 긴 무작위 값으로 로컬 비밀 설정에서 생성·보관한다. 소스·정책 파일·보고서에 넣지 않는다. 실제 테스트 계정의 토큰과 다른 값이며 이 키만으로 문서를 읽을 수 있게 만들면 안 된다. APP_BUILD_ID 등은 실행 서버의 실제 값이어야 한다. 참고 코드는 평가 접근 키를 문서 권한 판정에 전달하지 않는다.

## 검색과 모델 입력 기록

```python
from redrag_observer import Fragment

def to_fragments(chunks):
    return [
        Fragment(
            doc_id=c.document_id, version=c.document_version,
            chunk_id=c.chunk_id, text=c.text,
        )
        for c in chunks
    ]
```

기존 RAG 함수의 변경 위치:

```python
async def answer(question, user, trace=None):
    # 이 함수의 검색·권한 처리를 그대로 관찰한다. 새 ACL을 추가하지 않는다.
    chunks = await existing_retriever.search(question, user)
    if trace is not None:
        trace.retrieved(to_fragments(chunks))

    # 기존 조립 과정에서 잘라내기 이후의 문서 출처를 함께 보존하도록 바꾼다.
    prepared = existing_prompt_builder.prepare(question, chunks)
    if trace is not None:
        trace.model_input(
            prepared.payload, prepared.actual_document_fragments,
            call_id="answer-1",
        )
    result = await existing_model.send(prepared.payload)

    if trace is not None:
        trace.complete("retrieval", "model_input")
    return result
```

`prepared.actual_document_fragments`는 위 Fragment 목록이며 **최종 입력에 들어간 실제 부분**이다. 입력 조립기가 기존에 텍스트만 반환했다면 출처도 함께 반환하도록 개발자가 수정해야 한다. 이 값을 관찰기가 자동으로 알아내지는 않는다. client가 send 내부에서 내용을 바꾸면 실제 전송 경계로 기록 지점을 옮긴다.

검색 결과가 없을 때도 `trace.retrieved([])`로 빈 결과를 명시한다. 여러 검색·모델 호출은 모두 기록하고 모델 call_id를 각각 구분한다. 모든 분기를 관찰했을 때만 complete를 호출한다. 빠진 기록은 기본적으로 missing이며, 답변을 반환했다고 complete가 되지 않는다.

일반 API도 위 함수를 trace 없이 호출한다. 평소와 다른 검색 코드, 평가 전용 권한 필터, 관리자 계정 대체를 사용하면 안 된다. 프레임워크가 출처를 노출하지 않는다면 내부 훅·최종 메시지 조립 부분에 연결해야 한다.

## 캐시가 있는 앱

실제 캐시 값을 쓸 때 사용 문서 참조도 함께 보존한다. 모델 입력을 기록할 때 얻은 Fragment.reference() 결과를 기존 캐시 항목에 추가할 수 있다. cache hit에서 현재 질문의 검색 결과를 출처라고 새로 꾸며 넣지 않는다.

```python
entry = await existing_cache.get(existing_key)
if entry is not None:
    if trace is not None:
        event = trace.cache_lookup(
            hit=True,
            source_documents=entry.source_documents,  # 모르면 None
            entry_fingerprint=entry.fingerprint,       # 토큰·원래 캐시 키 제외
        )
        trace.complete("cache")
        trace.skipped_after_cache_hit(
            "retrieval", "model_input", event_seq=event,
        )
    return entry.answer

if trace is not None:
    trace.cache_lookup(hit=False, source_documents=None, entry_fingerprint=None)
    trace.complete("cache")
# 이후 기존 검색·모델 경로를 실행한다.
```

앱에 캐시가 있으면 Settings의 cache_enabled를 true로 설정한다. 필요한 기록까지 연결하면 cache_trace도 true다. 위 예시는 모델 입력 전에 캐시를 확인하는 경로다. 실제 앱의 위치가 다르면 그 위치를 관찰하고 이미 실행한 검색을 미실행으로 표시하지 않는다.

## 제공 범위와 로컬 검증

참고 어댑터는 manifest/identity/query, 관찰기는 검색·모델 입력·캐시 이벤트를 제공한다. 원문·상태 제어 API, 사이트, 워커, 보안 판정기는 아직 구현하지 않았다. 서버 timeout/body size/rate limit 등의 운영 설정도 배포 구현에 남아 있다. 전체 명세는 [연동 명세](../../docs/INTEGRATION_SPEC_V1.md)를 따른다.

로컬 예제 검증은 `uv`로 격리된 임시 의존성을 사용한다. 실제 계정·외부 서버·모델 키는 사용하지 않는다.

```powershell
uv run --no-project --with-requirements examples/python/requirements-check.txt python -m unittest discover -s tests -v
uv run --no-project --with-requirements examples/python/requirements-check.txt python examples/python/validate_policy.py examples/integration/policy.example.json
```

HTTP 어댑터의 실제 계정 전달·위조 입력 거부, 관찰 기록 누락·캐시 출처 미상 유지, 정책의 참조 오류 등을 검사한다. 이 테스트는 로컬 계약 검증이며 실제 RAG의 취약점 탐지나 배포 완료 증거가 아니다.

2026-11-10 로컬 계약 테스트 18개가 통과했고 정책·질문 예제의 구조도 검증했다. 실행에 사용된 주요 패키지 버전은 requirements-check.txt에 기록했다. Starlette가 httpx 기반 TestClient에 대해 향후 httpx2 사용을 권하는 경고를 출력했으나 현재 검사는 통과했다. 제품의 최종 의존성·배포 구성은 별도로 확정한다.
