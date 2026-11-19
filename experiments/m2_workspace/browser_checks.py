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
from experiments.m2_workspace.saved_runs import seed_saved_runs
from redrag.service.store import Store
from redrag.service.web_store import WebStore


@contextmanager
def server(conninfo, port=0, *, extra_env=None):
    if port == 0:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with subprocess.Popen(
        [sys.executable, "-m", "redrag.service.web", "serve", "--port", str(port)],
        env={**os.environ, **(extra_env or {}), "REDRAG_WEB_DATABASE_URL": conninfo},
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


def check_saved_results(a, b, url, fixture, checked):
    a.goto(url)
    a.get_by_label("표시 이름").fill("합성 결과 기록")
    a.get_by_label("프로젝트 소유자 토큰").fill(fixture["owner"])
    a.get_by_role("button", name="기존 프로젝트 연결", exact=True).click()
    root = f'{url}/projects/{fixture["project"]}'
    expect(a.get_by_role("heading", name="합성 결과 기록", exact=True)).to_be_visible()
    a.get_by_label("이전 실행").select_option(fixture["before"])
    a.get_by_label("이후 실행").select_option(fixture["after"])
    a.get_by_role("button", name="조건 비교", exact=True).click()
    expect(a.get_by_text("자료 버전", exact=True).first).to_be_visible()
    expect(a.get_by_text("앱 버전", exact=True).first).to_be_visible()
    for category in ("기대 정책 완화", "정책 카탈로그 제외", "계획 문서·버전 제외", "필수 관측 범위 축소"):
        expect(a.get_by_role("cell", name=category, exact=True).first).to_be_visible()
    expect(a.get_by_role("heading", name="저장된 위반 비교", exact=True)).to_be_visible()
    finding = a.get_by_role("row").filter(has=a.get_by_role("cell", name="이후 필수 관측 단계에서 제외", exact=True))
    expect(finding.get_by_role("cell", name="private:salary", exact=True)).to_be_visible()
    expect(finding.get_by_role("cell", name="answer_disclose", exact=True)).to_be_visible()
    expect(a.get_by_text("초기 상태의 동등성은 미확인", exact=False)).to_be_visible()
    expect(a.get_by_text("재현되지 않음", exact=False)).to_have_count(0)
    assert b.goto(a.url).status == 404
    checked.append("saved_finding_scope_and_owner_comparison")
    a.get_by_role("link", name="이전 실행", exact=True).click()
    expect(a.get_by_text("실행 중단", exact=True)).to_be_visible()
    expect(a.get_by_text("통과 0건 · 위반 1건 · 판정 불가 0건 · 미실행 2건", exact=True)).to_be_visible()
    expect(a.get_by_text("미확인 범위", exact=True)).to_be_visible()
    expect(a.get_by_role("cell", name="private:salary", exact=True)).to_be_visible()
    artifact = os.environ.get("REDRAG_TEST_RESULTS_SCREENSHOT")
    if artifact:
        a.screenshot(path=artifact, full_page=True, animations="disabled")
    a.get_by_role("link", name="저장 증거 보기", exact=True).click()
    expect(a.get_by_text("증거 계약 2.0", exact=True)).to_be_visible()
    assert b.goto(a.url).status == 404
    assert b.goto(f'{root}/runs/{fixture["before"]}').status == 404
    checked.extend(("stored_run_partial_summary_in_browser", "conditions_diff_and_evidence_owner_scope"))
    return root


def check_import(a, b, root, evidence, checked):
    a.goto(f"{root}/history")
    content = json.dumps(evidence)
    a.get_by_label("JSON 파일").set_input_files({"name": "synthetic-record.json", "mimeType": "application/json", "buffer": content.encode("utf-8")})
    expect(a.get_by_label("정규화 JSON")).to_have_value(content)
    a.get_by_role("button", name="기록 가져오기", exact=True).click()
    expect(a.get_by_role("heading", name="가져온 기록", exact=True)).to_be_visible()
    expect(a.get_by_text("정책 판정 불가", exact=False)).to_be_visible()
    expect(a.get_by_text("증거 계약 2.0", exact=True)).to_be_visible()
    imported = a.url
    assert b.goto(imported).status == 404
    checked.append("historical_file_import_and_scope")
    return imported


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
    fixture = seed_saved_runs(store)
    evidence = store.get_attempt_evidence(fixture["project"], fixture["before"], fixture["attempt"])["evidence"]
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
            root = check_saved_results(a, b, url, fixture, checked)
            imported = check_import(a, b, root, evidence, checked)
        if between_servers is not None:
            conninfo = between_servers(store)
            checked.append("postgres_restart_observed")
        with server(conninfo, port):
            assert a.goto(a_project).status == 200
            assert b.goto(b_project).status == 200
            checked.append("api_restart_preserves_sessions_and_ownership")
            assert a.goto(imported).status == 200
            expect(a.get_by_text("증거 계약 2.0", exact=True)).to_be_visible()
            checked.append("archive_survives_restart")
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
