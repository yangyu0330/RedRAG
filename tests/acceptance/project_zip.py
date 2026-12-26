"""Exercise installation and approval with the same ZIP a user downloads."""

import json
import os
import secrets
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.acceptance.sdk_https_flow import field, temporary_service, wait_for


def _fresh_install(site, home, name):
    app = home / name
    app.mkdir()
    created = site.post("/projects", data={"name": "SDK installation check " + name})
    assert created.status_code == 303
    base = created.headers["location"]
    bundle = site.get(base + "/setup.zip")
    assert bundle.status_code == 200
    archive = app / "project bundle.zip"
    archive.write_bytes(bundle.content)
    venv = app / ".venv"
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("REDRAG_", "PYTHON", "OPENAI_", "VIRTUAL_ENV"))
    }
    env.update(REDRAG_SDK_HOME=str(app / "sdk-home"), PIP_NO_INDEX="1", UV_PROJECT_ENVIRONMENT=str(venv))
    for key in ("PRACTICE_MODEL", "PRACTICE_MODEL_REVISION"):
        env.pop(key, None)
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(
        [
            "uv",
            "sync",
            "--offline",
            "--quiet",
            "--locked",
            "--no-dev",
            "--extra",
            "linked",
            "--no-install-project",
            "--python",
            sys.executable,
        ],
        env=env,
        check=True,
        timeout=120,
    )
    subprocess.run(
        [str(python), "-I", "-m", "ensurepip", "--default-pip"],
        env=env,
        check=True,
        timeout=120,
        stdout=subprocess.DEVNULL,
    )
    return app, env, base, [str(python), "-I", "-X", "utf8", str(archive)]


def _pair(site, base, app, env, command, consent):
    with subprocess.Popen(command, cwd=app, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:

            def pending():
                assert child.poll() is None, "Project installer exited before approval"
                return field(site.get(base).text, "device")

            identifier = wait_for(pending, "new approval", timeout=90)
            assert site.post(base + "/approve", data={"device": identifier}).status_code == 303
            stdout = child.communicate(input=consent, timeout=60)[0].decode("utf8")
            assert child.returncode == 0 and identifier[:8].upper() in stdout
            return identifier, stdout
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)


def verify_quickstart(site, home):
    app, env, base, command = _fresh_install(site, home, "quickstart")
    (app / "myapp.py").write_bytes(Path(__file__).with_name("zip_app.py").read_bytes())
    command.append("myapp:bot")
    identifier, stdout = _pair(site, base, app, env, command, b"n\n")
    assert "Library guide" in stdout and "local-principal" not in stdout
    again = subprocess.run(
        command, cwd=app, env=env, input=b"n\n", capture_output=True, timeout=60, check=True
    )
    assert "기존 기기 승인을 확인" in again.stdout.decode("utf8")
    assert "SDK로 가져온 정보" not in site.get(base).text
    (app / "suite_app.py").write_bytes(Path(__file__).with_name("suite_app.py").read_bytes())
    policy_command = [*command[:-1], "suite_app:checks", "--suite"]
    suite = base.rsplit("/", 1)[0] + "/suite"
    for consent, published in ((b"n\n", False), (b"y\n", True)):
        registration = subprocess.run(
            policy_command,
            cwd=app,
            env=dict(env, DEMO_BUILD="after"),
            input=consent,
            capture_output=True,
            timeout=90,
            check=True,
        )
        console = registration.stdout.decode("utf8")
        assert "lecturer, visitor" in console and "OFFICE-175" not in console
        assert ("once --case campus" in console) == published
        assert (site.get(suite + "/cases/campus").status_code == 200) == published
    assert "정책 확인 필요" in site.get(suite).text
    assert site.post(base + "/detach", data={"device": identifier}).status_code == 303
    print("Downloaded ZIP, fresh venv, approval reuse, policy enrollment decline/accept OK", flush=True)
    verify_first_suite(site, home)


def verify_first_suite(site, home):
    """Follow the practice guide in a second, previously unpaired environment."""
    app, env, base, command = _fresh_install(site, home, "practice")
    example = Path(__file__).resolve().parents[2] / "examples" / "policy_chatbot"
    for name in ("store.py", "bot.py", "practice.py"):
        (app / name).write_bytes((example / name).read_bytes())
    python = command[0]
    subprocess.run([python, "-X", "utf8", "store.py"], cwd=app, env=env, timeout=30, check=True)
    device, console = _pair(site, base, app, env, [*command, "practice:checks", "--suite"], b"y\n")
    suite = base.rsplit("/", 1)[0] + "/suite"
    project = base.split("/")[2]
    args = ["-m", "redrag.sdk.suite", "practice:checks", project, "once", "--case", "handbook"]
    assert "organizer, reader" in console and "DAON-17" not in console
    assert "python " + " ".join(args) in console and suite in console
    case = suite + "/cases/handbook"
    body = site.get(case)
    assert body.status_code == 200 and "정책 확인 필요" in site.get(suite).text
    approved = site.post(
        suite + "/approve",
        data={
            "name": "handbook",
            "independent": "yes",
            "expected": field(body.text, "expected"),
            "p0_0": "allow",
            "p0_1": "deny",
            "p0_2": "allow",
            "p1_0": "deny",
            "p1_1": "deny",
            "p1_2": "allow",
        },
    )
    assert approved.status_code == 303
    version = field(site.get(case).text.split("/schedule", 1)[1], "expected")
    queued = site.post(suite + "/queue", data={"name": "handbook", "expected": version, "prior": ""})
    assert queued.status_code == 303
    checked = subprocess.run(
        [python, "-X", "utf8", *args], cwd=app, env=env, timeout=90, capture_output=True, check=True
    )
    report = site.get(queued.headers["location"] + "/report.json").json()
    assert report["result"] == json.loads(checked.stdout)
    assert report["result"]["verdict"] == "PASS" and report["result"]["calls"] == 1
    assert site.post(base + "/detach", data={"device": device}).status_code == 303
    print("First connection from the practice ZIP, independent policy and paired-account run OK", flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run installation checks with assertions enabled.")
    with TemporaryDirectory() as temp, temporary_service(Path(temp)) as (site, wheel):
        password = secrets.token_urlsafe(24)
        created = site.post(
            "/signup",
            data={"username": "zip-" + secrets.token_hex(5), "password": password, "confirm": password},
        )
        assert created.status_code == 200
        verify_quickstart(site, Path(temp))
