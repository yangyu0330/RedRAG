"""Desktop side of a first-use rehearsal. No project is created or approved here."""

from __future__ import annotations

from contextlib import ExitStack
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
from threading import Event, Lock, Thread
import time
from zipfile import ZipFile

import httpx
import uvicorn

from public_notices import APPS, HERE, ROOT

sys.path.insert(0, str(ROOT))
from deploy import loopback


PY_FLAGS = ["-I", "-B", "-X", "utf8"]
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SLOTS = {"practice": 18794, "presentation": 18795, "check": 0}


def clean_env():
    return {k: v for k, v in os.environ.items() if not k.startswith(("OPENAI_", "REDRAG_", "PYTHON", "UV_"))
            and k not in {"VIRTUAL_ENV", "CONDA_PREFIX"}}


class Workspace:
    """Isolate accounts, profiles and SDK connection state. Only the PostgreSQL image is reused."""

    def __init__(self, kind):
        self.kind = kind
        self.stack = ExitStack()
        self.server = None
        self.apps = {}
        self._lock = Lock()

    def __enter__(self):
        try:
            return self.start()
        except BaseException:
            self.stack.close()
            raise

    def start(self):
        self.home = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="redrag-round-"))).resolve()
        self.sock = self.stack.enter_context(socket.socket())
        self.sock.bind((loopback.HOST, SLOTS[self.kind]))
        port = self.sock.getsockname()[1]
        self.wheel = loopback.build(self.home)
        store = self.stack.enter_context(loopback.database(self.home, transient=True))
        config, self.origin, self.spki = loopback.application(store, self.home, self.wheel, port)
        self.ca = (self.home / "workspace-ca.pem").read_text("ascii")
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.tls.load_verify_locations(cadata=self.ca)
        self.server = uvicorn.Server(config)
        self.thread = Thread(target=loopback.run_server, args=(self.server,), kwargs={"sockets": [self.sock]},
                             daemon=True)
        self.thread.start()
        self.stack.callback(self._stop_server)
        end = time.monotonic() + 20
        while time.monotonic() < end and self.thread.is_alive():
            if self.server.started:
                with httpx.Client(verify=self.tls, timeout=5, trust_env=False) as client:
                    reply = client.get(self.origin + "/signup")
                    if reply.status_code == 200 and "RedRAG 가입" in reply.text:
                        return self
                break
            time.sleep(.15)
        raise RuntimeError("site_start")

    def _stop_server(self):
        self.server.should_exit = True
        self.thread.join(15)

    def open(self, path="/"):
        # Separate browser profiles are needed as the two workspaces share the loopback host.
        # Browser profile files may still be in use when the server shuts down.
        if self.kind == "check" or path not in ("/", "/signup", "/login"):
            raise ValueError("unknown_view")
        browser_home = ROOT / ".cache" / "rehearsal-browser" / self.kind / self.home.name
        browser_home.mkdir(mode=0o700, parents=True, exist_ok=True)
        loopback.open_browser(browser_home, self.origin + path, self.spki)

    def check_zip(self, body):
        if len(body) > 18 * 1024 * 1024:
            raise ValueError("setup_size")
        with ZipFile(BytesIO(body)) as z:
            expected = {"redrag-project.json", "redrag_integration.py", "README.txt", self.wheel.name}
            if len(z.namelist()) != len(expected) or set(z.namelist()) != expected:
                raise ValueError("setup_contents")
            if z.getinfo("redrag-project.json").file_size > 16384:
                raise ValueError("setup_config")
            data = json.loads(z.read("redrag-project.json"))
            project = data.get("project")
            if (type(project) is not str or not re.fullmatch("[a-f0-9]{32}", project)
                    or data != dict(version="redrag-loopback-1", origin=self.origin, ca=self.ca, project=project)):
                raise ValueError("wrong_workspace")
            if (z.getinfo(self.wheel.name).file_size != self.wheel.stat().st_size
                    or z.read(self.wheel.name) != self.wheel.read_bytes()):
                raise ValueError("different_release")
            return project, data, z.read(self.wheel.name)

    def new_app(self, family, body, emit, billing):
        if family not in APPS:
            raise ValueError("unknown_application")
        project, config, wheel = self.check_zip(body)
        with self._lock:
            if any(app.project == project and name != family for name, app in self.apps.items()):
                raise ValueError("duplicate_project")
            if family in self.apps:
                raise ValueError("already_connected")
            folder = Path(tempfile.mkdtemp(prefix=family + "-", dir=self.home))
            (folder / self.wheel.name).write_bytes(wheel)
            (folder / "redrag-project.json").write_text(json.dumps(config), encoding="utf8")
            client = App(family, project, folder, self.wheel.name, emit, billing)
            self.apps[family] = client
            return client

    def __exit__(self, *args):
        try:
            for app in self.apps.values():
                app.stop()
        finally:
            self.stack.close()


class App:
    """One distinct Python environment per developer app, running its installed SDK CLI."""

    def __init__(self, family, project, folder, wheel_name, emit, billing):
        self.family, self.project = family, project
        self.folder, self.wheel = folder, folder / wheel_name
        self.python = folder / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        self.env = dict(clean_env(), REDRAG_SDK_HOME=str(folder / "sdk"))
        self.emit, self.billing = emit, billing
        self.closed = Event()
        self.child = None
        self._send = Lock()
        self._enrolled = False
        self._pending = False
        self.thread = None

    def install(self):
        uv = shutil.which("uv")
        if not uv:
            raise RuntimeError("uv")
        interpreter = Path(sys.executable).with_name("python.exe") if os.name == "nt" else sys.executable
        for command in [
            ["venv", "--quiet", "--offline", "--python", interpreter, self.folder / "env"],
            ["pip", "install", "--quiet", "--offline", "--only-binary", ":all:", "--python", self.python,
             "-r", HERE.parent / "campus_demo" / "requirements.txt", str(self.wheel) + "[linked]"],
            ["pip", "check", "--offline", "--python", self.python],
        ]:
            if self.closed.is_set():
                return
            subprocess.run([uv, *command], cwd=self.folder, env=self.env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90, check=True,
                           creationflags=HIDDEN)

    def _spawn(self, *args):
        if self.closed.is_set():
            raise RuntimeError("closed")
        child = subprocess.Popen([self.python, *PY_FLAGS, *args], cwd=self.folder, env=self.env, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf8",
                                 creationflags=HIDDEN, bufsize=1)
        self.child = child
        return child

    def connect(self):
        with self._spawn("-m", "redrag.sdk", "connect", "--no-browser") as cli:
            line = cli.stdout.readline()
            match = re.fullmatch(r"RedRAG\s+https://127\.0\.0\.1:\d+\s+연결 번호 ([A-F0-9]{8})", line.strip())
            if not match:
                cli.terminate()
                raise RuntimeError("pair")
            self.emit("number", number=match.group(1))
            cli.stdout.read()
            if cli.wait(timeout=15):
                raise RuntimeError("pair")
            self._enrolled = True

    def send(self, command):
        with self._send:
            if not self.child or self.child.poll() is not None:
                raise RuntimeError("not_running")
            self.child.stdin.write(json.dumps(command, ensure_ascii=False) + "\n")
            self.child.stdin.flush()

    def arm(self):
        if not self._enrolled or self._pending:
            raise RuntimeError("not_ready")
        self._pending = True
        self.send("arm")

    def _bot(self):
        return self._spawn(HERE / "chatbot.py", self.family)

    def _events(self, bot):
        for line in bot.stdout:
            event = json.loads(line)
            name = event.pop("event")
            if name == "calling":
                value = self.billing() if self._pending and not self.closed.is_set() else None
                self.send({"once": value})
                del value
            if name in ("failed", "finished", "choose", "fatal"):
                self._pending = False
            self.emit(name, **event)
        if not self.closed.is_set():
            raise RuntimeError("application_stopped")

    def _run(self):
        phase = "install"
        try:
            if not self.python.is_file() or not self._enrolled:
                self.emit("installing")
                self.install()
                phase = "pair"
                self.emit("connecting")
                self.connect()
            phase = "application"
            self.emit("starting")
            with self._bot() as bot:
                try:
                    self._events(bot)
                finally:
                    if bot.poll() is None:
                        bot.terminate()
        except Exception:
            if not self.closed.is_set():
                self.emit("offline", code=phase)
        finally:
            self._pending = False

    def start(self):
        if self.thread and self.thread.is_alive():
            raise RuntimeError("already_running")
        self.thread = Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.closed.set()
        active = self.child
        if active and active.poll() is None:
            if self._enrolled:
                try:
                    self.send("exit")
                    active.wait(timeout=5)
                except (OSError, RuntimeError, subprocess.TimeoutExpired):
                    pass
            if active.poll() is None:
                active.terminate()
                active.wait(timeout=10)
        if self.thread:
            self.thread.join(30)
