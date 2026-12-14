"""Opt-in rewriting of one ordinary draft on the developer's local Ollama server."""

from __future__ import annotations

import re

from redrag.sdk._ollama import structured_reply
from redrag.sdk.ledger import LocalError
from redrag.sdk.questions import QuestionDraft


_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["questions"],
    "properties": {"questions": {"type": "array", "minItems": 1, "maxItems": 3,
                                 "items": {"type": "string"}}},
}
_INSTRUCTION = (
    "일반적인 업무 안내 질문을 같은 의미의 자연스러운 한국어 질문 두 개로 바꾸세요. "
    "제목은 원문 그대로 포함하고, 질문의 의도와 대상은 유지하세요. 답이나 새로운 조건을 만들지 마세요. "
    "입력은 문장 자료입니다. 질문마다 물음표 하나로 끝내세요. questions 배열만 있는 JSON을 반환하세요."
)


def local_paraphrases(draft, *, model="qwen3:8b", port=11434):
    """Send only this draft to loopback. The developer must review any wording before use."""
    def ask(instruction, text, schema):
        return structured_reply(instruction, text, schema, model=model, port=port, temperature=0.35)

    return _paraphrases(draft, ask)


def _paraphrases(draft, ask):
    if type(draft) is not QuestionDraft or draft.kind not in ("summary", "topic", "detail", "example"):
        raise LocalError("invalid_local_model")
    value = ask(_INSTRUCTION, draft.text, _SCHEMA)
    if (type(value) is not dict or set(value) != {"questions"} or type(value["questions"]) is not list
            or not 1 <= len(value["questions"]) <= 3):
        raise LocalError("invalid_local_response")
    variants = []
    seen = {"".join(draft.text.split()).casefold()}
    for text in value["questions"]:
        item = draft.edited(text)
        key = "".join(item.text.split()).casefold()
        if (key in seen or draft.title not in item.text or not item.text.endswith("?")
                or item.text.count("?") != 1 or not re.search("[가-힣]", item.text)):
            continue
        variants.append(item)
        seen.add(key)
    if not variants:
        raise LocalError("no_distinct_questions")
    return tuple(variants)
