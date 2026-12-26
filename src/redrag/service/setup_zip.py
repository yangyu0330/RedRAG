"""Entry point bundled into a trusted RedRAG project download. Python standard library only."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZipFile


WHEEL = "REDRAG_WHEEL_FILENAME"
WHEEL_HASH = "REDRAG_WHEEL_CHECKSUM"
SETTINGS_HASH = "REDRAG_CONFIG_CHECKSUM"


def _extract(archive_path, folder):
    if not re.fullmatch(r"redrag-[0-9a-z.]+(?:\+sdk\.[a-f0-9]{16})?-py3-none-any\.whl", WHEEL):
        raise ValueError
    with ZipFile(archive_path) as archive:
        for name, checksum, limit in ((WHEEL, WHEEL_HASH, 16 * 1024 * 1024),
                                      ("redrag-project.json", SETTINGS_HASH, 16384)):
            if archive.namelist().count(name) != 1 or not 0 < archive.getinfo(name).file_size <= limit:
                raise ValueError
            data = archive.read(name)
            if sha256(data).hexdigest() != checksum:
                raise ValueError
            with (folder / name).open("xb") as stream:
                stream.write(data)


def _start(folder, args):
    py = [sys.executable, "-I", "-X", "utf8"]
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("OPENAI_", "REDRAG_"))}
    pip = [*py, "-m", "pip", "install", "--require-virtualenv", "--disable-pip-version-check",
           "--no-input", "--quiet", str(folder / WHEEL) + "[linked]"]
    print("현재 가상환경에 RedRAG SDK와 연결 의존성을 설치합니다.", flush=True)
    result = subprocess.run(pip, env=env, cwd=folder, capture_output=True, timeout=240)
    if result.returncode:
        print("설치가 중단됐습니다. 가상환경의 pip와 의존성을 확인한 뒤 수동 설치 안내를 참고하세요.")
        return 2
    config = str(folder / "redrag-project.json")
    if "REDRAG_SDK_HOME" in os.environ:
        env["REDRAG_SDK_HOME"] = os.environ["REDRAG_SDK_HOME"]
    linked = subprocess.run([*py, "-m", "redrag.sdk", "connect", config, "--no-browser", "--reuse"],
                            env=env, cwd=folder)
    if linked.returncode:
        return linked.returncode
    # Only this step runs developer code in the app's working directory and environment.
    if getattr(args, "suite", False):
        project = json.loads(Path(config).read_bytes())["project"]
        if not re.fullmatch("[a-f0-9]{32}", project):
            raise ValueError
        return subprocess.run([sys.executable, "-X", "utf8", "-m", "redrag.sdk.suite",
                               args.app, project, "enroll"], check=False).returncode
    policy = getattr(args, "privacy_file", None)
    options = ["--privacy-file", policy] if policy else []
    if getattr(args, "review_file", None):
        options.extend(["--review-file", args.review_file])
    if getattr(args, "allow_openai_review", False):
        options.append("--allow-openai-review")
    return subprocess.run([sys.executable, "-X", "utf8", "-m", "redrag.sdk", "watch", args.app,
                           "--settings", config, "--max-calls", str(args.max_calls), *options]).returncode


def main():
    parser = argparse.ArgumentParser(description="Install the SDK in this venv, pair and review a local app.")
    parser.add_argument("app", help="Trusted local Python module:object")
    parser.add_argument("--suite", action="store_true", help="Inspect a trusted project-to-Suite factory, then offer registration")
    parser.add_argument("--max-calls", type=int, choices=range(1, 13), default=2)
    parser.add_argument("--privacy-file", help="Local answer privacy JSON for this project and account")
    parser.add_argument("--review-file", help="Local review settings and source mappings")
    parser.add_argument("--allow-openai-review", action="store_true",
                        help="Allow this review file to use the OpenAI API with approved text")
    args = parser.parse_args()
    if args.suite and (args.privacy_file or args.review_file or args.allow_openai_review or args.max_calls != 2):
        parser.error("The policy suite uses its own approved settings. Remove watch options.")
    if not re.fullmatch(r"[a-zA-Z]\w*(?:\.[a-zA-Z]\w*)*:[a-zA-Z]\w*", args.app):
        parser.error("Provide the local Python module and app object, e.g. myapp:bot")
    if sys.version_info[:2] != (3, 12) or sys.prefix == sys.base_prefix:
        print("앱의 Python 3.12 가상환경에서 실행하세요. 설치하지 않았습니다.")
        return 2
    try:
        with tempfile.TemporaryDirectory(prefix="redrag-setup-") as directory:
            folder = Path(directory)
            _extract(Path(sys.argv[0]), folder)
            return _start(folder, args)
    except KeyboardInterrupt:
        return 130
    except (BadZipFile, OSError, ValueError, KeyError, subprocess.SubprocessError):
        print("연결 파일과 실행 환경을 확인하세요. 필요하면 프로젝트에서 새 파일을 받으세요.")
        return 2


if __name__ == "__main__":
    sys.exit(main())
