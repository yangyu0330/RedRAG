"""Time a downloaded SDK and the sources page of a disposable local release.

Run on a built commit only. The child imports from the installed wheel and
writes only timings, request sizes and counts. No application or API key is needed.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import secrets
import statistics
from collections import Counter
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import httpx


def rows(updated):
    for n in range(int(updated), 10_000):
        for version in ("old", "current"):
            for part in ("a", "b", "c"):
                yield {
                    "doc_id": f"book-{n}",
                    "version": version,
                    "group": "changed" if updated and n == 3 else f"section-{n % 32:02d}",
                    "chunk_id": part,
                    "text": f"Entry {n} {part} {version}" + (" amended" if n == 9 and updated else ""),
                }


def ms(started):
    return round((perf_counter() - started) * 1000, 3)


def installed(project):
    from redrag.sdk.linked import LinkedProject
    from redrag.sdk.suite_inventory import Corpus

    client = LinkedProject(project)
    transport = httpx.Client.send
    output = {}
    actions = Counter()
    sizes = []

    def measured(self, request, *args, **kwargs):
        actions[request.url.path.rsplit("/", 1)[-1]] += 1
        sizes.append(len(request.content))
        return transport(self, request, *args, **kwargs)

    def sync(updated):
        actions.clear()
        sizes.clear()
        gc.collect()
        start = perf_counter()
        corpus = Corpus(client._device, rows(updated))
        built = ms(start)
        split = perf_counter()
        with patch.object(httpx.Client, "send", measured):
            result = corpus.sync(client)
        sync_ms, total = ms(split), ms(start)
        assert result["documents"] == 20_000 - 2 * updated
        assert result["fragments"] == 60_000 - 6 * updated
        assert 0 < max(sizes) <= 262144
        assert actions["inventory-status"] == 1
        return {
            "build_ms": built,
            "sync_ms": sync_ms,
            "total_ms": total,
            "pages": result["pages_sent"],
            "max_body": max(sizes),
            "actions": dict(actions),
            "requests": len(sizes),
        }

    for name in ("initial", "same", "incremental"):
        output[name] = sync(name == "incremental")
    assert output["initial"]["pages"] == 128 and output["same"]["pages"] == 0
    assert 1 <= output["incremental"]["pages"] <= 6
    print(json.dumps(output))


def measure(site, base, count):
    from tests.acceptance.suite_release import get

    checks = {
        "first": ("", 50, "<td>book-1</td>"),
        "last": ("?offset=19950", 48, "<td>book-9999</td>"),
        "exact": ("?doc=book-3", 2, "<td>changed</td>"),
        "deleted": ("?doc=book-0", 0, None),
    }
    result = {key: [] for key in checks}
    for i in range(count + 1):
        for key, (query, expected, text) in checks.items():
            start = perf_counter()
            content = get(site, base + "/sources" + query)
            elapsed = ms(start)
            assert content.count("<tr><td>") == expected, (key, content.count("<tr><td>"))
            assert text is None or content.count(text) == 2
            assert "<td>book-0</td>" not in content
            if i:
                result[key].append(elapsed)
    return result


def stats(samples):
    return {
        "n": len(samples),
        "median_ms": round(statistics.median(samples), 3),
        "p95_ms": sorted(samples)[ceil(0.95 * len(samples)) - 1],
    }


def run(output, rounds, visits):
    from tests.acceptance import sdk_https_flow as web
    from tests.acceptance.suite_release import get, post, service

    trials = []
    with TemporaryDirectory() as root:
        home = Path(root)
        with service(home, image=True) as (site, wheel, _, stack):
            data = {
                "format": "inventory-https-1",
                "revision": stack[1],
                "wheel": hashlib.sha256(wheel.read_bytes()).hexdigest(),
                "trials": trials,
            }
            password = secrets.token_urlsafe(24)
            signup = {"username": "local-" + secrets.token_hex(6), "password": password, "confirm": password}
            assert site.post("/signup", data=signup).status_code == 200
            for i in range(rounds):
                folder = home / f"sample{i}"
                folder.mkdir()
                url = post(site, "/projects", name=f"catalog {i}")
                project = url.split("/")[2]
                python = web.install(folder, site.get(url + "/setup.zip").content, wheel, project)
                with web.process(python, folder, "-m", "redrag.sdk", "connect", "--no-browser") as child:
                    device = web.wait_for(lambda url=url: web.field(get(site, url), "device"), "approval")
                    web.confirm_number(child, device)
                    post(site, url + "/approve", device=device)
                    web.finished(child)
                with web.process(python, folder, str(Path(__file__).resolve()), "--paired", project) as child:
                    result = json.loads(web.finished(child, timeout=240))
                print(i + 1, "upload", result, flush=True)
                timings = measure(site, f"/projects/{project}/suite", visits)
                print(i + 1, "read", {k: stats(v) for k, v in timings.items()}, flush=True)
                trials.append({"upload": result, "read": timings})
    data["upload"] = {
        key: stats([t["upload"][key]["total_ms"] for t in trials]) for key in trials[0]["upload"]
    }
    data["read"] = {key: stats([s for t in trials for s in t["read"][key]]) for key in trials[0]["read"]}
    output.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf8")
    print(data["upload"], data["read"])


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("--paired")
    parser.add_argument("--rounds", type=int, choices=range(1, 6), default=3)
    parser.add_argument("--visits", type=int, choices=range(1, 26), default=12)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.paired:
        installed(args.paired)
    elif args.output:
        run(args.output, args.rounds, args.visits)
    else:
        parser.error("--output required")
