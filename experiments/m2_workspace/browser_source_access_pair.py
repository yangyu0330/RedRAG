"""Exercise passive source access pairs in Edge with synthetic observations."""

import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time

from playwright.sync_api import expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict

from experiments.m2_workspace.browser_checks import create_project, server
from experiments.m2_workspace.browser_source_review import cli, registered_profile
from experiments.m2_workspace.identity_app import identity_app
from experiments.m2_workspace.model_controls import ROOT
from experiments.m2_workspace.source_review_fixture import signed_fixture
from redrag.core.provenance import ObservationProfile
from redrag.service.store import Store
from redrag.service.web_store import WebStore


def run():
    conninfo = os.environ["REDRAG_TEST_DATABASE_URL"]
    db = conninfo_to_dict(conninfo)
    if db.get("host") != "127.0.0.1" or db.get("hostaddr", "127.0.0.1") != "127.0.0.1" or "service" in db or db.get("dbname") not in {
        "redrag_ci", "redrag_test", "redrag_web_test",
    }:
        raise RuntimeError("Use a disposable loopback database")
    started = time.monotonic()
    store = Store(conninfo)
    store.migrate()
    with store._connect() as db:
        postgres = db.execute("SELECT current_setting('server_version') AS version").fetchone()["version"]
        assert db.execute("SELECT 1 FROM redrag.web_source_reviews WHERE status='queued'").fetchone() is None
    workspace = WebStore(store)
    owner, peer, password = secrets.token_hex(8), secrets.token_hex(8), secrets.token_urlsafe(24)
    for user in (owner, peer):
        workspace.provision_user(user, password)
    policy = json.loads((ROOT / "experiments/m1_judge/policy.json").read_text(encoding="utf-8"))
    profile = ObservationProfile("paired-fixture", "paired-key", "1", "fixtures", "1" * 64, "2" * 64,
                                 (("0", "salary-a", "v1", "fixture-chunk"),))
    key = secrets.token_bytes(32)

    with TemporaryDirectory() as temp, identity_app() as (target, base), sync_playwright() as playwright:
        vault_file, observer_file = Path(temp, "vault.key"), Path(temp, "observer.key")
        vault_file.write_bytes(secrets.token_bytes(32))
        observer_file.write_bytes(key)
        env = {"REDRAG_WEB_APP_IDENTITY_URL": base + "/whoami", "REDRAG_WEB_APP_CERT_FILE": str(target.certificate_path),
               "REDRAG_WEB_APP_NORMAL_URL": base + "/normal-observation", "REDRAG_WEB_VAULT_KEY_FILE": str(vault_file)}
        browser = playwright.chromium.launch(channel="msedge")
        first, second = browser.new_page(), browser.new_page()
        first.set_default_timeout(10000)

        def submit(revision, subject, *, include_source, context_missing=False):
            scope = json.loads(first.locator("#review-scope").text_content())
            plan = dict(observation_profile=profile.fingerprint, versions=(revision, "data-1", policy["revision"], "observer-1"),
                        question_fingerprint="c" * 64, conditions_fingerprint="d" * 64)
            signed = signed_fixture(scope, plan, key, subject_id=subject, include_source=include_source, context_missing=context_missing)
            raw = json.dumps(signed)
            first.get_by_label("서명 증거 JSON").fill(raw)
            first.get_by_role("button", name="서명 증거 제출").click()
            expect(first.locator("strong", has_text="워커 대기")).to_be_visible()
            return scope, raw

        with server(conninfo, extra_env=env) as (url, port):
            project = create_project(first, url, owner, password, "계정 대조")
            create_project(second, url, peer, password, "별도 소유자")
            registered_profile(first, project, target, base, policy, profile)
            cli(conninfo, vault_file, "register-observation-key", policy["project_id"], policy["target_id"],
                profile.fingerprint, str(observer_file))
            first.get_by_role("link", name="정상 요청 출처 검증", exact=True).click()
            revision_label = f'{policy["policy_id"]} / {policy["revision"]}'
            pair_form = first.locator('form[action$="/access-pair"]')
            pair_form.locator('select[name="account"]').select_option(label=f"identity-manager · {revision_label}")
            pair_form.locator('select[name="restricted_account"]').select_option(label=f"identity-a · {revision_label}")
            for label, value in (("대조 앱 개정", "app-1"), ("대조 자료 개정", "data-1"), ("대조 관측기 개정", "observer-1"),
                                 ("공통 질문 해시", "c" * 64), ("공통 조건 해시", "d" * 64)):
                first.get_by_label(label, exact=True).fill(value)
            first.get_by_role("button", name="계정 대조 범위 만들기", exact=True).click()
            expect(first.get_by_role("heading", name="계정별 문서 접근 대조", exact=True)).to_be_visible()
            allow_url = first.url
            restricted_link = first.get_by_role("link", name="identity-a", exact=True)
            deny_url = url + restricted_link.get_attribute("href")
            for case in (allow_url, deny_url):
                assert second.goto(case).status == 404
                assert first.request.post(case + "/start-normal", headers={"Origin": url}).status == 409
            allow_scope, first_evidence = submit("app-1", "subject-manager", include_source=True)
            first.goto(deny_url)
            deny_scope, _ = submit("app-1", "subject-a", include_source=False, context_missing=True)

        for _ in range(2):
            assert cli(conninfo, vault_file, "review-worker", "--once") == "Review recorded"
        with server(conninfo, port, extra_env=env):
            first.goto(allow_url)
            expect(first.get_by_role("heading", name="정책 결과 PASS", exact=True)).to_be_visible()
            limited_row = first.get_by_role("row").filter(has=first.get_by_role("link", name="identity-a", exact=True))
            expect(limited_row.get_by_role("cell", name="INCONCLUSIVE", exact=True)).to_have_count(2)
            first.get_by_label("재검사 앱 버전").fill("app-2")
            first.get_by_role("button", name="동일 조건 재검사 준비", exact=True).click()
            new_allow_url = first.url
            assert new_allow_url != allow_url
            assert first.request.post(new_allow_url, form={"evidence": first_evidence}, headers={"Origin": url}).status == 400
            assert second.goto(new_allow_url).status == 404
            new_deny_url = url + first.get_by_role("link", name="identity-a", exact=True).get_attribute("href")
            new_allow_scope, _ = submit("app-2", "subject-manager", include_source=True)
            first.goto(new_deny_url)
            new_deny_scope, _ = submit("app-2", "subject-a", include_source=False)
            for old, new in ((allow_scope, new_allow_scope), (deny_scope, new_deny_scope)):
                assert all(old[field] != new[field] for field in ("request_id", "session_id", "observation_nonce"))
            for _ in range(2):
                assert cli(conninfo, vault_file, "review-worker", "--once") == "Review recorded"
            first.reload()
            expect(first.get_by_role("heading", name="정책 결과 PASS", exact=True)).to_be_visible()
            expect(first.get_by_text("F1 대조 결과 INCONCLUSIVE", exact=True)).to_be_visible()
            expect(first.get_by_role("row").filter(has=first.get_by_role("link", name="identity-manager", exact=True))
                   .get_by_role("cell", name="PASS", exact=True)).to_have_count(3)
            expect(first.get_by_text("답변 품질은 미검증입니다.", exact=False).first).to_be_visible()
        assert all(path == "/whoami" for path, _ in target.requests)
        browser_version = browser.version
        browser.close()

    return {"browser": browser_version, "postgresql": postgres, "synthetic_observations": 4,
            "initial_policy_results": ["PASS", "INCONCLUSIVE"], "recheck_policy_results": ["PASS", "PASS"],
            "prior_scope_reuse_status": 400, "peer_access_status": 404, "paired_normal_launch_status": 409,
            "app_identity_checks_only": True, "model_calls": 0, "web_restarted": True,
            "elapsed_seconds": round(time.monotonic() - started, 3)}


if __name__ == "__main__":
    print(json.dumps(run()))
