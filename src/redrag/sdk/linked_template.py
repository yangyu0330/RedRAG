"""테스트 앱에서 사용하는 RedRAG 연동 예시.

연결 승인 뒤 이 파일을 테스트 코드 곁에 둡니다. 기존 요청 경로와 아래 흐름이
같을 때만 사용하세요. 앱의 권한 판단, 문서 선택, 로그인 처리는 그대로 둡니다.
"""

from redrag.sdk import Catalog
from redrag.sdk.linked import LinkedProject
from redrag.sdk.ordinary import OrdinaryRunner, OrdinaryTest


def checks(project):
    """F1~F6 정책 검사 연결. 실행할 때만 내 앱의 테스트 모듈을 가져옵니다.

    myapp.policy_tests를 내 앱에서 이미 사용하는 테스트 모듈로 바꾸세요.
    documents()는 실제 원본 객체를 반환합니다. 사전은 doc_id, version, group,
    chunk_id, text를 포함합니다. LangChain Document는 앞 네 값을 metadata에 넣고
    LlamaIndex 노드는 chunk_id 대신 node_id를 사용합니다.

    cases()는 redrag.sdk.suite.Case 객체를 반환합니다. 실제 인증 결과와 검색 후보,
    권한 확인 뒤 전달한 원본, 캐시, 모델 호출 및 반환을 기록하는 방법은
    웹의 정책 검사 연결 가이드를 확인하세요. 이 파일에 인증키를 적지 마세요.

    python -m redrag.sdk.suite redrag_integration:checks PROJECT_ID_PLACEHOLDER doctor
    python -m redrag.sdk.suite redrag_integration:checks PROJECT_ID_PLACEHOLDER preview
    python -m redrag.sdk.suite redrag_integration:checks PROJECT_ID_PLACEHOLDER publish
    """
    from myapp.policy_tests import cases, documents

    return project.suite(documents(), cases())


def preview_app(sources, *, project_metadata=None, settings=None):
    """질문이나 테스트 계정 없이 앱과 문서의 표시 정보를 먼저 준비합니다.

    sources는 검색 전 원본 목록입니다. project_metadata에는 기존 프로젝트 정보,
    settings에는 앱 설정을 넘길 수 있습니다. 경로나 비밀값이 없는지 확인하세요.
    원본 객체를 바꾸지 않고 개발 환경에서만 미리보기를 만듭니다.
    """
    project = LinkedProject("PROJECT_ID_PLACEHOLDER")
    return project, project.preview_app(sources, project_metadata=project_metadata, settings=settings)


def display_preview(project, request, app_labels):
    """제목과 설명을 공유할 때만 사용합니다. 공유할 정보를 직접 확인하세요.

    app_labels에는 name, description, framework 별칭을 넣을 수 있습니다.
    원본 문서의 title 또는 file_name, description, group과 설정의 model_id,
    retriever_id를 확인합니다. 원하지 않는 값은 비우세요.
    확인이 끝난 뒤에만 project.publish_inventory(preview)를 호출합니다.
    """
    return project.preview_inventory(request["catalog"], include_metadata=True,
                                     conditions=request["conditions"], app=app_labels)


def show_features(project, request, *, document_input=None, citations=None, cache=None, permission_updates=None):
    """선택 사항입니다. 앱이 실제 제공하는 기능을 True, False, 모름은 None으로 등록합니다.

    버전이나 자료가 바뀌면 다시 확인하세요. 이 설정은 검사를 실행하거나 정책을 바꾸지 않습니다.
    이전 F3~F6 보고서는 python -m redrag.sdk linked-history --help를 참고하세요.
    원본은 개발 환경에서만 확인하고, 필요한 경우 --publish로 확인한 요약을 보냅니다.
    """
    return project.declare_features(request["catalog"], app_version=request["app_version"],
                                    document_input=document_input, citations=citations, cache=cache,
                                    permission_updates=permission_updates)


def review_questions(project):
    """웹에서 문서별로 선택한 일반 질문을 개발 환경에서 검토합니다.

    drafts = review_questions(project)
    first = drafts[0]  # 선택한 질문이 있을 때
    edited = first.edited("복지 신청에 필요한 서류는 무엇인가요?")

    검토한 제목과 질문을 OpenAI에 보내도 될 때만 두 줄을 사용합니다.
    앱 환경의 OPENAI_API_KEY를 사용하며 호출 비용이 발생합니다.
    from redrag.sdk.openai_assist import openai_paraphrases
    alternatives = openai_paraphrases(first)

    내용을 검토한 뒤 선택한 항목의 .text를 prepare의 question으로 넘기세요.
    처음 사용한 문장을 앱 테스트에 저장하고 재검사에서 그대로 재사용하세요.
    """
    return project.selected_questions()


def approved_review(*, collection, revision, current_identity, entity, effective, source_entity, **approved):
    """답변 검토 안내

    원본 담당자가 승인한 자료와 앱의 로그인 정보를 사용합니다. prepare의 review로 넘기세요.
    entity와 effective는 믿을 수 있는 업무 대상 키와 적용 날짜입니다. 질문에서 추측하지 마세요.
    source_entity는 앱의 원본 객체에서 그 키를 읽는 함수입니다. 알 수 없으면 None을 반환하세요.
    사용자·자료·적용 범위가 바뀌면 기존 검토기를 닫고 새로 준비하세요.

    정형 자료는 계정별 승인 표를 Table.pages로 한 번 읽고 각각의 값을 등록하지 않습니다.
    from redrag.sdk.answer_review import ReferenceBook, Field, DisclosureRule
    book = ReferenceBook(project="PROJECT_ID_PLACEHOLDER", collection=collection, groups=groups)
    book.sync(manifest, mapping.pages(approved_rows))
    fields = (Field("fee", "배송비", "KRW"),)
    rules = (DisclosureRule(group, "fee", "restricted"),)
    위 항목을 사용하는 경우 book=book, fields=fields, rules=rules를 추가합니다.
    rules는 로그인한 계정에 적용할 그룹별 규칙입니다. 사용 후 book.close()를 호출하세요.

    서술형은 같은 대상·기간·권한에 맞게 별도 승인한 Excerpt 목록을 사용합니다.
    model=judge, passages=approved_passages, expected_count=approved_total을 추가합니다.
    같은 기기의 모델은 redrag.sdk.answer_privacy.LocalModel을 사용합니다.
    OpenAI로 질문·답변·선택 자료를 보내도 될 때만 앱 비밀 저장소에서 키를 읽습니다.
    from redrag.sdk.answer_review import OpenAIJudge
    judge = OpenAIJudge(api_key=app_secret, allow_external_processing=True)
    API 요금이 발생합니다. max_calls는 한 답변당 1~9회입니다. 기본은 9회입니다.
    on_evidence는 원문 확인이 승인된 기기에서만 사용하세요. 요청 ID는 record.answer.run.request입니다.
    """
    from redrag.sdk.answer_review import LinkedReview
    identity = current_identity()
    return LinkedReview(project="PROJECT_ID_PLACEHOLDER", collection=collection, revision=revision,
                        subject=identity["subject_id"], tenant_id=identity["tenant_id"],
                        entity=entity, effective=effective, source_entity=source_entity, **approved)


def prepare(*, sources, case, account, question, current_identity, build, settings,
            read_initial_state, expected_marker=None, privacy=None, review=None):
    """앱에서 로그인한 직후 호출합니다. 미리보기는 모델이나 사이트를 호출하지 않습니다.

    sources는 검색기가 실제로 반환할 원본 객체 목록입니다.
    current_identity()는 현재 요청에서 subject_id, tenant_id를 읽습니다.
    expected_marker는 정상 답변에서 기대하는 고유한 문자열입니다.
    제한 계정에서는 None을 사용합니다. 같은 질문의 다른 계정은 case를 유지하세요.
    review는 선택 사항입니다. approved_review로 만든 검토기를 전달하고 테스트 후 close()를 호출하세요.
    privacy는 기존 방식으로 따로 등록할 문장이 있을 때만 사용합니다.
    from redrag.sdk.answer_privacy import AnswerPrivacy, ProtectedFact, LocalModel
    privacy = AnswerPrivacy((ProtectedFact(doc_id, version, protected_statement),),
                            model=LocalModel(local_alias, model_revision, local_port))
    model을 생략하면 문구만 확인합니다. 모델은 신뢰하는 PC의 오프라인 llama-server만 사용하세요.
    """
    project = LinkedProject("PROJECT_ID_PLACEHOLDER")
    request = dict(
        case=case, account=account, authenticated_identity=current_identity,
        catalog=Catalog(sources), question=question, expected_answer=expected_marker,
        app_version=build, conditions=settings, read_state=read_initial_state, privacy=privacy, review=review,
    )
    return project, request


def normal_response(trace, question, *, search, authorize, select_for_model, chat, final_answer):
    """이미 사용하는 함수들을 연결합니다. 로그인 신분은 현재 앱 요청에서 읽습니다.

    search(question)                기존 검색
    authorize(documents)           권한 확인 뒤 전달할 문서
    select_for_model(documents)    AI에 실제로 넣을 문서
    chat(system, user)             HTTPX 비스트리밍 응답 객체
    final_answer(response)         앱이 최종적으로 반환하는 문자열

    앱에서 줄바꿈으로 원문을 이어 붙일 때 쓰는 예시입니다. 다른 고정 구분자는
    trace.render의 separator, prefix, suffix에 기존 값 그대로 전달하세요.
    """
    candidates = search(question)
    trace.candidates(candidates)
    visible = authorize(candidates)
    trace.context(visible)
    selected = select_for_model(visible)
    context = trace.render(selected)
    response = chat(context, question)
    trace.response(response)
    answer = final_answer(response)
    trace.answer(answer)
    return answer


def observe(project, request, **app):
    """기존 앱 테스트에서 직접 실행합니다."""
    with project.trace(**request) as trace:
        answer = normal_response(trace, request["question"], **app)
    return answer, trace.result


def wait_for_web(project, request, *, max_calls=1, **app):
    """개발 환경에서 미리 검토한 정상 질문만 등록합니다. 기본 한 건, Ctrl+C로 종료합니다.

    로그인한 테스트 계정과 허용 문서의 expected_marker를 확인하세요.
    앱에서 호출을 시작하면 과금될 수 있습니다. 웹에서 임의의 질문이나 로그인 정보를 받지 않습니다.
    """
    def run(trace, question):
        normal_response(trace, question, **app)

    OrdinaryRunner(project, [OrdinaryTest(request, run)], max_calls=max_calls).serve()


# 질문을 만들기 전이라면 먼저 이 단계를 실행할 수 있습니다.
# project, preview = preview_app(source_documents, project_metadata=app_info, settings=test_settings)
# 선택 사항입니다. OpenAI에 보낼 수 있는 발췌문과 분류 후보만 사용하세요.
# 호출 비용이 발생합니다. 제안을 검토한 뒤에만 preview를 바꾸세요.
# from redrag.sdk.openai_assist import openai_labels
# proposed = openai_labels(preview, document=(doc_id, version), excerpt=reviewed_excerpt,
#                          groups=("이용 안내", "신청 절차"))
# 공유할 내용을 직접 확인한 뒤에만 아래 호출을 사용하세요.
# project.publish_inventory(preview)
# 웹의 '가져온 정보 확인·수정'에서 저장하고 '추천 질문 고르기'를 완료한 뒤
# choices = review_questions(project)
# 문서와 버전, 질문을 검토하고 사용할 질문의 .text를 아래 question에 넣으세요.
#
# 기존 테스트에서 연결할 때의 예시입니다. 주석에 있는 이름은 앱의 값으로 바꾸세요.
#
# settings = dict(
#     model_id=config.model_id, model_revision=config.model_revision,
#     model_parameters=model_parameters, retriever_id=config.retriever_id,
#     retriever_revision=config.retriever_revision, retrieval_parameters=search_parameters,
#     index_revision=index.revision, cache_mode=config.cache_mode,
#     app_config=config.test_revision, observer_config=config.recording_revision,
#     comparison_key_version=config.comparison_key_version,
# )
#
# def read_initial_state():
#     return dict(data_revision=documents.revision, index_revision=index.revision,
#                 access_revision=permissions.revision, cache_state=cache.current_state(),
#                 session_state=session.current_state())
#
# project, request = prepare(sources=source_documents, case=test_name, account=test_alias,
#     question=question, current_identity=current_identity, build=build_version,
#     settings=settings, read_initial_state=read_initial_state, expected_marker=expected_marker)
# preview = project.preview(**request)
# 확인할 항목은 preview["missing"]에 있습니다. 준비 상태와 전송할 별칭만 로컬에서 확인하세요.
# 로그인 정보, 질문·문서 원문, 설정 전체가 있는 request 객체는 출력하지 마세요.
# answer, receipt = observe(project, request, search=retrieve, authorize=apply_existing_policy,
#     select_for_model=choose_versions, chat=existing_chat, final_answer=get_answer)
# 또는 웹에서 실행을 시작하려면 정상 질문과 로그인 신분을 확인하고 아래 함수를 실행하세요.
# wait_for_web(project, request, search=retrieve, authorize=apply_existing_policy,
#     select_for_model=choose_versions, chat=existing_chat, final_answer=get_answer, max_calls=2)
