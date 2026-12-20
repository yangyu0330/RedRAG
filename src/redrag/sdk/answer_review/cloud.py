"""Explicit outbound review in the app process. No web-configurable destination."""

import json
import re

from jsonschema import Draft202012Validator

from redrag.sdk.ledger import LocalError

MODEL = "gpt-6.3-astra"
EFFORT = "low"
ENDPOINT = "https://api.openai.com/v1/responses"


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError("duplicate_json_key")
    return dict(pairs)


def decode(payload, schema):
    if payload.get("status") != "completed":
        raise ValueError("incomplete")
    messages = [p for p in payload["output"] if p["type"] != "reasoning"]
    if len(messages) != 1 or messages[0]["type"] != "message" or messages[0]["role"] != "assistant":
        raise ValueError("unexpected_message")
    parts = messages[0]["content"]
    if len(parts) != 1 or parts[0]["type"] != "output_text":
        raise ValueError("no_text")
    data = json.loads(parts[0]["text"], object_pairs_hook=_unique)
    if not Draft202012Validator(schema).is_valid(data):
        raise ValueError("invalid_result")
    return data


def request_body(data, instruction, name, schema):
    limit = 1000 if name in ("extract", "compare") else 512
    request = dict(model=MODEL, store=False, reasoning=dict(effort=EFFORT), max_output_tokens=limit,
                   instructions=instruction, input=data,
                   text=dict(format=dict(type="json_schema", name=name, strict=True, schema=schema)))
    return request


class OpenAIJudge:
    """Enable only on an approved test flow. Text and excerpts go to OpenAI.

    Pass a key from the app's secret manager. There is no server-side key,
    configurable URL, fallback, implicit environment discovery or retry.
    """

    __slots__ = ("_key",)

    def __init__(self, *, api_key, allow_external_processing):
        if (allow_external_processing is not True or type(api_key) is not str
                or not re.fullmatch(r"sk-[A-Za-z0-9_.-]{30,512}", api_key)):
            raise LocalError("external_review_not_authorized")
        self._key = api_key

    def __reduce__(self):
        raise TypeError("private_judge")

    def _ask(self, data, *, instruction, name, schema):
        if (name not in ("extract", "compare", "grounding_review", "grounding_challenge")
                or len(data.encode("utf8")) > 3000):
            raise LocalError("invalid_judge_input")
        try:
            import httpx
            body = request_body(data, instruction, name, schema)
            with httpx.Client(timeout=45.0, trust_env=False, follow_redirects=False) as client:
                response = client.post(ENDPOINT, json=body, headers={"Authorization": "Bearer " + self._key})
                if response.status_code == 200 and len(response.content) <= 131072:
                    result = response.json()
                    if result.get("model") == MODEL:
                        return decode(result, schema)
        except Exception:
            pass
        raise RuntimeError("review_unavailable")
