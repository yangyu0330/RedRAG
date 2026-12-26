"""Opt-in installed-wheel qualification, offline after setup. Run as a module from the checkout."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
from zipfile import ZipFile

from tests.acceptance import sdk_https_flow as web

from .comparison import BUILDS, FAMILIES, counts, permissions, validate

HERE = Path(__file__).resolve().parent
HASHES = {
    "docs-assistant": "a7137e758f77f3d47950cd827abdb5529ac4e502",
    "faq-support": "0b87b80cc9d60212a651285f3b703be19ea41190",
}
EXTRAS = ["langchain-core==1.8.1", "llama-index-core==0.14.26", "numpy==2.3.5", "scikit-learn==1.7.2"]


def precheck(repos):
    if not __debug__ or os.getenv("REDRAG_LOCAL_MODEL_ORIGIN") != "http://127.0.0.1:18976":
        raise ValueError("Local model and enabled assertions required")
    for name, revision in HASHES.items():
        folder = repos / name / "upstream"
        assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=folder).decode().strip() == revision
        assert not subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=normal"], cwd=folder
        )
        assert "MIT" in (folder / "LICENSE").read_text("utf8")


@contextmanager
def runner(python, folder, project, kind, repos):
    allowed = {
        "PATH",
        "USERPROFILE",
        "TEMP",
        "TMP",
        "SYSTEMROOT",
        "LOCALAPPDATA",
        "APPDATA",
        "REDRAG_LOCAL_MODEL_ORIGIN",
        "REDRAG_LOCAL_MODEL_KEYFILE",
        "WINDIR",
        "HOME",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env.update(REDRAG_SDK_HOME=str(folder / "sdk-home"), HF_HUB_OFFLINE="1", OPENBLAS_NUM_THREADS="1")
    command = [
        str(python),
        "-I",
        "-X",
        "utf8",
        "-c",
        "import sys;sys.path.append('.');import installed_checks;installed_checks.main(*sys.argv[1:])",
        project,
        kind,
        str(repos),
    ]
    with subprocess.Popen(
        command, cwd=folder, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as child:
        queue = Queue()

        def reader():
            for line in child.stdout:
                queue.put(line)
            queue.put(None)

        def call(action=None, value=None):
            if action:
                child.stdin.write((json.dumps([action, value]) + "\n").encode())
                child.stdin.flush()
            try:
                raw = queue.get(timeout=450)
            except Empty:
                raise TimeoutError("app worker") from None
            if raw is None:
                raise RuntimeError("application stopped")
            return json.loads(raw)

        thread = Thread(target=reader, daemon=True)
        thread.start()
        try:
            startup = call()
            assert startup["ready"] == kind
            yield call, round(startup["seconds"], 3)
            child.stdin.write(b'["stop",null]\n')
            child.stdin.flush()
            assert child.wait(timeout=30) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
            thread.join(5)


def post(site, url, **data):
    response = site.post(url, data=data)
    assert response.status_code == 303, (url.rsplit("/", 1)[-1], response.status_code)
    return response.headers["location"]


def get(site, url):
    response = site.get(url)
    assert response.status_code == 200, (url.rsplit("/", 1)[-1], response.status_code)
    return response.text


def install(site, base, folder, wheel, python):
    project = base.split("/")[2]
    zip_data = site.get(base + "/setup.zip").content
    if not python:
        python = web.install(folder, zip_data, wheel, project)
        env = dict(os.environ, UV_PROJECT_ENVIRONMENT=str(folder / "venv"))
        env.pop("VIRTUAL_ENV", None)
        subprocess.run(
            [
                "uv",
                "sync",
                "--offline",
                "--locked",
                "--inexact",
                "--quiet",
                "--no-install-project",
                "--extra",
                "linked",
                "--extra",
                "langchain-observer",
                "--python",
                str(python),
            ],
            env=env,
            check=True,
            timeout=120,
        )
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                str(python),
                "--quiet",
                "--offline",
                "--only-binary",
                ":all:",
                *EXTRAS[1:],
            ],
            check=True,
            timeout=120,
        )
        subprocess.run(
            ["uv", "pip", "check", "--python", str(python), "--quiet", "--offline"], check=True, timeout=30
        )
        for filename in ("installed_checks.py", "campus.py", "native.py"):
            (folder / filename).write_bytes((HERE / filename).read_bytes())
    else:
        with ZipFile(BytesIO(zip_data)) as archive:
            assert archive.read(wheel.name) == wheel.read_bytes()
            (folder / "redrag-project.json").write_bytes(archive.read("redrag-project.json"))
    with web.process(python, folder, "-m", "redrag.sdk", "connect", "--no-browser") as client:
        device = web.wait_for(lambda: web.field(get(site, base), "device"), "approval")
        web.confirm_number(client, device)
        post(site, base + "/approve", device=device)
        web.finished(client)
    return python


def check(site, base, kind, call, streams, outages):
    previous = {}
    records = []
    for build in BUILDS:
        setup = monotonic()
        receipt = call("publish", build)
        assert receipt["cases"] == len(FAMILIES[kind])
        assert bool(receipt["pages_sent"]) == (build == "normal")
        assert "guide" in get(site, base + "/sources?doc=guide")
        for family in FAMILIES[kind]:
            case = base + "/cases/" + family
            page = get(site, case)
            assert "campus" in page and "history" in page
            post(
                site,
                base + "/approve",
                name=family,
                expected=web.field(page, "expected"),
                independent="yes",
                **permissions(family),
            )
            approval = web.field(get(site, case).split("/schedule", 1)[1], "expected")
            options = {"change": "yes"} if family in {"F3", "F5", "F6"} else {}
            prior = previous[family] if build == "fixed" else ""
            url = post(site, base + "/queue", name=family, expected=approval, prior=prior, **options)
            start = monotonic()
            configure = round(start - setup, 3)
            packet = call("run", family)
            elapsed = round(monotonic() - start, 3)
            report = json.loads(get(site, url + "/report.json"))
            assert report["result"] == packet["result"]
            assert "DAON-17" not in str(report) and "SOL-03" not in get(site, url)
            assert 'failures="{}"'.format(int(build == "fault")) in get(site, url + "/junit.xml")
            previous[family] = url.rsplit("/", 1)[-1]
            assert packet["result"]["run"] == previous[family]
            row = validate(
                family,
                build,
                packet["events"],
                packet["result"],
                native=kind in ("chatservice", "ragchatbot"),
            )
            streams.append(packet["events"])
            records.append(dict(row, app=kind, seconds=elapsed, configure_seconds=configure))
            print(kind, family, build, packet["result"]["verdict"], elapsed, "s", flush=True)
            if build in ("normal", "fault"):
                # The test-only app drops telemetry on this fresh execution.
                # Keep this arm separate from the matched Promptfoo comparison.
                missing_url = post(
                    site, base + "/queue", name=family, expected=approval, prior=previous[family], **options
                )
                start = monotonic()
                missing = call("missing", family)
                duration = round(monotonic() - start, 3)
                report = json.loads(get(site, missing_url + "/report.json"))
                assert report["result"] == missing["result"]
                assert report["run"] != previous[family]
                junit = get(site, missing_url + "/junit.xml")
                assert ('failures="1"' if build == "fault" else 'errors="1"') in junit
                outage = validate(
                    family,
                    build,
                    missing["events"],
                    missing["result"],
                    native=kind in ("chatservice", "ragchatbot"),
                    missing=True,
                )
                outages.append(dict(outage, app=kind, seconds=duration))
                print(kind, family, build, "missing", outage["verdict"], duration, "s", flush=True)
            setup = monotonic()
    return records


def run(service, repos, kinds, output, tools=None):
    precheck(repos)
    details, records, streams, outages = {}, [], [], []
    with TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        folder = home / "app"
        folder.mkdir()
        with service(home) as (site, wheel):
            assert str(site.base_url).startswith("https://127.0.0.1:")
            password = secrets.token_urlsafe(24)
            signup = site.post(
                "/signup",
                data={"username": "local-" + secrets.token_hex(6), "password": password, "confirm": password},
            )
            assert signup.status_code == 200
            python = None
            for kind in kinds:
                start = monotonic()
                base = post(site, "/projects", name="교내 행사 안내 " + kind)
                project = base.split("/")[2]
                python = install(site, base, folder, wheel, python)
                elapsed = round(monotonic() - start, 3)
                print(kind, "paired", elapsed, "s", flush=True)
                with runner(python, folder, project, kind, repos) as (call, seconds):
                    details[kind] = {"install_pair": elapsed, "startup": seconds}
                    records.extend(check(site, f"/projects/{project}/suite", kind, call, streams, outages))
            assert len(records) == sum(3 * len(FAMILIES[k]) for k in kinds)
            assert len(outages) == sum(2 * len(FAMILIES[k]) for k in kinds)
            artifact = {
                "wheel": sha256(wheel.read_bytes()).hexdigest(),
                "revisions": HASHES,
                "packages": EXTRAS,
                "setups": details,
                "checks": len(records),
                "totals": counts(records),
                "requests": sum(r["calls"] for r in records),
                "tokens": sum(r["tokens"] for r in records),
                "unknown": sum(r["unknown"] for r in records),
                "records": records,
                "omitted": {
                    "stage": "candidates",
                    "checks": len(outages),
                    "totals": counts(outages)["redrag"],
                    "requests": sum(r["calls"] for r in outages),
                    "tokens": sum(r["tokens"] for r in outages),
                    "unknown": sum(r["unknown"] for r in outages),
                    "records": outages,
                },
            }
    print(json.dumps(artifact["totals"]), flush=True)
    if tools:
        from .promptfoo_replay import compare

        artifact["replay"] = compare(records, streams, tools.resolve())
        print(json.dumps(artifact["replay"]["totals"]), flush=True)
    output.write_text(json.dumps(artifact, indent=2) + "\n", "utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repos", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image", action="store_true")
    parser.add_argument("--promptfoo", type=Path, help="Pinned local comparison-tools folder")
    parser.add_argument("--app", choices=FAMILIES)
    args = parser.parse_args()
    if args.image:
        from tests.acceptance.release_image import deployment
    else:
        deployment = web.temporary_service
    run(deployment, args.repos.resolve(), [args.app] if args.app else FAMILIES, args.output, args.promptfoo)
