"""Foreground HTTPS workspace for one developer on this machine.

No cloud settings, machine-wide trust changes, public listeners or real targets.
The application, database and browser have a separate, reusable local profile.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
import psycopg
import httpx
import uvicorn

from redrag.service.ingress import LoopbackTLS
from redrag.service.store import Store
from redrag.service.web import create_web
from redrag.service.web_linked import SetupBundle


ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / ".cache" / "redrag-https"
IMAGE = "postgres:17-alpine"
HOST = "127.0.0.1"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class SetupError(Exception):
    pass


def _private(path, value):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(value)


def certificates(home, *, caddy=False):
    """Issue a leaf only for 127.0.0.1. The issuing key is never persisted."""
    pair = ("fullchain.pem", "privkey.pem") if caddy else ("loopback.pem", "loopback.key")
    ca, cert, private = [home / name for name in ("workspace-ca.pem", *pair)]
    now = datetime.now(timezone.utc)
    if not any(p.exists() for p in (ca, cert, private)):
        issuer = ec.generate_private_key(ec.SECP256R1())
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "RedRAG local " + secrets.token_hex(8))])
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
        ident = x509.SubjectKeyIdentifier.from_public_key(issuer.public_key())
        start, end = now - timedelta(minutes=10), now + timedelta(days=365)
        authority = (x509.CertificateBuilder().issuer_name(name).subject_name(name)
                     .public_key(issuer.public_key()).serial_number(x509.random_serial_number())
                     .not_valid_before(start).not_valid_after(end)
                     .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                     .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
                     .add_extension(ident, critical=False).sign(issuer, hashes.SHA256()))
        leaf = (x509.CertificateBuilder().issuer_name(name).subject_name(subject).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(start).not_valid_after(end)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address(HOST))]), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ident), critical=False)
                .sign(issuer, hashes.SHA256()))
        _private(ca, authority.public_bytes(serialization.Encoding.PEM))
        _private(cert, leaf.public_bytes(serialization.Encoding.PEM))
        _private(private, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()))
    if not all(p.is_file() for p in (ca, cert, private)):
        raise SetupError("HTTPS 인증서 파일을 모두 확인하세요.")
    certificate = x509.load_pem_x509_certificate(cert.read_bytes())
    if not certificate.not_valid_before_utc <= now < certificate.not_valid_after_utc:
        raise SetupError("로컬 인증서 유효 기간과 이 PC의 시각을 확인하세요.")
    certificate.verify_directly_issued_by(x509.load_pem_x509_certificate(ca.read_bytes()))
    public = certificate.public_key().public_bytes(serialization.Encoding.DER,
                                                   serialization.PublicFormat.SubjectPublicKeyInfo)
    spki = base64.b64encode(hashlib.sha256(public).digest()).decode("ascii")
    return ca, cert, private, spki


def _command(*args, env=None, check=True, timeout=60):
    run = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, encoding="utf8", errors="replace", env=env, cwd=ROOT, timeout=timeout,
                         creationflags=HIDDEN)
    if run.returncode and check:
        raise SetupError("로컬 구성 요소를 시작하지 못했습니다. uv와 Docker Desktop 실행 상태를 확인하세요.")
    return run.stdout.strip() if not run.returncode else ""


def build(home):
    folder = home / "package"
    if not shutil.which("uv"):
        raise SetupError("패키지 빌드에 uv가 필요합니다.")
    folder.mkdir(parents=True, exist_ok=True)
    from deploy.build_sdk import build as build_wheel
    try:
        return build_wheel(folder, offline=True)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SetupError("앱 연결 패키지를 만들지 못했습니다.") from None


def require_local_engine():
    if os.getenv("DOCKER_HOST"):
        raise SetupError("DOCKER_HOST가 지정되지 않은 로컬 Docker Desktop 환경에서 실행하세요.")
    endpoint = _command("docker", "context", "inspect", "--format", '{{(index .Endpoints "docker").Host}}')
    if not endpoint.startswith(("npipe://", "unix://")):
        raise SetupError("로컬 Docker 소켓이 필요합니다.")
    if _command("docker", "info", "--format", "{{.OSType}}") != "linux":
        raise SetupError("로컬 Linux 컨테이너 엔진을 확인하세요.")


def _local_docker():
    require_local_engine()
    if not _command("docker", "image", "inspect", "--format", "{{.Id}}", IMAGE, check=False):
        raise SetupError("로컬에 postgres:17-alpine 이미지가 필요합니다. 먼저 docker pull postgres:17-alpine을 실행하세요.")


def _settings(home):
    path = home / "db.json"
    if not path.exists():
        _private(path, json.dumps({"owner": secrets.token_hex(12), "password": secrets.token_hex(32)}).encode())
    data = json.loads(path.read_text("utf8"))
    if not (re.fullmatch("[a-f0-9]{24}", data["owner"]) and re.fullmatch("[a-f0-9]{64}", data["password"])):
        raise SetupError("이 프로젝트의 별도 로컬 DB 설정을 확인하세요.")
    return data["owner"], data["password"]


def _owned(name, owner):
    label = _command("docker", "inspect", "--type", "container", "--format",
                     '{{index .Config.Labels "redrag.https"}}', name, check=False)
    return label == owner


@contextmanager
def database(home, *, transient=False):
    """Use only the labelled instance for this profile, retained across Ctrl+C."""
    _local_docker()
    owner, password = _settings(home)
    name = "redrag-https-" + owner
    if _owned(name, owner):
        if transient:
            raise SetupError("임시 DB 이름이 이미 사용 중입니다.")
        if _command("docker", "inspect", "--format", "{{.State.Running}}", name) != "true":
            _command("docker", "start", name)
    else:
        data = ("--rm", "--tmpfs", "/var/lib/postgresql/data") if transient else (
            "--volume", name + "-data:/var/lib/postgresql/data")
        _command("docker", "run", "--detach", "--pull=never", "--name", name,
                 "--label", "redrag.https=" + owner, *data, "--publish", HOST + "::5432",
                 "--env", "POSTGRES_USER=redrag_local", "--env", "POSTGRES_DB=redrag_https",
                 "--env", "POSTGRES_PASSWORD", IMAGE, env={**os.environ, "POSTGRES_PASSWORD": password})
    try:
        published = _command("docker", "port", name, "5432/tcp")
        if not re.fullmatch(r"127[.]0[.]0[.]1:[0-9]+", published):
            raise SetupError("로컬 전용 DB 포트를 확인하지 못했습니다.")
        url = f"postgresql://redrag_local:{password}@{published}/redrag_https"
        store = Store(url)
        for _ in range(60):
            try:
                with store._connect():
                    break
            except psycopg.OperationalError:
                time.sleep(.5)
        else:
            raise SetupError("전용 PostgreSQL을 시작하지 못했습니다.")
        store.migrate()
        yield store
    finally:
        if _owned(name, owner):
            _command("docker", "stop", name, timeout=45)


def open_browser(home, origin, spki):
    """Private Edge/Chromium profile, local leaf pin only, no global trust registration."""
    browsers = [Path(os.environ.get(folder, "")) / suffix for folder in ("ProgramFiles(x86)", "ProgramFiles")
                for suffix in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe")]
    program = next((str(p) for p in browsers if p.is_file()), None) or shutil.which("chromium")
    if not program:
        raise SetupError("Edge 또는 Chrome을 찾지 못했습니다. 이 PC의 설치 경로를 확인하세요.")
    subprocess.Popen([program, "--user-data-dir=" + str(home / "browser"), "--no-first-run",
                      "--no-default-browser-check", "--disable-sync", "--disable-background-networking",
                      "--ignore-certificate-errors-spki-list=" + spki, "--app=" + origin],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def application(store, home, wheel, port):
    ca, cert, key, spki = certificates(home)
    ingress = LoopbackTLS(port)
    app = create_web(store, port=port, ingress=ingress,
                     linked_bundle=SetupBundle(wheel, ca.read_text("ascii")))
    config = uvicorn.Config(app, host=HOST, port=port, proxy_headers=False, access_log=False,
                            ssl_certfile=str(cert), ssl_keyfile=str(key), log_level="warning", timeout_graceful_shutdown=12)
    return config, ingress.origin, spki


class _Server(uvicorn.Server):
    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            self.on_ready()


def run_server(server, *, sockets=None):
    # This listener only handles loopback sockets. Use the Windows socket
    # selector to handle TLS disconnects during browser navigation.
    if sys.platform == "win32":
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            runner.run(server.serve(sockets=sockets))
    else:
        server.run(sockets=sockets)


def serve(home, port, browser, *, checking=False):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with socket.socket() as sock:
        try:
            sock.bind((HOST, port))
        except OSError:
            raise SetupError(f"로컬 포트 {port}가 사용 중입니다. 이미 열린 RedRAG 창을 확인하세요.") from None
        print("로컬 HTTPS와 앱 설치 파일을 준비합니다.", flush=True)
        wheel = build(home)
        with database(home, transient=checking) as store:
            config, origin, spki = application(store, home, wheel, port)
            server = _Server(config)
            checked = False

            async def probe():
                nonlocal checked
                try:
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    ctx.load_verify_locations(cafile=str(home / "workspace-ca.pem"))
                    async with httpx.AsyncClient(verify=ctx, trust_env=False, timeout=10) as client:
                        for path, expected in [("/login", "내 챗봇 연결하기"), ("/guide", "검사"),
                                               ("/signup", "가입"), ("/workspace.js", "data-link-watch")]:
                            response = await client.get(origin + path)
                            if response.status_code != 200 or expected not in response.text:
                                return
                        checked = True
                except httpx.HTTPError:
                    return
                finally:
                    server.should_exit = True

            def ready():
                if checking:
                    server.probe_task = asyncio.create_task(probe())
                    return
                print(f"RedRAG · {origin} · Ctrl+C로 종료합니다. 데이터는 이 PC에 남습니다.", flush=True)
                if browser:
                    open_browser(home, origin, spki)
            server.on_ready = ready
            run_server(server, sockets=[sock])
            if checking and not checked:
                raise SetupError("전용 HTTPS 화면과 인증서 확인을 마치지 못했습니다.")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--no-open", action="store_true")
    cli.add_argument("--check", action="store_true", help="Test with a disposable PostgreSQL database, then exit")
    cli.add_argument("--port", type=int, default=18793)
    args = cli.parse_args()
    if not 1024 <= args.port <= 65535:
        cli.error("Use an unprivileged local port.")
    try:
        if args.check:
            with TemporaryDirectory() as folder:
                serve(Path(folder), args.port, False, checking=True)
            print("로컬 HTTPS, 가입 화면, 설치 파일 빌드와 임시 DB 확인을 마쳤습니다.")
        else:
            serve(DEFAULT, args.port, not args.no_open)
    except KeyboardInterrupt:
        return 0
    except SetupError as error:
        print(str(error), file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, psycopg.Error, subprocess.SubprocessError):
        print("로컬 서비스를 준비하지 못했습니다. Docker Desktop, 인증서와 전용 DB 상태를 확인하세요.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
