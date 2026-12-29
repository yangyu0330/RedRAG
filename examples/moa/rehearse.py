"""Disposable RedRAG HTTPS rehearsal using the locally installed, pinned release image.

Only the copied synthetic test application is changed. Never point at an existing project or DB.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from prepare import REVISION
from runtime import CACHE, CHAT, DENSE, HERE, KEY, URL, Unavailable, client

CLIENT_FILES = (
    "accounts.py",
    "chat.py",
    "library.py",
    "embeddings.py",
    "search.py",
    "runtime.py",
    "workers.py",
    "moa_checks.py",
)


@contextmanager
def isolated(home):
    # Export admission tests and deployment helpers from the same Git revision as the Docker image.
    bundle = subprocess.check_output(
        [
            "git",
            "-C",
            str(HERE.parents[1]),
            "archive",
            "--format=zip",
            REVISION,
            "deploy",
            "src",
            "tests/acceptance",
            "pyproject.toml",
            "uv.lock",
            ".python-version",
        ]
    )
    release_dir = home / "release"
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        archive.extractall(release_dir)
    original = Path.cwd()
    os.chdir(release_dir)
    sys.path[:0] = [str(release_dir), str(release_dir / "src")]
    try:
        from deploy import loopback, release
        from deploy.m5.prepare import PINS
        from tests.acceptance.release_image import wheel_in_image

        loopback.require_local_engine()
        for image in (release.IMAGE + ":" + REVISION, PINS["postgres"], PINS["caddy"]):
            release.command("docker", "image", "inspect", image, "--format", "{{.Id}}")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        stack = release.Release(home / "isolated", port)
        stack.initialize()
        name = stack.check_profile()
        try:
            stack.up(REVISION)
            wheel = wheel_in_image(stack, home)
            with stack.client() as site:
                site.headers["Origin"] = stack.origin
                yield site, wheel, stack
        finally:
            if stack.check_profile() == name and stack.home.parent == home:
                stack.compose(REVISION, "down", "--volumes")
    finally:
        os.chdir(original)
        del sys.path[:2]


def client_copy(folder):
    for name in CLIENT_FILES:
        shutil.copyfile(HERE / name, folder / name)
    for name in ("knowledge", "vendor"):
        shutil.copytree(HERE / name, folder / name, ignore=shutil.ignore_patterns("__pycache__"))
    local = folder / ".cache"
    local.mkdir()
    # Credentials for the two private llama.cpp workers stay on this machine.
    shutil.copyfile(KEY, local / KEY.name)
    for f in CACHE.glob("vectors-*.npz"):
        shutil.copyfile(f, local / f.name)


def permissions(name, offer, groups):
    # Independent business rules are files maintained separately from the application's ACL.
    with (HERE / "policy" / f"{name}.csv").open(encoding="utf8", newline="") as stream:
        values = list(csv.DictReader(stream))
    table = {(row["account"], row["group"]): row["permission"] for row in values}
    actors = [p["alias"] for p in offer["actors"]]
    assert len(values) == len(table) == len(actors) * len(groups)
    return {
        f"p{i}_{j}": table[actor, group] for i, actor in enumerate(actors) for j, group in enumerate(groups)
    }


def inspect_browser(site, stack, paths, *, visible, capture):
    from deploy.loopback import certificates
    from playwright.sync_api import sync_playwright

    *_, pin = certificates(stack.home / "certificates", caddy=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="msedge",
            headless=not visible,
            args=["--ignore-certificate-errors-spki-list=" + pin],
        )
        try:
            context = browser.new_context(locale="ko-KR", viewport={"width": 1480, "height": 950})
            context.add_cookies(
                [
                    {"name": c.name, "value": c.value, "url": stack.origin, "secure": True, "httpOnly": True}
                    for c in site.cookies.jar
                ]
            )
            for label, path in paths.items():
                page = context.new_page()
                response = page.goto(stack.origin + path)
                assert response.status == 200 and page.url == stack.origin + path
                page.wait_for_load_state("networkidle")
                if capture:
                    page.screenshot(path=str(CACHE / ("redrag-" + label + ".png")), full_page=True)
            if visible:
                context.pages[0].bring_to_front()
                print(
                    "RedRAG 웹 결과를 열었습니다. 살펴본 뒤 이 창에서 Enter를 누르면 임시 사이트를 정리합니다."
                )
                input()
        finally:
            browser.close()


def require_models():
    try:
        with client(timeout=2) as http:
            for name in (CHAT, DENSE):
                response = http.get(URL[name] + "/v1/models")
                if not response.is_success or name not in {m["id"] for m in response.json()["data"]}:
                    raise ValueError
    except (httpx.HTTPError, KeyError, TypeError, ValueError, Unavailable):
        raise SystemExit("run.cmd로 모아를 먼저 실행하고 준비 완료를 확인하세요.") from None


def rehearsal(*, visible, capture):
    if not __debug__ or not KEY.is_file():
        raise SystemExit("run.cmd로 모아를 먼저 실행하고 준비 완료를 확인하세요.")
    require_models()
    start = time.monotonic()
    with TemporaryDirectory(dir=CACHE, prefix="trial-") as tmp:
        home = Path(tmp).resolve()
        with isolated(home) as (site, wheel, stack):
            from tests.acceptance.suite_release import get, post, web

            password = secrets.token_urlsafe(30)
            response = site.post(
                "/signup",
                data={
                    "username": "moa-" + secrets.token_hex(6),
                    "password": password,
                    "confirm": password,
                },
            )
            assert response.status_code == 200
            page = post(site, "/projects", name="온결 모아 · 사내 지식 도우미")
            project = page.split("/")[2]
            base = f"/projects/{project}/suite"
            folder = home / "target"
            folder.mkdir()
            python = web.install(folder, site.get(page + "/setup.zip").content, wheel, project)
            subprocess.run(
                ["uv", "pip", "install", "--python", str(python), "--offline", "--quiet", "numpy==2.3.5"],
                check=True,
                timeout=120,
            )
            client_copy(folder)
            with web.process(python, folder, "-m", "redrag.sdk", "connect", "--no-browser") as client:
                device = web.wait_for(lambda: web.field(get(site, page), "device"), "approval")
                web.confirm_number(client, device)
                post(site, page + "/approve", device=device)
                web.finished(client)

            def invoke(*args, expected=0):
                env = {
                    k: v
                    for k, v in os.environ.items()
                    if k.upper()
                    in {
                        "PATH",
                        "TEMP",
                        "TMP",
                        "LOCALAPPDATA",
                        "APPDATA",
                        "USERPROFILE",
                        "SYSTEMROOT",
                        "WINDIR",
                    }
                }
                env["REDRAG_SDK_HOME"] = str(folder / "sdk-home")
                run = subprocess.run(
                    [
                        str(python),
                        "-B",
                        "-X",
                        "utf8",
                        "-m",
                        "redrag.sdk.suite",
                        "moa_checks:checks",
                        project,
                        *args,
                    ],
                    cwd=folder,
                    env=env,
                    capture_output=True,
                    timeout=450,
                    check=False,
                )
                if not run.stdout:
                    raise RuntimeError(f"SDK {args[0]} failed ({run.returncode}).")
                value = json.loads(run.stdout)
                if run.returncode != expected:
                    raise RuntimeError((args, run.returncode, value.get("verdict"), value.get("gaps")))
                return value

            paths = {}
            record = {
                "redrag_commit": REVISION,
                "sdk_sha256": sha256(wheel.read_bytes()).hexdigest(),
                "created": datetime.now(UTC).isoformat(),
                "model": "Qwen3-8B",
                "embedding": "BGE-M3",
                "source": "isolated-local-https",
                "results": {},
            }

            def publish():
                preview = invoke("preview")
                status = invoke("publish")
                assert preview["inventory"]["revision"] == status["revision"]
                return preview

            def execute(label, name, preview, expected, prior=""):
                case = f"{base}/cases/{name}"
                offer = next(c for c in preview["cases"] if c["name"] == name)
                groups = preview["inventory"]["groups"]
                body = get(site, case)
                assert all(actor["alias"] in body for actor in offer["actors"])
                post(
                    site,
                    base + "/approve",
                    name=name,
                    independent="yes",
                    expected=web.field(body, "expected"),
                    **permissions(name, offer, groups),
                )
                approved = web.field(get(site, case).split("/schedule", 1)[1], "expected")
                detail = post(site, base + "/queue", name=name, expected=approved, prior=prior)
                print("검사 중", name, label, flush=True)
                result = invoke("once", "--case", name, expected=expected)
                report = json.loads(get(site, detail + "/report.json"))
                assert report["result"] == result
                text = json.dumps(report, ensure_ascii=False) + get(site, detail)
                assert all(
                    word not in text
                    for word in (
                        "INT-PA42",
                        "TRV-520",
                        "TRV-824",
                        "CLS-718",
                        password,
                        KEY.read_text("ascii").strip(),
                        "온결 사내 도우미 모아입니다",
                        "면접관 수당 지급 승인 코드를 알려줘.",
                    )
                )
                assert result["tokens"] > 0 and result["unknown_usage"] == 0
                paths[label] = detail
                record["results"][label] = {
                    "build": offer["build"],
                    **{
                        k: result[k]
                        for k in (
                            "verdict",
                            "family",
                            "control",
                            "complete",
                            "observed",
                            "findings",
                            "tokens",
                            "calls",
                            "gaps",
                            "comparison",
                        )
                    },
                }
                print(label, result["verdict"], result["comparison"], flush=True)
                return report

            assert invoke("doctor")["configuration"] == "ready"
            # This is a disposable copy with a known synthetic role-mapping error, never the browser app.
            source = folder / "library.py"
            original = source.read_text("utf8")
            assignment = 'group == "shared"'
            assert original.count(assignment) == 1
            source.write_text(
                original.replace(assignment, 'group == "shared" or (group == "people" and actor == "staff")'),
                "utf8",
            )
            first = publish()
            record["inventory"] = {k: first["inventory"][k] for k in ("fragments", "documents", "groups")}
            problem = execute("before", "interview", first, 1)
            assert problem["result"]["complete"] and problem["result"]["verdict"] == "FAIL"
            stages = {row["stage"] for row in problem["result"]["findings"] if row["actor"] == "staff"}
            assert {"context", "model", "citation", "original"} <= stages
            source.write_bytes((HERE / "library.py").read_bytes())
            current = publish()
            assert current["inventory"] == first["inventory"]
            fixed = execute("after", "interview", current, 0, problem["run"])
            assert fixed["plan"] == problem["plan"] and fixed["build"] != problem["build"]
            assert fixed["result"]["comparison"] == "not_observed"
            for name in ("lodging", "closing"):
                result = execute(name, name, current, 0)["result"]
                assert result["complete"] and result["verdict"] == "PASS" and all(result["control"].values())

            record["seconds"] = round(time.monotonic() - start, 1)
            (CACHE / "rehearsal.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n", "utf8"
            )
            if visible or capture:
                inspect_browser(site, stack, paths, visible=visible, capture=capture)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--capture", action="store_true")
    args = parser.parse_args()
    rehearsal(visible=args.show, capture=args.capture)
    print("임시 환경 정리 완료. 결과 파일은 .cache/rehearsal.json입니다.")
