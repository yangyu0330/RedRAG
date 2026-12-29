"""Offline bootstrap for the 64-bit Windows demo. Keep dependencies in the example."""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]
CACHE = HERE / ".cache"
REVISION = "dd7ad06e7127ac8a46af51d88a91da3cc4cf9352"
PYTHON = "3.12.10"
ARCHIVE = "llama-b12445-bin-win-cpu-x64.zip"
ARCHIVE_SHA = "2a224215f248cd32eab5f79a0478ed36492dfeb0c05ac85a82884d6afb386ffc"


def unpack():
    target = CACHE / "runtime"
    if os.environ.get("MOA_LLAMA") or (target / "llama-server.exe").exists():
        return
    for folder in (CACHE, BASE / ".cache/redrag-m1-04-llama-b12445"):
        path = folder / ARCHIVE
        if not path.is_file():
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != ARCHIVE_SHA:
            raise SystemExit("llama.cpp ZIP 지문이 다릅니다. 다운로드한 파일을 확인해 주세요.")
        with TemporaryDirectory(dir=CACHE) as tmp, ZipFile(path) as archive:
            archive.extractall(tmp)
            if not (Path(tmp) / "llama-server.exe").is_file():
                raise SystemExit("llama.cpp 실행 파일을 확인하세요.")
            shutil.copytree(tmp, target, dirs_exist_ok=True)
        break


def install(environment, online=False):
    python = environment / "Scripts/python.exe"
    env = dict(os.environ, UV_PROJECT_ENVIRONMENT=str(environment))
    env.pop("VIRTUAL_ENV", None)

    def uv(*args):
        subprocess.run(
            ["uv", *(() if online else ("--offline",)), *args],
            cwd=HERE,
            env=env,
            check=True,
        )

    if not python.is_file():
        uv("venv", "--no-project", "--python", PYTHON, str(environment))
    # Reuse the exact RedRAG release lock in this checkout even when working on another branch.
    locked = False
    if not online and shutil.which("git"):
        with TemporaryDirectory(dir=CACHE) as tmp:
            for name in ("pyproject.toml", "uv.lock", ".python-version"):
                data = subprocess.run(
                    ["git", "-C", str(BASE), "show", REVISION + ":" + name],
                    capture_output=True,
                    check=False,
                )
                if data.returncode:
                    break
                (Path(tmp) / name).write_bytes(data.stdout)
            else:
                uv(
                    "sync",
                    "--locked",
                    "--no-install-project",
                    "--inexact",
                    "--link-mode",
                    "copy",
                    "--project",
                    tmp,
                    "--python",
                    PYTHON,
                )
                locked = True
    pip = ("pip", "install", "--link-mode", "copy", "--python", str(python))
    if locked:
        uv(*pip, "--no-deps", "numpy==2.3.5", "playwright==1.66.1", "greenlet==3.5.6")
    else:
        uv(*pip, "-r", str(HERE / "requirements.txt"))
    uv("pip", "check", "--python", str(python))
    unpack()
    subprocess.run(
        [
            str(python),
            "-E",
            "-s",
            "-B",
            "-X",
            "utf8",
            "-c",
            "import launch, playwright, runtime; runtime.files(); print('모아 실행 환경 확인 완료')",
        ],
        cwd=HERE,
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--online", action="store_true", help="allow uv to obtain missing Python packages")
    args = parser.parse_args()
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12):
        raise SystemExit("Windows x64와 Python 3.12가 필요합니다.")
    CACHE.mkdir(exist_ok=True)
    try:
        install(HERE / ".venv", online=args.online)
    except subprocess.CalledProcessError:
        raise SystemExit(
            "설치 상태를 확인하세요. 오프라인 캐시가 없다면 README의 새 PC 항목을 참고하세요."
        ) from None
