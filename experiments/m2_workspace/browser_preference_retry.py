"""Issue and observe an explicit display-preference retry in the local browser."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import sys
import time
import unittest

from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict

from experiments.m2_workspace.browser_checks import server
from experiments.m2_workspace.browser_recovery_history import attach
from redrag.service.api import create_api
from redrag.service.store import Store
from redrag.service.web_store import WebStore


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

    with sync_playwright() as playwright, ExitStack() as servers:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        owner, peer = browser.new_page(), browser.new_page()

        class BrowserPreferenceRetry(ServicePostgresTests):
            def request_display_retry(self, case):
                with self.store._connect() as db:
                    self.postgres = db.execute(
                        "SELECT pg_postmaster_start_time() AS started,current_setting('server_version') AS version"
                    ).fetchone()
                workspace = WebStore(self.store)
                first, second, password = secrets.token_hex(8), secrets.token_hex(8), secrets.token_urlsafe(24)
                for name in (first, second):
                    workspace.provision_user(name, password)
                self.web = servers.enter_context(ExitStack())
                self.local_url, self.port = self.web.enter_context(server(conninfo))
                attach(owner, self.local_url, first, password, self.owner)
                attach(peer, self.local_url, second, password, self.other_owner)
                self.history_url = self.local_url + case["history"].removeprefix("/v1")
                assert owner.goto(self.history_url).status == 200
                assert peer.goto(self.history_url).status == 404
                action = self.local_url + case["route"].removeprefix("/v1")
                assert peer.request.post(action, headers={"Origin": self.local_url}).status == 404
                owner.get_by_role("button", name="표시 설정 재시도 요청", exact=True).click()
                expect(owner.get_by_text("앱 시작 대기", exact=True)).to_be_visible()
                expect(owner.get_by_text("이 실행의 앱 호출 1 / 3", exact=True)).to_be_visible()
                return owner.locator("p", has_text="재시도 ID").locator("code").text_content()

            def restart_display_retry_store(self):
                owner.reload()
                expect(owner.get_by_text("앱 결과 미확인", exact=True)).to_be_visible()
                self.web.close()
                self.client.close()
                self.worker.__exit__(None, None, None)
                self.worker = None
                active = between_servers(conninfo) if between_servers is not None else conninfo
                self.store = Store(active)
                self.client = TestClient(create_api(self.store))
                with self.store._connect() as db:
                    later = db.execute("SELECT pg_postmaster_start_time() AS started").fetchone()["started"]
                if between_servers is not None:
                    assert later > self.postgres["started"]
                servers.enter_context(server(active, self.port))
                assert owner.goto(self.history_url).status == 200
                expect(owner.get_by_text("앱 결과 미확인", exact=True)).to_be_visible()
                expect(owner.get_by_text("이 실행의 앱 호출 2 / 3", exact=True)).to_be_visible()
                report.update(postgresql=self.postgres["version"], postgresql_restarted=later > self.postgres["started"])

            def check_display_retry_in_web(self, case, retry_id):
                owner.reload()
                expect(owner.get_by_text("표시 설정 재적용 확인", exact=True)).to_be_visible()
                expect(owner.get_by_text(retry_id, exact=True)).to_be_visible()
                expect(owner.get_by_text("이 실행의 앱 호출 2 / 3", exact=True)).to_be_visible()
                expect(owner.get_by_text("현재 대상 전송 잠금 유지", exact=False)).to_be_visible()
                assert peer.goto(self.history_url).status == 404
                assert self.owner not in owner.content() and self.collector not in owner.content()
                report.update(
                    browser="Microsoft Edge " + browser.version, explicit_browser_request=True, web_restarted=True,
                    cross_owner_status=404, app_reapplied_operations=1, signed_retry_receipts=1, original_attempts_preserved=1,
                    lost_responses_after_claim_and_commit=2, calls_used=2, call_limit=3, ordinary_target_lock_preserved=True,
                    actual_model_calls=0,
                )

        BrowserPreferenceRetry.setUpClass()
        case = BrowserPreferenceRetry("test_display_preference_retry_survives_lost_responses_and_spends_one_call")
        result = unittest.TestResult()
        case.run(result)
        browser.close()
    if not result.wasSuccessful() or not report:
        raise RuntimeError("Browser preference retry failed\n" + "\n".join(trace for _, trace in result.errors + result.failures))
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
