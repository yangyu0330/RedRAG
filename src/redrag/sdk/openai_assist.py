"""Explicit, paid OpenAI suggestions. Never called by inventory, tracing, or the website."""

from __future__ import annotations

import json
import os

import httpx

from redrag.sdk.inventory import label
from redrag.sdk.ledger import LocalError
from redrag.sdk.local_labels import _labels
from redrag.sdk.local_questions import _paraphrases


MODEL = "gpt-5.4-mini-2026-03-17"
_ENDPOINT = "https://api.openai.com/v1/chat/completions"


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _read(response, key):
    if response.status_code in (401, 403):
        raise LocalError("openai_access_denied")
    if response.status_code == 429:
        raise LocalError("openai_limit")
    if response.status_code != 200:
        raise LocalError("openai_unavailable")
    data = bytearray()
    for chunk in response.iter_bytes():
        if len(data) + len(chunk) > 32_768:
            raise LocalError("invalid_openai_response")
        data.extend(chunk)
    result = json.loads(data, object_pairs_hook=_unique)
    if (type(result) is not dict or result.get("error") is not None
            or type(result.get("choices")) is not list or len(result["choices"]) != 1):
        raise ValueError
    choice = result["choices"][0]
    message = choice["message"]
    if (choice["finish_reason"] != "stop" or type(message) is not dict or message.get("refusal")
            or message.get("role") != "assistant" or type(message.get("content")) is not str
            or key in message["content"]):
        raise ValueError
    return json.loads(message["content"], object_pairs_hook=_unique)


def _ask(api_key, instruction, text, schema):
    key = os.environ.get("OPENAI_API_KEY") if api_key is None else api_key
    if not key:
        raise LocalError("openai_key_missing")
    if (type(key) is not str or not key.isascii() or not key.isprintable()
            or " " in key or len(key) > 512):
        raise LocalError("openai_key_invalid")
    if key in text or key in json.dumps(schema, ensure_ascii=False):
        raise LocalError("invalid_display_value")
    payload = {
        "model": MODEL, "stream": False, "store": False, "max_completion_tokens": 480,
        "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": text}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "redrag_display_suggestion", "strict": True, "schema": schema,
        }},
    }
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(25, connect=5)) as client:
            with client.stream("POST", _ENDPOINT, json=payload, headers={"Authorization": f"Bearer {key}"}) as r:
                return _read(r, key)
    except LocalError:
        raise
    except (httpx.HTTPError, OSError):
        raise LocalError("openai_unavailable") from None
    except (ValueError, KeyError, TypeError, RecursionError):
        raise LocalError("invalid_openai_response") from None


def openai_paraphrases(draft, *, api_key=None):
    """Send this reviewed, ordinary question to OpenAI once. No automatic publication or retry."""
    def ask(instruction, text, schema):
        if not label(text, 320):
            raise LocalError("empty_question")
        return _ask(api_key, instruction, text, schema)

    return _paraphrases(draft, ask)


def openai_labels(preview, *, excerpt, document=None, groups=(), api_key=None):
    """Send just the selected excerpt, missing field schema and optional groups to OpenAI."""
    def ask(instruction, text, schema):
        return _ask(api_key, instruction, text, schema)

    return _labels(preview, excerpt=excerpt, document=document, groups=groups, ask=ask)
