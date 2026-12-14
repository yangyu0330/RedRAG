"""Opt-in rewriting of one ordinary draft on the developer's local Ollama server."""

from __future__ import annotations

import json
import re

import httpx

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


def _read(response, draft):
    if response.status_code != 200:
        raise LocalError("local_model_unavailable")
    raw = bytearray()
    for chunk in response.iter_bytes():
        if len(raw) + len(chunk) > 24_576:
            raise LocalError("invalid_local_response")
        raw.extend(chunk)
    body = json.loads(raw)
    if body["done"] is not True or body.get("done_reason") not in (None, "stop") or body["message"]["role"] != "assistant":
        raise LocalError("invalid_local_response")
    value = json.loads(body["message"]["content"])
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


def local_paraphrases(draft, *, model="qwen3:8b", port=11434):
    """Send only this draft to loopback. The developer must review any wording before use."""
    if (type(draft) is not QuestionDraft or draft.kind not in ("summary", "topic", "detail", "example")
            or type(model) is not str or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,63}", model)
            or "cloud" in model.casefold() or type(port) is not int or not 1024 <= port <= 65535):
        raise LocalError("invalid_local_model")
    payload = dict(model=model, stream=False, think=False, format=_SCHEMA, keep_alive="1m",
                   options={"temperature": 0.35, "num_predict": 160, "num_ctx": 2048, "num_thread": 4},
                   messages=[{"role": "system", "content": _INSTRUCTION},
                             {"role": "user", "content": draft.text}])
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(210, connect=3)) as client:
            with client.stream("POST", f"http://127.0.0.1:{port}/api/chat", json=payload) as response:
                return _read(response, draft)
    except LocalError:
        raise
    except (httpx.HTTPError, OSError):
        raise LocalError("local_model_unavailable") from None
    except (ValueError, KeyError, TypeError, RecursionError):
        raise LocalError("invalid_local_response") from None
