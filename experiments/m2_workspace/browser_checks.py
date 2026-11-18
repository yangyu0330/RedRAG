"""Run a headless browser against the local workspace with disposable PostgreSQL."""

from contextlib import contextmanager
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict
from redrag.service.store import Store
from redrag.service.web_store import WebStore


@contextmanager
def server(conninfo, port=0):
    if port == 0:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with subprocess.Popen(
        [sys.executable, "-m", "redrag.service.web", "serve", "--port", str(port)],
        env={**os.environ, "REDRAG_WEB_DATABASE_URL": conninfo},
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as service:
        try:
            deadline = time.monotonic() + 10
            while service.poll() is None and time.monotonic() < deadline:
                try:
                    with urlopen(f"{url}/login", timeout=1) as response:
                        if response.status == 200:
                            break
                except (URLError, TimeoutError):
                    time.sleep(0.05)
            else:
                raise RuntimeError("Workspace did not start")
            yield url, port
        finally:
            if service.poll() is None:
                service.terminate()
                try:
                    service.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    service.kill()
                    service.wait(timeout=5)


def create_project(page, url, name, password, project_name):
    page.goto(url)
    page.get_by_label("사용자 이름").fill(name)
    page.get_by_label("비밀번호").fill(password)
    with page.expect_response(lambda response: response.request.method == "POST" and response.url == f"{url}/login") as submitted:
        page.get_by_role("button", name="로그인", exact=True).click()
    assert submitted.value.status == 303, f"Login returned {submitted.value.status}"
    page.get_by_label("프로젝트 이름").fill(project_name)
    page.get_by_role("button", name="프로젝트 만들기", exact=True).click()
    expect(page.get_by_role("heading", name=project_name, exact=True)).to_be_visible()
    return page.url


def main(*, between_servers=None):
    conninfo = os.environ.get("REDRAG_TEST_DATABASE_URL", "")
    db = conninfo_to_dict(conninfo)
    if db.get("host") != "127.0.0.1" or db.get("hostaddr", "127.0.0.1") != "127.0.0.1" or "service" in db or db.get("dbname") not in {"redrag_ci", "redrag_test", "redrag_web_test"}:
        raise RuntimeError("An isolated test database is required")
    start = time.monotonic()
    store = Store(conninfo)
    store.migrate()
    workspace = WebStore(store)
    suffix = secrets.token_hex(6)
    alice, bob = "browser-a-" + suffix, "browser-b-" + suffix
    password = secrets.token_urlsafe(24)
    workspace.provision_user(alice, password)
    workspace.provision_user(bob, password)
    checked = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.environ.get("REDRAG_TEST_BROWSER_CHANNEL", "msedge"))
        a, b = browser.new_context().new_page(), browser.new_context().new_page()
        with server(conninfo) as (url, port):
            a_project = create_project(a, url, alice, password, "첫 번째 합성 프로젝트")
            b_project = create_project(b, url, bob, password, "두 번째 합성 프로젝트")
            checked.append("browser_login_and_project_creation")
            assert b.goto(a_project).status == 404
            assert a.goto(b_project).status == 404
            expect(a.get_by_role("heading", name="찾을 수 없음", exact=True)).to_be_visible()
            checked.append("two_owner_isolation")
        if between_servers is not None:
            conninfo = between_servers(store)
            checked.append("postgres_restart_observed")
        with server(conninfo, port):
            assert a.goto(a_project).status == 200
            assert b.goto(b_project).status == 200
            checked.append("api_restart_preserves_sessions_and_ownership")
            a.get_by_role("button", name="로그아웃", exact=True).click()
            expect(a.get_by_role("heading", name="로그인", exact=True)).to_be_visible()
            a.goto(a_project)
            expect(a.get_by_role("heading", name="로그인", exact=True)).to_be_visible()
            assert b.goto(b_project).status == 200
            checked.append("logout_revokes_only_own_session")
        print(json.dumps({"browser_version": browser.version, "passed": checked, "seconds": round(time.monotonic() - start, 3)}))
        browser.close()


if __name__ == "__main__":
    main()
