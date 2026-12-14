"""Bounded URL-encoded workspace forms with exact field names."""

from urllib.parse import parse_qsl

from fastapi import Request
from starlette.requests import ClientDisconnect

from redrag.service.store import StoreError


async def read_form(request: Request, expected: set[str], *, limit: int = 8192,
                    optional: set[str] | None = None) -> dict[str, str]:
    allowed = expected | (optional or set())
    try:
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
            raise ValueError
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > limit:
                raise ValueError
            data.extend(chunk)
        pairs = parse_qsl(data.decode("ascii"), keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=len(allowed))
        values = dict(pairs)
        if len(pairs) == len(values) and expected <= values.keys() <= allowed:
            return values
    except (ValueError, UnicodeError, ClientDisconnect):
        pass
    raise StoreError("invalid_form")
