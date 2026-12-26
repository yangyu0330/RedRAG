"""Exercise installation and approval with the same ZIP a user downloads."""

import os
from pathlib import Path
import subprocess
import sys

from tests.acceptance.sdk_https_flow import field, wait_for


def verify_quickstart(site, home):
    app = home / "quickstart"
    app.mkdir()
    (app / "myapp.py").write_bytes(Path(__file__).with_name("zip_app.py").read_bytes())
    created = site.post("/projects", data={"name": "SDK installation check"})
    assert created.status_code == 303
    base = created.headers["location"]
    bundle = site.get(base + "/setup.zip")
    assert bundle.status_code == 200
    archive = home / "project bundle.zip"
    archive.write_bytes(bundle.content)
    venv = app / ".venv"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("REDRAG_", "PYTHON", "OPENAI_", "VIRTUAL_ENV"))}
    env.update(REDRAG_SDK_HOME=str(home / "quickstart-sdk"), PIP_NO_INDEX="1", UV_PROJECT_ENVIRONMENT=str(venv))
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(["uv", "sync", "--offline", "--quiet", "--locked", "--no-dev", "--extra", "linked",
                    "--no-install-project", "--python", sys.executable], env=env, check=True, timeout=120)
    subprocess.run([str(python), "-I", "-m", "ensurepip", "--default-pip"], env=env, check=True, timeout=120,
                   stdout=subprocess.DEVNULL)
    command = [str(python), "-I", "-X", "utf8", str(archive), "myapp:bot"]
    with subprocess.Popen(command, cwd=app, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            def pending():
                assert child.poll() is None, "Project installer exited before approval"
                return field(site.get(base).text, "device")
            identifier = wait_for(pending, "new approval", timeout=90)
            assert site.post(base + "/approve", data={"device": identifier}).status_code == 303
            stdout = child.communicate(input=b"n\n", timeout=60)[0].decode("utf8")
            assert child.returncode == 0 and identifier[:8].upper() in stdout
            assert "Library guide" in stdout and "local-principal" not in stdout
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)
    again = subprocess.run(command, cwd=app, env=env, input=b"n\n", capture_output=True, timeout=60, check=True)
    assert "기존 기기 승인을 확인" in again.stdout.decode("utf8")
    assert "SDK로 가져온 정보" not in site.get(base).text
    (app / "suite_app.py").write_bytes(Path(__file__).with_name("suite_app.py").read_bytes())
    policy_command = [*command[:-1], "suite_app:checks", "--suite"]
    suite = base.rsplit("/", 1)[0] + "/suite"
    for consent, published in ((b"n\n", False), (b"y\n", True)):
        registration = subprocess.run(policy_command, cwd=app, env=dict(env, DEMO_BUILD="after"),
                                      input=consent, capture_output=True, timeout=90, check=True)
        console = registration.stdout.decode("utf8")
        assert "lecturer, visitor" in console and "OFFICE-175" not in console
        assert ("once --case campus" in console) == published
        assert (site.get(suite + "/cases/campus").status_code == 200) == published
    assert "정책 확인 필요" in site.get(suite).text
    assert site.post(base + "/detach", data={"device": identifier}).status_code == 303
    print("Downloaded ZIP, fresh venv, approval reuse, policy enrollment decline/accept OK", flush=True)
