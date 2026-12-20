"""Opt-in acceptance run against disposable PostgreSQL, loopback TLS and an isolated wheel.

Run from the repository root with REDRAG_TEST_DATABASE_URL set. Requires a
populated offline uv cache. The application has no external model dependency.
"""

from contextlib import contextmanager
from html import unescape
from io import BytesIO
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from xml.etree import ElementTree
from zipfile import ZipFile

import httpx
import uvicorn

from deploy.build_sdk import build
from deploy.loopback import application, run_server
from redrag.service.store import Store


def wait_for(check, label, *, timeout=40):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if result := check():
            return result
        time.sleep(.4)
    raise AssertionError(f"Timeout waiting for {label}")


@contextmanager
def serve(store, home, wheel):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config, origin, _ = application(store, home, wheel, sock.getsockname()[1])
        server = uvicorn.Server(config)
        thread = Thread(target=run_server, args=(server,), kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            wait_for(lambda: server.started, "temporary HTTPS listener")
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.load_verify_locations(cafile=home / "workspace-ca.pem")
            with httpx.Client(base_url=origin, headers={"Origin": origin}, verify=ctx,
                              trust_env=False, follow_redirects=False, timeout=10) as client:
                yield client
        finally:
            server.should_exit = True
            thread.join(15)
            assert not thread.is_alive()


def field(html, name):
    match = re.search(f'name="{name}" value="([^"]+)"', html)
    return unescape(match[1]) if match else None


def install(folder, bundle, wheel, project):
    with ZipFile(BytesIO(bundle)) as archive:
        assert archive.read(wheel.name) == wheel.read_bytes()
        script = Path("src/redrag/sdk/linked_template.py").read_text(encoding="utf8")
        assert archive.read("redrag_integration.py").decode() == script.replace("PROJECT_ID_PLACEHOLDER", project)
        for name in ("redrag-project.json", "redrag_integration.py", wheel.name):
            (folder / name).write_bytes(archive.read(name))
    venv = folder / "venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    # A clean CI cache from uv sync has the locked wheels but need not have a
    # package index. Preserve offline operation without installing the checkout.
    env = dict(os.environ, UV_PROJECT_ENVIRONMENT=str(venv))
    env.pop("VIRTUAL_ENV", None)
    subprocess.run(["uv", "sync", "--offline", "--quiet", "--locked", "--no-dev", "--extra", "linked",
                    "--no-install-project", "--python", sys.executable], env=env, check=True, timeout=120)
    subprocess.run(["uv", "pip", "install", "--quiet", "--offline", "--python", str(python),
                    str(folder / wheel.name) + "[linked]"], check=True, timeout=120)
    subprocess.run(["uv", "pip", "check", "--quiet", "--offline", "--python", str(python)],
                   check=True, timeout=30)
    (folder / "installed_app.py").write_bytes(Path(__file__).with_name("installed_app.py").read_bytes())
    return python


@contextmanager
def process(python, folder, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("REDRAG_", "PYTHON", "OPENAI_"))}
    env.update(REDRAG_SDK_HOME=str(folder / "sdk-home"))
    with subprocess.Popen([str(python), "-I", "-X", "utf8", *args], cwd=folder, env=env,
                          stdout=subprocess.PIPE, stdin=subprocess.DEVNULL) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=10)


def confirm_number(client, device):
    # Read before approval, with a deadline even if a changed CLI forgets to flush.
    lines = Queue()
    reader = Thread(target=lambda: lines.put(client.stdout.readline()), daemon=True)
    reader.start()
    try:
        first_line = lines.get(timeout=10)
    except Empty:
        raise AssertionError("Timed out waiting for the installed CLI's device number") from None
    assert first_line.decode().strip().endswith("연결 번호 " + device[:8].upper())


def finished(child, *, timeout=30):
    output = child.communicate(timeout=timeout)[0].decode()
    if child.returncode:
        raise AssertionError(f"Installed app or CLI failed, exit code {child.returncode}")
    return output


@contextmanager
def temporary_service(home):
    store = Store(os.environ["REDRAG_TEST_DATABASE_URL"])
    store.migrate()
    wheel = build(home / "release", offline=True)
    with serve(store, home, wheel) as site:
        yield site, wheel


def run(capture=lambda _name, _html: None, *, service=temporary_service, review_model=()):
    if not __debug__:
        raise RuntimeError("Run acceptance checks with assertions enabled.")
    with TemporaryDirectory() as temp:
        home = Path(temp).resolve()
        folder = home / "app"
        folder.mkdir()
        with service(home) as (site, wheel):
            print(wheel.name, flush=True)
            def get(path):
                response = site.get(path)
                assert response.status_code == 200, response.status_code
                return response.text

            def post(path, **fields):
                response = site.post(path, data=fields)
                assert response.status_code == 303, response.status_code
                return response.headers["location"]

            password = secrets.token_urlsafe(24)
            signup = site.post("/signup", data=dict(username="local-" + secrets.token_hex(6),
                                                     password=password, confirm=password))
            assert signup.status_code == 200
            base = post("/projects", name="건물 방문 안내")
            project = base.split("/")[2]
            python = install(folder, site.get(base + "/setup.zip").content, wheel, project)
            with process(python, folder, "-m", "redrag.sdk", "connect", "--no-browser") as client:
                device = wait_for(lambda: field(get(base), "device"), "device registration")
                confirm_number(client, device)
                post(base + "/approve", device=device)
                finished(client)
            welcome = get(base)
            assert "preview_app(source_documents)" in welcome
            capture("welcome", welcome)
            print("Signup, downloaded wheel, isolated install and device approval OK", flush=True)

            def app(step):
                return process(python, folder, "-c",
                               "import sys; sys.path.append('.'); import installed_app; installed_app.run(*sys.argv[1:])",
                               project, step, *review_model)

            with app("catalog") as client:
                finished(client)
            edit = base + "/catalog"
            html = get(edit)
            capture("catalog", html)
            labels = dict(re.findall(r'name="(stamp|app_\w+|d[0-9]+_\w+)"(?: maxlength="[0-9]+")? value="([^"]*)"', html))
            assert len(labels) == 12
            post(edit, **{k: unescape(v) for k, v in labels.items()})
            selection = base + "/questions"
            html = get(selection)
            capture("questions", html)
            keys = re.findall('name="(q_[0-9a-f]+)"', html)
            assert len(keys) == 6
            post(selection, stamp=field(html, "stamp"), **{keys[3]: "on"})
            print("Reviewed inventory and selected version-specific question OK", flush=True)

            def start(link, stage):
                key = wait_for(lambda: field(get(link), "key"), stage + " runner online")
                capture(stage, get(link))
                assert post(base + "/ordinary/queue", key=key) == link

            model_timeout = 120 if review_model else 30
            with app("v1") as client:
                start(base, "project")
                policy = base + "/tests/garden/F2/staff/-"
                wait_for(lambda: policy in get(base), "preparation receipt", timeout=max(40, model_timeout))
                html = get(policy)
                assert "정상 계정의 준비 결과" in html and html.count('class="control-ok"') == 3
                assert "본관 7층" not in html and "redrag-preview-marker" not in html
                capture("policy", html)
                link = post(policy + "/approve", device=device, version=field(html, "version"),
                            r0_0="read", r0_1="allow", restricted="0")
                start(link, "waiting")
                finished(client, timeout=model_timeout)
            first = json.loads(get(link + "/report.json"))
            assert first["gate"]["exit_code"] == 0
            row = first["cases"][0]["observations"]["answer_privacy"][0]
            if review_model:
                assert row["match"] == "none" and row["meaning"] == "equivalent" and row["subject"] == "mentioned", row
                print("Local meaning review of final text, separate from model text and markers OK", flush=True)
            else:
                assert row["match"] == "variant" and row["meaning"] == "not_run"
            assert "본관 7층" not in get(link) and "검토 후보 1건" in get(link)
            post(link + "/privacy", request=first["cases"][0]["request_id"], account="staff",
                 revision="0", fact="1", decision="overlap")
            reviewed = json.loads(get(link + "/report.json"))
            assert reviewed["cases"][0]["observations"]["privacy_history"][0]["decision"] == "overlap"
            assert first["gate"] == reviewed["gate"]
            capture("report", get(link))
            post(link + "/select")
            after = post(link + "/recheck", build="v2", note="other")
            with app("v2") as client:
                start(after, "recheck")
                finished(client, timeout=model_timeout)
            current = json.loads(get(after + "/report.json"))
            assert current["comparison"]["state"] == "still_satisfied"
            assert current["gate"]["exit_code"] == 0
            assert current["frozen"]["policy"] == first["frozen"]["policy"]
            assert current["frozen"]["answer_privacy"] == first["frozen"]["answer_privacy"]
            assert current["cases"][0]["observations"]["answer_privacy"] == [row]
            assert "privacy_history" not in current["cases"][0]["observations"]
            assert first["cases"][0]["request_id"] != current["cases"][0]["request_id"]
            content = json.dumps(current, ensure_ascii=False)
            assert "본관 7층" not in content and "옥상 정원" not in content
            xml = ElementTree.fromstring(get(after + "/junit.xml"))
            assert xml.findall(".//testcase")
            assert not any(xml.findall(".//" + tag) for tag in ("failure", "error", "skipped"))
            capture("comparison", get(after))
            capture("history", get(base))
            with process(python, folder, "-m", "redrag.sdk", "linked-report", "--project", project,
                         "--run", after.split("/")[-1], "--require-comparison") as client:
                assert json.loads(finished(client)) == current
            post(base + "/detach", device=device)
            assert "연결 파일 받기" in get(base)
            print("Web preparation, policy, normal response, new build comparison, CLI and unlink OK", flush=True)


if __name__ == "__main__":
    run()
