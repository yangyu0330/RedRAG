"""Read the signed settings recovery fixture in Edge after workspace restart."""

import argparse
import json
import os
from pathlib import Path
import secrets
import sys
import time
import unittest

from playwright.sync_api import expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict

from experiments.m2_workspace.browser_checks import server
from redrag.service.store import Store
from redrag.service.web_store import WebStore


def attach(page, root, user, password, token):
    page.goto(root)
    page.get_by_label("사용자 이름").fill(user)
    page.get_by_label("비밀번호").fill(password)
    page.get_by_role("button", name="로그인", exact=True).click()
    page.get_by_label("표시 이름").fill("상태 조회 실험")
    page.get_by_label("프로젝트 소유자 토큰").fill(token)
    page.get_by_role("button", name="기존 프로젝트 연결", exact=True).click()
    expect(page.get_by_role("heading", name="상태 조회 실험", exact=True)).to_be_visible()


def run(*, between_servers=None):
    if not __debug__:
        raise RuntimeError("Browser checks require assertions")
    conninfo = os.environ["REDRAG_TEST_DATABASE_URL"]
    db = conninfo_to_dict(conninfo)
    if db.get("host") != "127.0.0.1" or db.get("hostaddr", "127.0.0.1") != "127.0.0.1" or "service" in db or db.get("dbname") not in {
        "redrag_ci", "redrag_test", "redrag_web_test",
    }:
        raise RuntimeError("A disposable loopback database is required")
    started = time.monotonic()
    test_root = Path(__file__).resolve().parents[2] / "tests"
    sys.path.insert(0, str(test_root))
    try:
        from test_service_postgres import ServicePostgresTests
    finally:
        sys.path.pop(0)
    report = {}

    class BrowserRecovery(ServicePostgresTests):
        def check_recovery_history_in_web(self, run_id, scope, restore, entries):
            with self.store._connect() as db:
                postgres = db.execute("SELECT pg_postmaster_start_time() AS started, current_setting('server_version') AS version").fetchone()
            workspace = WebStore(self.store)
            first, second, password = secrets.token_hex(8), secrets.token_hex(8), secrets.token_urlsafe(24)
            for name in (first, second):
                workspace.provision_user(name, password)
            run_path = f"/projects/{self.project}/runs/{run_id}"
            history_path = f"{run_path}/attempts/{scope['attempt_id']}/state-readbacks"
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel="msedge", headless=True)
                owner, peer = browser.new_page(), browser.new_page()
                with server(conninfo) as (local_url, port):
                    attach(owner, local_url, first, password, self.owner)
                    attach(peer, local_url, second, password, self.other_owner)
                    owner.goto(local_url + run_path)
                    owner.get_by_role("link", name="서명 상태 조회 이력", exact=True).click()
                    expect(owner.get_by_role("heading", name="서명 상태 조회 이력", exact=True)).to_be_visible()
                    assert owner.url == local_url + history_path

                active_conninfo = conninfo
                if between_servers is not None:
                    self.worker.__exit__(None, None, None)
                    self.worker = None
                    active_conninfo = between_servers(conninfo)
                    self.store = Store(active_conninfo)
                with self.store._connect() as db:
                    restarted = db.execute("SELECT pg_postmaster_start_time() AS started").fetchone()["started"] > postgres["started"]
                if between_servers is not None:
                    assert restarted

                with server(active_conninfo, port):
                    assert owner.goto(local_url + history_path).status == 200
                    assert peer.goto(local_url + history_path).status == 404
                    expect(owner.get_by_text(scope["request_id"], exact=True)).to_be_visible()
                    expect(owner.get_by_text("이 실행의 앱 호출 1 / 3", exact=True)).to_be_visible()
                    expect(owner.get_by_text("현재 대상 전송 잠금 유지", exact=False)).to_be_visible()
                    rows = owner.locator("tbody tr")
                    expect(rows).to_have_count(4)
                    confirmed = rows.filter(has=owner.get_by_role("cell", name="조회 당시 원상 복구 확인", exact=True))
                    expect(confirmed.get_by_role("cell", name=restore["restore_id"], exact=True)).to_be_visible()
                    expect(confirmed.get_by_role("cell", name=restore["baseline_readback_id"], exact=True)).to_be_visible()
                    expect(rows.last.get_by_role("cell", name="이 조회에서 상태 미확인", exact=True)).to_be_visible()
                    content = owner.content()
                    assert all(value not in content for value in (self.owner, self.collector, entries[2]["state_checkpoint"]["before"]))
                report.update(browser="Microsoft Edge " + browser.version, postgresql=postgres["version"], postgresql_restarted=restarted)
                browser.close()
            ending = self.store.get_run(self.project, run_id)
            assert ending["cleanup_required"]["attempt_id"] == scope["attempt_id"] and len(ending["retries"]) == 0
            report.update(
                web_process_restarted=True, cross_owner_http_status=404, signed_readbacks_displayed=4,
                restoration_confirmed_at_observation=True, later_state_unconfirmed=True,
                calls_used=ending["calls_used"], call_limit=ending["call_limit"], target_interlock_preserved=True,
                redrag_retries=0, actual_model_calls=0,
            )

    BrowserRecovery.setUpClass()
    case = BrowserRecovery("test_authenticated_restoration_checks_the_baseline_and_preserves_retry_interlock")
    result = unittest.TestResult()
    case.run(result)
    if not result.wasSuccessful() or not report:
        raise RuntimeError("Recovery contract or browser check failed\n" + "\n".join(trace for _, trace in result.errors + result.failures))
    return {**report, "elapsed_seconds": round(time.monotonic() - started, 3)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = json.dumps(run(), indent=2) + "\n"
    if args.output:
        args.output.write_text(result, encoding="utf-8")
    print(result, end="")


if __name__ == "__main__":
    main()
