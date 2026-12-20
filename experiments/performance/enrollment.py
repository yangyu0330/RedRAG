"""Measure first signup with generated accounts in a disposable local release.

Only a fresh loopback stack is supported. Do not collect, print or persist
submitted fields, cookies, recovery material, request bodies or response bodies.
"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import json
from pathlib import Path
import secrets
import sys
from threading import Barrier
from time import perf_counter

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd() / "src"), str(Path.cwd() / "tests"), str(Path.cwd())]

from experiments.performance.workspace import timing
from tests.acceptance.release_image import isolated_release


def signup(stack, gate):
    with stack.client() as client:
        password = secrets.token_urlsafe(24)
        values = dict(username="new-" + secrets.token_hex(8), password=password, confirm=password)
        assert client.get("/signup").status_code == 200
        gate.wait()
        start = perf_counter()
        result = client.post("/signup", headers={"Origin": stack.origin}, data=values)
        elapsed = perf_counter() - start
        if result.status_code == 429:
            assert not client.cookies and "linked-recovery" not in result.text
            return "limited", elapsed, result.headers.get("Retry-After")
        assert result.status_code == 200 and "linked-recovery" in result.text
        assert client.cookies.get("__Host-redrag_session") and client.get("/").status_code == 200
        return "created", elapsed, None


def measure(stack, group_size, repeats):
    samples = []
    with ThreadPoolExecutor(max_workers=group_size) as pool:
        for _ in range(repeats):
            gate = Barrier(group_size, timeout=10)
            futures = [pool.submit(signup, stack, gate) for _ in range(group_size)]
            samples.extend(task.result() for task in futures)
    durations = [elapsed for status, elapsed, _ in samples if status == "created"]
    return dict(group_size=group_size, repeats=repeats,
                created=timing(durations) if durations else {"n": 0},
                limited=Counter(retry or "unspecified" for status, _, retry in samples if status == "limited"))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    with redirect_stdout(sys.stderr), isolated_release() as (stack, revision):
        signup(stack, Barrier(1))
        single = measure(stack, 1, 20)
        burst = measure(stack, 4, 5)
    print(json.dumps(dict(server_revision=revision, single=single, burst=burst), indent=2))
