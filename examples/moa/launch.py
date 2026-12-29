"""Windows entry point. Run again for a fresh browser hand-off to the same local service."""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import webbrowser
from contextlib import nullcontext

import httpx
import uvicorn

import runtime
from accounts import Accounts
from chat import Assistant
from webapp import create_app


def desktop(base, port, action):
    secret = base / "desktop.key"
    if not secret.exists():
        return None
    try:
        response = httpx.post(
            f"http://{runtime.HOST}:{port}/desktop",
            params={"action": action},
            headers={"X-Desktop": secret.read_text("ascii")},
            trust_env=False,
            timeout=httpx.Timeout(4, connect=1),
        )
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        return None


def handoff(base, port, ticket):
    # Neither a password nor a reusable session ID in a browser launch command or HTTP URL.
    landing = base / "open.html"
    url = f"http://{runtime.HOST}:{port}/#start=" + ticket
    landing.write_text(
        '<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
        "<title>모아 열기</title><script>location.replace(" + json.dumps(url) + ")</script>",
        encoding="utf-8",
    )
    if not webbrowser.open(landing.resolve().as_uri(), new=2):
        print("기본 브라우저에서 3분 안에 .cache/personal/open.html을 열어 주세요.")


def serve(port, base, *, launch=True, attached=False):
    base.mkdir(parents=True, exist_ok=True)
    existing = desktop(base, port, "open") if launch else None
    if existing:
        handoff(base, port, existing["grant"])
        print("이미 실행 중인 모아를 열었습니다.")
        return
    runtime.check_port(port)
    print("1/3  Qwen3 8B와 BGE-M3를 이 PC에서 준비하고 있습니다.", flush=True)
    with nullcontext() if attached else runtime.models():
        print("2/3  문서 버전과 검색 색인을 확인하고 있습니다.", flush=True)
        accounts = Accounts(base)
        assistant = Assistant(accounts)
        desktop_key = secrets.token_urlsafe(32)
        keyfile = base / "desktop.key"

        class DesktopServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets)
                if self.started:
                    keyfile.write_text(desktop_key, encoding="ascii")
                    print(f"3/3  모아 준비 완료   http://{runtime.HOST}:{port}", flush=True)
                    print("다시 열려면 run.cmd, 종료하려면 stop.cmd 또는 Ctrl+C를 사용하세요.", flush=True)
                    if launch:
                        handoff(base, port, accounts.grant())

        def stop():
            server.should_exit = True

        app = create_app(assistant, base, port, desktop_key, stop)
        server = DesktopServer(
            uvicorn.Config(
                app,
                host=runtime.HOST,
                port=port,
                log_level="critical",
                access_log=False,
                proxy_headers=False,
                ws="none",
                timeout_keep_alive=5,
                server_header=False,
            )
        )
        try:
            server.run()
        finally:
            assistant.close()
            if keyfile.is_file() and keyfile.read_text("ascii") == desktop_key:
                keyfile.unlink()
                (base / "open.html").unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--port", type=int, default=runtime.PORT)
    parser.add_argument("--test-workspace", action="store_true", help="use a separate disposable history")
    parser.add_argument("--attach-models", action="store_true", help="use this app's already running workers")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("포트 번호를 확인하세요.")
    base = runtime.CACHE / ("rehearsal" if args.test_workspace else "personal")
    if args.stop:
        if desktop(base, args.port, "stop"):
            print("모아 종료를 요청했습니다.")
        else:
            print("실행 중인 모아를 찾지 못했습니다.")
        return
    serve(args.port, base, launch=not args.no_open, attached=args.attach_models)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except runtime.Unavailable as exc:
        print(exc)
        sys.exit(1)
