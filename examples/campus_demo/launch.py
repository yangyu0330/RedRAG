"""Build/install the SDK wheel in a separate environment. Run with Python 3.12."""

import argparse
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import webbrowser


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CACHE = ROOT / ".cache"
ENV = CACHE / "talk-env"
PYTHON = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
FLAGS = ["-E", "-s", "-B", "-X", "utf8"]


def setup_env(force=False):
    # Only the final application needs the user's optional model setting.
    env = dict(os.environ)
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "VIRTUAL_ENV", "PYTHONPATH"):
        env.pop(name, None)

    def run(*args, capture=False):
        return subprocess.run(args, cwd=ROOT, env=env, check=True, timeout=300, text=True, encoding="utf-8",
                              stdout=subprocess.PIPE if capture else None).stdout

    sys.path.insert(0, str(ROOT))
    from deploy.build_sdk import stage
    with TemporaryDirectory() as folder:
        version = stage(Path(folder))
    stamp = CACHE / "campus-version"
    desired = version + "\n" + (HERE / "requirements.txt").read_text("utf-8")
    installed = PYTHON.is_file() and stamp.is_file() and stamp.read_text("utf-8") == desired
    if not installed or force:
        uv = which("uv") or str(Path.home() / ".local/bin/uv.exe")
        if not Path(uv).is_file():
            raise SystemExit("Install uv before preparing this demo.")
        # deploy.build_sdk invokes uv by name, including for a double-click in Explorer.
        env["PATH"] = str(Path(uv).parent) + os.pathsep + env.get("PATH", "")
        if not PYTHON.is_file():
            run(uv, "venv", "--python", "3.12.10", ENV)
        target = CACHE / "talk-wheel"
        wheel = run(sys.executable, *FLAGS, "-m", "deploy.build_sdk", "--out-dir", target, capture=True).strip()
        if Path(wheel).resolve() != target / f"redrag-{version}-py3-none-any.whl":
            raise SystemExit("Unexpected SDK wheel. Rebuild from the repository root.")
        run(uv, "pip", "install", "--only-binary", ":all:", "--python", PYTHON, "-r",
            HERE / "requirements.txt", wheel + "[linked]")
        run(uv, "pip", "check", "--python", PYTHON)
        run(PYTHON, *FLAGS, HERE / "upstream.py", "--download")
        stamp.write_text(desired, encoding="utf-8")
    check = ("import importlib.metadata as m; import httpx, sklearn, numpy, redrag.sdk.openai_assist; "
             "print(m.version('redrag'))")
    if run(PYTHON, *FLAGS, "-c", check, capture=True).strip() != version:
        raise SystemExit("SDK version mismatch. Run launch.py --prepare.")
    run(PYTHON, *FLAGS, HERE / "upstream.py")


def existing(port):
    c = HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        c.request("GET", "/api/status")
        response = c.getresponse()
        if response.status == 200 and json.loads(response.read(4096)).get("app") == "redrag-campus-1":
            return True
        raise SystemExit("The chosen port is in use. Choose a different --port.")
    except (ConnectionRefusedError, ConnectionResetError, TimeoutError):
        return False
    finally:
        c.close()


def launch(port, open_page):
    if not existing(port):
        setup_env()
        kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if (
            os.name == "nt") else {"start_new_session": True}
        process = subprocess.Popen([PYTHON, *FLAGS, HERE / "server.py", "--port", str(port)], cwd=ROOT,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   **kwargs)
        end = time.monotonic() + 55
        while not existing(port):
            if process.poll() is not None:
                raise SystemExit("The local demo did not start. Check the port and run launch.py --prepare.")
            if time.monotonic() >= end:
                process.terminate()
                process.wait(timeout=10)
                raise SystemExit("Local startup timed out.")
            time.sleep(.25)
    url = f"http://127.0.0.1:{port}/"
    print("RedRAG", url, flush=True)
    if open_page:
        webbrowser.open(url)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18762)
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--prepare", action="store_true", help="prepare only, do not open or run the demo")
    args = parser.parse_args()
    if args.prepare:
        setup_env(force=True)
    elif 1024 <= args.port <= 65535:
        launch(args.port, not args.no_open)
    else:
        parser.error("Use an unprivileged loopback port.")
