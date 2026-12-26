"""Bound the linked web process before parsing forms or touching PostgreSQL.

Each lane has a 60 second cap per process and per presented session/device.
Recovery and health have separate capacity. Only digests of short opaque
credentials are retained. Identity and authorization are checked downstream.
"""

from __future__ import annotations

import hashlib
import math
import time
from collections import deque
from threading import Lock

from fastapi.responses import JSONResponse, PlainTextResponse

LIMITS = {
    "browse": (3600, 600),
    "edit": (1200, 120),
    "sdk": (2400, 600),
    "ci": (1200, 120),
    "settle": (360, 60),
    "health": (600, 600),
}
SETTLE = {"suite-finish", "suite-recover", "suite-abandon", "suite-resolve"}


class Window:
    def __init__(self, total, single):
        self.total, self.single = total, single
        self.entries = deque()
        self.keys = {}
        self.lock = Lock()

    def reserve(self, credential, clock=time.monotonic):
        bucket = (
            hashlib.sha256(credential.encode("utf-8")).digest()
            if credential and len(credential) <= 128
            else b""
        )
        with self.lock:
            now = clock()
            while self.entries and self.entries[0][0] <= now - 60:
                _, old = self.entries.popleft()
                self.keys[old].popleft()
                if not self.keys[old]:
                    del self.keys[old]
            # Check the global bound first. Rejected requests allocate no entries.
            if len(self.entries) >= self.total:
                return max(1, math.ceil(self.entries[0][0] + 60 - now))
            times = self.keys.setdefault(bucket, deque())
            if len(times) >= self.single:
                return max(1, math.ceil(times[0] + 60 - now))
            times.append(now)
            self.entries.append((now, bucket))
            return 0


class Limits:
    def __init__(self, cookie_name):
        self.cookie = cookie_name
        self.windows = {name: Window(*sizes) for name, sizes in LIMITS.items()}

    def check(self, request):
        path = request.url.path
        sdk = path.startswith("/app-link/")
        machine = sdk or path.startswith("/suite-ci/")
        if sdk:
            lane = "settle" if path.rsplit("/", 1)[-1] in SETTLE else "sdk"
        elif machine:
            lane = "ci"
        elif path == "/healthz":
            lane = "health"
        else:
            lane = "browse" if request.method in {"GET", "HEAD"} else "edit"
        credential = request.headers.get("authorization") if machine else request.cookies.get(self.cookie)
        retry = self.windows[lane].reserve(credential)
        if not retry:
            return None
        headers = {"Retry-After": str(retry)}
        if machine:
            return JSONResponse({"error": "request_limit"}, status_code=429, headers=headers)
        return PlainTextResponse(
            f"잠시 요청이 많습니다. {retry}초 후 다시 시도하세요.", status_code=429, headers=headers
        )
