"""Exercise first-party app enrollment through a real Edge browser."""

import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time

from playwright.sync_api import expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict

from experiments.m2_workspace.browser_checks import create_project, server
from experiments.m2_workspace.identity_app import MAPPING, identity_app
from experiments.m2_workspace.saved_runs import FIXTURES
from redrag.service.store import Store
from redrag.service.web_store import WebStore


def main():
    conninfo = os.environ["REDRAG_TEST_DATABASE_URL"]
    db = conninfo_to_dict(conninfo)
    if db.get("host") != "127.0.0.1" or db.get("hostaddr", "127.0.0.1") != "127.0.0.1" or db.get("service") or db.get("dbname") not in {"redrag_ci", "redrag_test", "redrag_web_test"}:
        raise RuntimeError("A disposable loopback database is required")
    started = time.monotonic()
    store = Store(conninfo)
    store.migrate()
    workspace = WebStore(store)
    first_user, second_user, password = secrets.token_hex(8), secrets.token_hex(8), secrets.token_urlsafe(22)
    for username in (first_user, second_user):
        workspace.provision_user(username, password)

    with TemporaryDirectory() as tmp, identity_app() as (target, base), sync_playwright() as pw:
        vault_key = Path(tmp, "web-vault.key")
        vault_key.write_bytes(secrets.token_bytes(32))
        environment = {
            "REDRAG_WEB_APP_IDENTITY_URL": base + "/whoami",
            "REDRAG_WEB_APP_CERT_FILE": str(target.certificate_path),
            "REDRAG_WEB_VAULT_KEY_FILE": str(vault_key),
        }
        browser = pw.chromium.launch(channel=os.getenv("REDRAG_TEST_BROWSER_CHANNEL", "msedge"))
        owner, peer = browser.new_page(), browser.new_page()
        with server(conninfo, extra_env=environment) as (url, port):
            project_url = create_project(owner, url, first_user, password, "첫 프로젝트")
            create_project(peer, url, second_user, password, "둘째 프로젝트")
            owner.get_by_role("link", name="앱 연결", exact=True).click()
            owner.get_by_label("대상 ID").fill("local-app")
            owner.get_by_label("질문 URL").fill(base + "/chat")
            owner.get_by_label("JSON 필드 매핑").fill(json.dumps(MAPPING))
            owner.get_by_role("button", name="앱 등록").click()
            expect(owner.get_by_role("heading", name="앱과 테스트 계정")).to_be_visible()
            app_url = owner.url
            assert peer.goto(app_url).status == 404

            owner.get_by_role("link", name="독립 정책", exact=True).click()
            policy = json.loads((FIXTURES / "policy.json").read_text(encoding="utf-8"))
            policy.update(project_id=project_url.rsplit("/", 1)[1], target_id="local-app")
            owner.get_by_label("정규화 JSON").fill(json.dumps(policy))
            owner.get_by_role("button", name="정책 등록").click()
            expect(owner.get_by_role("cell", name=policy["policy_id"], exact=True)).to_be_visible()
            owner.goto(app_url)
            for identity, credential in (("member-a", "fixture-a-token"), ("manager-a", "fixture-manager-token")):
                owner.get_by_label("정책 ID").fill(policy["policy_id"])
                owner.get_by_label("정책 개정").fill(policy["revision"])
                owner.get_by_label("계정 ID").fill(identity)
                owner.get_by_label("Bearer 토큰").fill(credential)
                owner.get_by_role("button", name="계정 등록").click()
                account = owner.get_by_role("row").filter(has=owner.get_by_role("cell", name=identity, exact=True))
                account.get_by_role("button", name="신분 확인").click()
                expect(account.get_by_role("cell", name="등록 신분과 일치")).to_be_visible()
                assert credential not in owner.content()

        with server(conninfo, port, extra_env=environment):
            assert owner.goto(app_url).status == 200
            expect(owner.get_by_role("cell", name="등록 신분과 일치")).to_have_count(2)
            calls = len(target.requests)
            owner.get_by_role("button", name="신분 확인").first.click()
            expect(owner.get_by_role("cell", name="등록 신분과 일치")).to_have_count(2)
            assert target.requests[calls:] == [("/whoami", False), ("/whoami", True)]
            assert all(path == "/whoami" for path, _ in target.requests)
            assert peer.goto(app_url).status == 404
        print(json.dumps({"browser": browser.version, "registered_accounts": 2, "foreign_project_status": 404,
                          "restarted_server_check": True, "identity_gets": len(target.requests), "target_posts": 0,
                          "model_calls": 0, "elapsed_seconds": round(time.monotonic() - started, 3)}))
        browser.close()


if __name__ == "__main__":
    main()
