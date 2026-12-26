"""Run the single-host deployment image on a local Docker Desktop engine."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import time

import httpx

from deploy import environments, loopback
from deploy.loopback import HIDDEN, ROOT, SetupError, certificates, open_browser
from deploy.m5.prepare import prepare

HOME = ROOT / ".cache" / "local-release"
IMAGE = "redrag-product"
VARIABLE = "REDRAG_LOCAL_REVISION"
SOURCES = ("src", "pyproject.toml", "uv.lock", "deploy/build_sdk.py", "deploy/m5/Dockerfile",
           "deploy/m5/Dockerfile.dockerignore")
SERVICES = ("web", "ci", "worker")


def command(*arguments, data=b"", revision=None, timeout=90):
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("OPENAI_", "COMPOSE_", "REDRAG_"))}
    if revision is not None:
        if not re.fullmatch("[0-9a-f]{40}", revision):
            raise SetupError("커밋 번호를 확인하세요.")
        env[VARIABLE] = revision
    run = subprocess.run(arguments, input=data, cwd=ROOT, capture_output=True, env=env,
                         timeout=timeout, creationflags=HIDDEN)
    if run.returncode:
        # Docker may include credentials or interpolated file contents in error messages.
        raise SetupError("명령을 완료하지 못했습니다. Docker Desktop과 포트, 저장 공간을 확인하세요.")
    return run.stdout


def current_revision():
    revision = command("git", "rev-parse", "--verify", "HEAD").decode("ascii").strip()
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise SetupError("Git 저장소의 HEAD를 확인하세요.")
    return revision


def build(revision):
    # Only committed deployment inputs enter the context. No working files, secrets or local SDK builds.
    archive = command("git", "archive", "--format=tar", revision, "--", *SOURCES)
    print(f"배포 이미지 빌드 중 · {revision[:12]}", flush=True)
    command("docker", "build", "--file", "deploy/m5/Dockerfile", "--tag", IMAGE + ":" + revision,
            "--build-arg", "REDRAG_RELEASE_SHA=" + revision, "-", data=archive, timeout=1200)
    print("배포 이미지 준비 완료")


class Release:
    def __init__(self, home=HOME, port=18793):
        self.home = Path(home).resolve()
        if type(port) is not int or not 1024 <= port <= 65535:
            raise SetupError("로컬 HTTPS 포트를 확인하세요.")
        self.port = port
        self.origin = f"https://127.0.0.1:{port}"

    def initialize(self):
        if not self.home.exists():
            prepare(self.home, "https://127.0.0.1", name="redrag-m5-https-" + secrets.token_hex(6),
                    image=IMAGE + ":$" + "{" + VARIABLE + ":?}", tls_port=8443, loopback_port=self.port)
            (self.home / "compose.env").touch(exist_ok=False)
            digest = sha256((self.home / "compose.json").read_bytes()).hexdigest()
            (self.home / "compose.sha256").write_text(digest, encoding="ascii")
        self.check_profile()

    def check_profile(self):
        manifest = json.loads((self.home / "deployment.json").read_bytes())
        name = manifest.get("name")
        if (manifest.get("format") != "redrag-local-release-1" or manifest.get("origin") != self.origin
                or not re.fullmatch(r"redrag-m5-https-[a-f0-9]{12}", name or "")
                or sha256((self.home / "compose.json").read_bytes()).hexdigest()
                != (self.home / "compose.sha256").read_text("ascii")
                or (self.home / "compose.env").read_bytes()):
            raise SetupError("로컬 배포 설정이 일치하지 않습니다.")
        return name

    def compose(self, revision, *args, data=b""):
        return command("docker", "compose", "--project-name", self.check_profile(),
                       "--env-file", self.home / "compose.env", "--file", self.home / "compose.json",
                       *args, revision=revision, timeout=240, data=data)

    def client(self):
        ca = self.home / "runtime" / "workspace-ca.pem"
        context = ssl.create_default_context(cafile=str(ca))
        return httpx.Client(base_url=self.origin, verify=context, trust_env=False, timeout=6)

    def running(self, revision):
        name = self.check_profile()
        names = [name + "-" + s for s in (*SERVICES, "db", "proxy")]
        fmt = '{{json .State.Running}} {{index .Config.Labels "com.docker.compose.project"}} ' \
              '{{index .Config.Labels "org.opencontainers.image.revision"}}'
        rows = command("docker", "inspect", "--type", "container", "--format", fmt,
                       *names).decode().splitlines()
        ports = command("docker", "port", name + "-db").decode().splitlines()
        return (len(rows) == len(names) and all(line.split()[:2] == ["true", name] for line in rows)
                and all(row.split()[2:] == [revision] for row in rows[:len(SERVICES)])
                and ports == [f"8443/tcp -> 127.0.0.1:{self.port}"])

    def healthy(self):
        try:
            with self.client() as site:
                return (site.get("/healthz").json() == {"status": "ready"}
                        and all(site.get(path).status_code == 200 for path in ("/signup", "/guide", "/login")))
        except (httpx.HTTPError, ValueError):
            return False

    def up(self, revision):
        self.initialize()
        tag = IMAGE + ":" + revision
        try:
            label = command("docker", "image", "inspect", tag, "--format",
                            '{{index .Config.Labels "org.opencontainers.image.revision"}}')
        except SetupError:
            build(revision)
        else:
            if label.decode().strip() != revision:
                raise SetupError("배포 이미지 버전이 다릅니다. release build를 다시 실행하세요.")
        self.compose(revision, "up", "--detach", "--wait", "--wait-timeout", "120", "--pull", "missing")
        for _ in range(30):
            if self.healthy() and self.running(revision):
                return
            time.sleep(1)
        raise SetupError("서비스 준비 상태를 확인할 수 없습니다. release status를 확인하세요.")

    def stop(self, revision):
        self.compose(revision, "stop")

    def show(self, revision, browser=False):
        if not (self.home.is_dir() and self.healthy() and self.running(revision)):
            raise SetupError("이 커밋의 서비스가 준비되지 않았습니다. release up을 실행하세요.")
        print(f"RedRAG · {revision[:12]} · {self.origin}")
        if browser:
            *_, pin = certificates(self.home / "certificates", caddy=True)
            open_browser(self.home, self.origin, pin)


def local_port():
    """Reuse the loopback port chosen for this checkout, independently of other worktrees."""
    if not HOME.exists():
        return 18793
    saved = json.loads((HOME / "deployment.json").read_bytes())
    origin = re.fullmatch(r"https://127\.0\.0\.1:([0-9]{4,5})", saved.get("origin", ""))
    if not origin:
        raise SetupError("로컬 HTTPS 포트를 확인하세요.")
    return int(origin[1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "up", "open", "status", "down"))
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    try:
        with environments.locked():
            loopback.require_local_engine()
            revision = current_revision()
            site = Release(port=args.port if args.port is not None else local_port())
            if args.action == "build":
                build(revision)
            elif args.action == "down":
                site.stop(revision)
                print("서비스를 중지했습니다. 프로젝트와 검사 기록은 보존됩니다.")
            else:
                if args.action == "up":
                    site.up(revision)
                site.show(revision, args.action != "status" and not args.no_open)
    except (SetupError, environments.EnvironmentError) as error:
        raise SystemExit(str(error)) from None
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit("Git, Docker 및 로컬 배포 파일 상태를 확인하세요.") from None


if __name__ == "__main__":
    main()
