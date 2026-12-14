"""Try the ordinary question planner on synthetic labels. No chatbot is invoked."""

import argparse

from redrag.sdk.inventory import minimal_inventory
from redrag.sdk.questions import drafts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true", help="ask a running, local-only Ollama to reword the first draft")
    parser.add_argument("--port", type=int, default=11434)
    args = parser.parse_args()
    data = minimal_inventory("e" * 64, [("welfare", "v1")])
    data["documents"][0].update(title="복지 규정", description="임직원 혜택과 신청 절차")
    questions = drafts(data)
    for item in questions:
        print(item.text)
    if args.local:
        from redrag.sdk import LocalError
        from redrag.sdk.local_questions import local_paraphrases
        try:
            alternatives = local_paraphrases(questions[0], port=args.port)
        except LocalError as exc:
            raise SystemExit(f"기본 질문만 생성했습니다. 로컬 모델을 확인하세요 ({exc}).") from None
        for item in alternatives:
            print(item.text)


if __name__ == "__main__":
    main()
