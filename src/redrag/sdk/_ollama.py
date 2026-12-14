"""One bounded JSON reply from an explicitly chosen loopback Ollama server."""

from __future__ import annotations

import json
import re

import httpx

from redrag.sdk.ledger import LocalError


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _read(response):
    if response.status_code != 200:
        raise LocalError("local_model_unavailable")
    raw = bytearray()
    for chunk in response.iter_bytes():
        if len(raw) + len(chunk) > 24_576:
            raise LocalError("invalid_local_response")
        raw.extend(chunk)
    body = json.loads(raw, object_pairs_hook=_unique)
    if (type(body) is not dict or body["done"] is not True or body.get("done_reason") not in (None, "stop")
            or body["message"]["role"] != "assistant" or type(body["message"]["content"]) is not str):
        raise LocalError("invalid_local_response")
    return json.loads(body["message"]["content"], object_pairs_hook=_unique)


def structured_reply(instruction, text, schema, *, model, port, temperature):
    if (type(model) is not str or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,63}", model)
            or "cloud" in model.casefold() or type(port) is not int or not 1024 <= port <= 65535):
        raise LocalError("invalid_local_model")
    payload = dict(model=model, stream=False, think=False, format=schema, keep_alive="1m",
                   options={"temperature": temperature, "num_predict": 160, "num_ctx": 2048, "num_thread": 4},
                   messages=[{"role": "system", "content": instruction}, {"role": "user", "content": text}])
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(210, connect=3)) as client:
            with client.stream("POST", f"http://127.0.0.1:{port}/api/chat", json=payload) as response:
                return _read(response)
    except LocalError:
        raise
    except (httpx.HTTPError, OSError):
        raise LocalError("local_model_unavailable") from None
    except (ValueError, KeyError, TypeError, RecursionError):
        raise LocalError("invalid_local_response") from None
