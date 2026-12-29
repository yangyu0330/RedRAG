"""Launch a private pair of llama.cpp workers from already-installed GGUFs."""

from __future__ import annotations

import hashlib
import os
import secrets
import socket
import subprocess
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import httpx

from workers import ownership

HERE = Path(__file__).resolve().parent
CACHE = HERE / ".cache"
HOST = "127.0.0.1"
PORT = 18798
CHAT = "moa-qwen3-8b"
DENSE = "moa-bge-m3"
CHAT_SHA = "a3de86cd1c132c822487ededd47a324c50491393e6565cd14bafa40d0b8e686f"
DENSE_SHA = "daec91ffb5dd0c27411bd71f29932917c49cf529a641d0168496c3a501e3062c"
EXE_SHA = "696a665f1f814e2d95359b7ca1396d0bb4ae0e8b56a8e53623ba79bd2f005fe7"
PORTS = {CHAT: 18982, DENSE: 18983}
MODELS = {CHAT: ("MOA_CHAT_GGUF", CHAT_SHA), DENSE: ("MOA_DENSE_GGUF", DENSE_SHA)}
URL = {name: f"http://{HOST}:{port}" for name, port in PORTS.items()}
CHAT_URL = URL[CHAT] + "/v1/chat/completions"
EMBED_URL = URL[DENSE] + "/v1/embeddings"
KEY = CACHE / "models.key"


class Unavailable(Exception):
    """Display only the provided local help, never a request or model body."""


def key():
    try:
        return KEY.read_text("ascii").strip()
    except FileNotFoundError:
        raise Unavailable("먼저 모아 실행기를 열고 모델 준비가 끝날 때까지 기다려 주세요.") from None


def client(*, hooks=None, token=None, timeout=150):
    return httpx.Client(
        headers={"Authorization": "Bearer " + (token or key())},
        timeout=httpx.Timeout(timeout, connect=3),
        trust_env=False,
        follow_redirects=False,
        event_hooks=hooks,
    )


def files():
    CACHE.mkdir(exist_ok=True)
    base = CACHE / "runtime"
    if not (base / "llama-server.exe").is_file():
        base = HERE.parents[1] / ".cache" / "redrag-m1-04-llama-b12445" / "runtime"
    binary = Path(os.getenv("MOA_LLAMA", base / "llama-server.exe"))
    if not binary.is_file():
        raise Unavailable("llama-server b12445를 찾지 못했습니다. README의 모델 준비 항목을 확인하세요.")
    if hashlib.sha256(binary.read_bytes()).hexdigest() != EXE_SHA:
        raise Unavailable("검증한 Windows CPU b12445 실행 파일과 다릅니다.")
    paths = {}
    for name, (var, expected) in MODELS.items():
        file = Path(os.getenv(var, Path.home() / ".ollama/models/blobs" / ("sha256-" + expected)))
        if not file.is_file():
            raise Unavailable(f"{name} 모델이 없습니다. README에서 {var} 항목을 확인하세요.")
        state = file.stat()
        stamp = f"{file.resolve()}:{state.st_size}:{state.st_mtime_ns}:{expected}"
        receipt = CACHE / (name + ".verified")
        if not receipt.exists() or receipt.read_text("utf-8") != stamp:
            with file.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                    raise Unavailable(f"{name} 모델이 검증한 파일과 다릅니다.")
            receipt.write_text(stamp, encoding="utf-8")
        paths[name] = file
    return binary, paths


def check_port(port):
    with socket.socket() as sock:
        try:
            sock.bind((HOST, port))
        except OSError:
            raise Unavailable(f"{port} 포트가 이미 사용 중입니다. 실행 중인 모아 창을 확인하세요.") from None


@contextmanager
def models():
    CACHE.mkdir(exist_ok=True)
    with ExitStack() as stack:
        try:
            attach = stack.enter_context(ownership(CACHE))
        except OSError:
            raise Unavailable(
                "모델을 이미 준비 중이거나 Windows 실행 권한이 없습니다. 잠시 후 다시 열어 주세요."
            ) from None
        with start_workers(attach) as processes:
            yield processes


@contextmanager
def start_workers(attach):
    for port in PORTS.values():
        check_port(port)
    binary, paths = files()
    token = secrets.token_urlsafe(32)
    processes = {}
    KEY.write_text(token + "\n", encoding="ascii")
    try:
        for name, path in paths.items():
            options = (
                ["--ctx-size", "4096", "--reasoning", "off"]
                if name == CHAT
                else ["--embedding", "--pooling", "cls", "--ctx-size", "2048", "-b", "2048", "-ub", "2048"]
            )
            # No other provider's credentials, network proxy or llama.cpp defaults.
            env = {
                k: v
                for k, v in os.environ.items()
                if k.upper()
                in {
                    "PATH",
                    "SYSTEMROOT",
                    "WINDIR",
                    "TEMP",
                    "TMP",
                    "USERPROFILE",
                    "LOCALAPPDATA",
                }
            }
            processes[name] = subprocess.Popen(
                [
                    str(binary),
                    "-m",
                    str(path),
                    "--host",
                    HOST,
                    "--port",
                    str(PORTS[name]),
                    "--alias",
                    name,
                    "--parallel",
                    "1",
                    "--threads",
                    "5",
                    "--threads-batch",
                    "6",
                    "--no-webui",
                    "--api-key-file",
                    str(KEY),
                    "--log-disable",
                    *options,
                ],
                cwd=binary.parent,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                attach(processes[name])
            except OSError:
                raise Unavailable(f"{name} 프로세스의 자동 종료를 설정할 수 없었습니다.") from None
        until = time.monotonic() + 120
        with client(token=token, timeout=2) as http:
            for name, proc in processes.items():
                while True:
                    if proc.poll() is not None or time.monotonic() > until:
                        raise Unavailable(f"{name} 기동 실패. 메모리와 모델 설치 상태를 확인하세요.")
                    try:
                        result = http.get(URL[name] + "/v1/models")
                        if result.is_success and name in {m["id"] for m in result.json()["data"]}:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.4)
        yield processes
    finally:
        for proc in processes.values():
            if proc.poll() is None:
                proc.terminate()
        for proc in processes.values():
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if KEY.exists() and key() == token:
            KEY.unlink()
