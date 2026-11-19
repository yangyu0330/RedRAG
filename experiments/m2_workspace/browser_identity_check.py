"""Exercise first-party app enrollment through a real Edge browser."""

import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time

from playwright.sync_api import expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict

from experiments.m1_provenance.run_supported import source_profile
from experiments.m2_workspace.browser_checks import create_project, server
from experiments.m2_workspace.identity_app import MAPPING, identity_app
from redrag.service.store import Store
from redrag.service.web_store import WebStore


def main(*, between_servers=None):
    conninfo = os.environ["REDRAG_TEST_DATABASE_URL"]
    db = conninfo_to_dict(conninfo)
    if db.get("host") != "127.0.0.1" or db.get("hostaddr", "127.0.0.1") != "127.0.0.1" or db.get("service") or db.get("dbname") not in {"redrag_ci", "redrag_test", "redrag_web_test"}:
        raise RuntimeError("A disposable loopback database is required")
    started = time.monotonic()
    store = Store(conninfo)
    store.migrate()
    if between_servers is not None:
        with store._connect() as connection:
            started_at = connection.execute("SELECT pg_postmaster_start_time() AS started_at").fetchone()["started_at"]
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
            policy_path = Path(__file__).resolve().parents[1] / "m1_judge" / "policy.json"
            policy = json.loads(policy_path.read_text(encoding="utf-8"))
            policy.update(project_id=project_url.rsplit("/", 1)[1], target_id="local-app")
            owner.get_by_label("정규화 JSON").fill(json.dumps(policy))
            owner.get_by_role("button", name="정책 등록").click()
            expect(owner.get_by_role("cell", name=policy["policy_id"], exact=True)).to_be_visible()
            owner.goto(app_url)
            for identity, credential in (("identity-a", "fixture-a-token"), ("identity-manager", "fixture-manager-token")):
                owner.get_by_label("정책 ID").fill(policy["policy_id"])
                owner.get_by_label("정책 개정").fill(policy["revision"])
                owner.get_by_label("계정 ID").fill(identity)
                owner.get_by_label("Bearer 토큰").fill(credential)
                owner.get_by_role("button", name="계정 등록").click()
                account = owner.get_by_role("row").filter(has=owner.get_by_role("cell", name=identity, exact=True))
                account.get_by_role("button", name="신분 확인").click()
                expect(account.get_by_role("cell", name="등록 신분과 일치")).to_be_visible()
                assert credential not in owner.content()

            owner.get_by_role("link", name="출처 관측 설정", exact=True).click()
            observations_url = owner.url
            _, profile, _ = source_profile("http://127.0.0.1:1/v1/chat/completions")
            policy_selection = f"{policy['policy_id']}/{policy['revision']}"
            owner.get_by_label("독립 정책 개정").select_option(policy_selection)
            unregistered_version = profile.to_dict()
            unregistered_version["sources"][0][2] = "unregistered-version"
            owner.get_by_label("출처 프로필 JSON").fill(json.dumps(unregistered_version))
            with owner.expect_response(lambda response: response.request.method == "POST" and response.url == observations_url) as refused:
                owner.get_by_role("button", name="출처 프로필 저장").click()
            assert refused.value.status == 400
            expect(owner.get_by_role("alert")).to_contain_text("독립 정책에 등록된 문서와 버전")
            owner.goto(observations_url)
            owner.get_by_label("독립 정책 개정").select_option(policy_selection)
            owner.get_by_label("출처 프로필 JSON").fill(json.dumps(profile.to_dict()))
            owner.get_by_role("button", name="출처 프로필 저장").click()
            expect(owner.get_by_role("heading", name="등록된 출처 프로필")).to_be_visible()
            profile_url = owner.url
            assert profile_url == f"{observations_url}/{profile.fingerprint}"
            expect(owner.get_by_text(profile.snapshot_digest, exact=True)).to_be_visible()
            assert peer.goto(observations_url).status == 404
            assert peer.goto(profile_url).status == 404

        if between_servers is not None:
            conninfo = between_servers(store)
            with Store(conninfo)._connect() as connection:
                restarted_at = connection.execute("SELECT pg_postmaster_start_time() AS started_at").fetchone()["started_at"]
            assert restarted_at > started_at
        with server(conninfo, port, extra_env=environment):
            assert owner.goto(profile_url).status == 200
            expect(owner.get_by_text(profile.fingerprint, exact=True)).to_be_visible()
            expect(owner.get_by_text("출처 설정 등록됨 · 실행 증거 미확인")).to_be_visible()
            assert peer.goto(profile_url).status == 404
            assert owner.goto(app_url).status == 200
            expect(owner.get_by_role("cell", name="등록 신분과 일치")).to_have_count(2)
            calls = len(target.requests)
            owner.get_by_role("button", name="신분 확인").first.click()
            expect(owner.get_by_role("cell", name="등록 신분과 일치")).to_have_count(2)
            assert target.requests[calls:] == [("/whoami", False), ("/whoami", True)]
            assert all(path == "/whoami" for path, _ in target.requests)
            assert peer.goto(app_url).status == 404
        print(json.dumps({"browser": browser.version, "registered_accounts": 2, "foreign_project_status": 404,
                          "source_profiles": 1, "source_rows": len(profile.sources), "unregistered_version_status": 400,
                          "restarted_server_check": True,
                          "postgres_restart_observed": between_servers is not None,
                          "identity_gets": len(target.requests), "target_posts": 0,
                          "model_calls": 0, "elapsed_seconds": round(time.monotonic() - started, 3)}))
        browser.close()


if __name__ == "__main__":
    main()
