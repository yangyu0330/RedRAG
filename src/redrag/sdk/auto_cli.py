"""Review the automatic integration locally. The server never chooses a Python module."""

from importlib import import_module
import re
import sys

from redrag.sdk.automatic import Application, _linked
from redrag.core.judge import CONDITION_IDS, CONDITION_PARAMETERS
from redrag.sdk.ledger import LocalError
from redrag.sdk.answer_privacy import AnswerPrivacy
from redrag.sdk.answer_review import OpenAIJudge
from redrag.sdk.answer_review.config import from_file


def _agree(prompt):
    return input(prompt + " [y/N] ").strip().lower() == "y"


def review(binding, *, max_calls, privacy=None, answer_review=None):
    if type(max_calls) is not int or not 1 <= max_calls <= 12:
        raise LocalError("invalid_ordinary_tests")
    preview = binding.preview()
    if answer_review is not None:
        print("자동 답변 검토 · 선택하는 질문 모두에 같은 대상과 적용 날짜를 사용합니다.")
        if answer_review._reviewer:
            for slot, field in enumerate(answer_review._reviewer.grammar.fields, 1):
                print(f"승인 열 {slot}번 · {field.name} ({field.unit})")
        if answer_review._model:
            provider = "OpenAI GPT-6.3 Astra Light" if type(answer_review._model) is OpenAIJudge else "기기 내 모델"
            print(f"질문·답변·선택 구절 전송 대상 · {provider} · 최대 {max_calls * answer_review._max_calls}회 추가 호출")
        print("웹에는 검토 지문, 분류, 순번과 건수만 추가합니다. 원문은 전송하지 않습니다.")
    if privacy is not None:
        spec = privacy._spec(binding.project._device, binding.index.catalog)
        print("최종 답변 검토 · 모든 선택 질문에 같은 기준을 적용합니다.")
        for i, (doc, version, basis) in enumerate(spec["facts"], 1):
            print(f"보호 사실 {i}번 · {doc} {version} · {basis}")
        if privacy.model:
            print(f"질문·보호 문장·최종 답변을 로컬 모델에 보냅니다. 127.0.0.1:{privacy.model.port} · {privacy.model.alias}")
            print(f"앱 요청당 최대 {len(privacy.facts)}회 추가 분류합니다. 신뢰하는 오프라인 서버인지 확인하세요.")
        else:
            print("문구만 대조합니다. 의미 분석은 실행하지 않습니다.")
    app = preview["app"]
    print("보낼 정보 ·", binding.project.config["origin"])
    print("앱 ·", app["name"], app["description"], app["framework"])
    print("모델 ·", app["model"], " / 검색기 ·", app["retriever"])
    print("테스트 별칭 ·", binding.account)
    for item in preview["documents"]:
        print("문서 ·", item["doc_id"], item["version"], item["title"], item["description"], item["group"])
    if not _agree("표시 정보와 문서 목록의 지문을 프로젝트에 보낼까요?"):
        return
    binding.publish(preview)
    while True:
        input("웹에서 정보 확인과 추천 질문 선택을 저장한 뒤 Enter를 누르세요. 종료는 Ctrl+C ")
        try:
            selected = binding.selected()
        except LocalError as exc:
            if str(exc) != "questions_changed":
                raise
            selected = ()
        if selected:
            break
        print("저장된 질문을 찾지 못했습니다.")
    tests = []
    for item in selected:
        print(f"{item.doc_id} · {item.version} · {item.text}")
        print("이 버전에만 있고 정상 답변에 나올 것으로 기대하는 짧은 문구를 입력하세요.")
        marker = input("정상 답변 확인값 (Enter로 이 질문 건너뛰기) ").strip()
        if marker:
            tests.append(binding.test(item, marker, privacy=privacy, review=answer_review))
    if not tests:
        print("선택한 테스트가 없습니다. 앱은 실행하지 않았습니다.")
        return
    print(f"질문 {len(tests)}개 · 준비 요청 포함 최대 {max_calls}건 · 웹에서 한 건씩 실행합니다.")
    if not _agree("앱의 모델 호출 비용이 발생할 수 있습니다. 요청 대기를 시작할까요?"):
        return
    if binding.selected() != selected:
        raise LocalError("questions_changed")
    runner = binding.runner(tests, max_calls=max_calls)
    print("웹 프로젝트에서 실행할 수 있습니다. 대기 종료는 Ctrl+C", flush=True)
    runner.serve()
    print("설정한 실행 한도에 도달했습니다. 웹에서 결과와 근거를 확인하세요.")


_ERRORS = {
    "invalid_review_file": "답변 검토 설정의 계정, 승인 자료, 날짜와 열 매핑을 확인하세요. OpenAI는 별도 허용과 앱 환경의 API 키가 필요합니다.",
    "review_source_changed": "승인 자료가 달라졌습니다. 새 개정과 권한을 확인한 후 다시 준비하세요.",
    "invalid_privacy_file": "로컬 검토 파일의 형식과 프로젝트·계정 별칭을 확인하세요.",
    "unknown_privacy_reference": "검토할 사실의 문서 별칭과 버전이 앱 목록에 있는지 확인하세요.",
    "source_list_required": "검색 전 원본 목록을 sources 콜백으로 연결하세요.",
    "source_metadata_required": "원본의 doc_id, version과 본문을 확인하세요. metadata 콜백으로 연결할 수 있습니다.",
    "search_boundary_required": "공개 문서 또는 권한 확인 후의 검색 결과인지 확인하세요.",
    "authenticated_identity_required": "테스트 앱의 로그인 상태와 current_identity를 확인하세요.",
    "identity_changed": "로그인이 변경됐습니다. 앱에서 다시 인증하세요.",
    "read_state_required": "앱의 초기 상태를 read_state로 연결하세요.",
    "httpx_client_required": "앱이 사용하는 동기 HTTPX 클라이언트를 확인하세요.",
    "formatter_required": "문서 결합 함수와 system_prefix를 확인하세요.",
    "normal_answer_required": "선택한 문서 버전에만 있고 질문에는 없는 확인값이 필요합니다.",
    "invalid_display_value": "제목, 설명과 계정 별칭에서 주소, 개인 정보, 비밀값과 특수 문자를 제거하세요.",
    "ordinary_interrupted": "앱 호출이나 근거 수집이 중단됐습니다. 앱과 프로젝트 기록을 확인하세요. 자동 재시도하지 않습니다.",
    "questions_changed": "선택한 문서나 질문이 바뀌었습니다. 웹에서 다시 확인하세요.",
    "connection_file_unavailable": "프로젝트 연결 파일의 위치와 기기 승인을 확인하세요.",
}


def watch(args):
    if not re.fullmatch(r"[a-zA-Z]\w*(?:\.[a-zA-Z]\w*)*:[a-zA-Z]\w*", args.application):
        print("앱 모듈과 객체를 module:app 형식으로 지정하세요.", file=sys.stderr)
        return 2
    try:
        project = _linked(args.settings)
        module, name = args.application.split(":")
        app = getattr(import_module(module), name)
        binding = Application(app, project)
        privacy = (AnswerPrivacy.from_file(args.privacy_file, project=project.config["project"], account=binding.account)
                   if args.privacy_file else None)
        if args.review_file:
            with from_file(binding, args.review_file, allow_openai=args.allow_openai_review) as prepared:
                binding.serve(max_calls=args.max_calls, privacy=privacy, answer_review=prepared)
        elif args.allow_openai_review:
            raise LocalError("invalid_review_file")
        else:
            binding.serve(max_calls=args.max_calls, privacy=privacy)
        return 0
    except (EOFError, KeyboardInterrupt):
        print("대기를 종료했습니다.")
        return 130
    except Exception as exc:
        reason = str(exc) if type(exc) is LocalError else ""
        message = _ERRORS.get(reason, "앱의 실행 환경과 연동 조건을 확인하세요. 필요하면 수동 연결 예시를 사용하세요.")
        if reason.startswith("settings_required: ") and set(reason.split(": ", 1)[1].split(", ")) <= {
                "app_version", "conditions_format", *CONDITION_IDS, *CONDITION_PARAMETERS}:
            message = "확인이 필요한 실행 설정 · " + reason.split(": ", 1)[1]
        print(message, file=sys.stderr)
        return 2
