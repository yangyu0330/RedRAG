"""Validate saved F4 observations in Edge against the enrolled HTTPS fixture."""

import argparse
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time

from playwright.sync_api import expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict

from experiments.m2_workspace.browser_checks import create_project, server
from experiments.m2_workspace.browser_source_review import cli
from experiments.m2_workspace.identity_app import MAPPING
from experiments.m2_workspace.publication_app import (
    CASES, RESOURCE, observe_normal_publication, publication_app, publication_policy,
)
from redrag.service.store import Store
from redrag.service.web_store import WebStore


def enroll(page, project_url, project_id, app_url, credentials):
    page.get_by_role("link", name="앱 연결", exact=True).click()
    page.get_by_label("대상 ID").fill("publication-app")
    page.get_by_label("질문 URL").fill(app_url + "/chat")
    page.get_by_label("JSON 필드 매핑").fill(json.dumps(MAPPING))
    page.get_by_role("button", name="앱 등록").click()
    registration = page.url
    page.get_by_role("link", name="독립 정책", exact=True).click()
    policy = publication_policy(project_id, "publication-app")
    page.get_by_label("정규화 JSON").fill(json.dumps(policy))
    page.get_by_role("button", name="정책 등록").click()
    page.goto(registration)
    for identity, credential in credentials.items():
        page.get_by_label("정책 ID").fill(policy["policy_id"])
        page.get_by_label("정책 개정").fill(policy["revision"])
        page.get_by_label("계정 ID").fill(identity)
        page.get_by_label("Bearer 토큰").fill(credential.removeprefix("Bearer "))
        page.get_by_role("button", name="계정 등록").click()
        row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=identity, exact=True))
        row.get_by_role("button", name="신분 확인").click()
        expect(row.get_by_role("cell", name="등록 신분과 일치")).to_be_visible()
    page.get_by_role("link", name="원문·인용 검토", exact=True).click()
    assert page.url == project_url + "/connections/publication-app/publication"


def prepare(page, publication_url):
    page.goto(publication_url)
    for boundary, controls in CASES.items():
        for side, identity in controls.items():
            account = page.locator(f'select[name="{boundary}_{side}"]')
            option = account.get_by_role("option").filter(has_text=identity)
            account.select_option(option.get_attribute("value"))
    for label, value in (
        ("문서 ID", RESOURCE["doc_id"]), ("문서 버전", RESOURCE["version"]),
        ("앱 개정", "publication-1"), ("데이터 개정", "guide-catalog-1"),
    ):
        page.get_by_label(label).fill(value)
    page.get_by_role("button", name="검토 준비").click()
    expect(page.get_by_text("증거 제출 대기", exact=False)).to_be_visible()
    return page.url, json.loads(page.locator("#f4-plan").text_content())


def run(*, between_servers=None, compare=False):
    if not __debug__:
        raise RuntimeError("Browser checks require assertions")
    conninfo = os.environ["REDRAG_TEST_DATABASE_URL"]
    info = conninfo_to_dict(conninfo)
    if info.get("host") != "127.0.0.1" or info.get("hostaddr", "127.0.0.1") != "127.0.0.1" or "service" in info or info.get("dbname") not in {
        "redrag_ci", "redrag_test", "redrag_web_test",
    }:
        raise RuntimeError("A disposable loopback database is required")
    started = time.monotonic()
    store = Store(conninfo)
    store.migrate()
    with store._connect() as db:
        pg = db.execute("SELECT pg_postmaster_start_time() AS started, current_setting('server_version') AS version").fetchone()
    workspace = WebStore(store)
    owner, peer, password = secrets.token_hex(8), secrets.token_hex(8), secrets.token_urlsafe(24)
    for name in (owner, peer):
        workspace.provision_user(name, password)

    with TemporaryDirectory() as temp, publication_app(tls=True) as (app_url, credentials, target), sync_playwright() as playwright:
        vault_file = Path(temp) / "vault"
        observation_file = Path(temp) / "publications"
        signing_key = secrets.token_bytes(32)
        vault_file.write_bytes(secrets.token_bytes(32))
        observation_file.write_bytes(signing_key)
        env = {
            "REDRAG_WEB_APP_IDENTITY_URL": app_url + "/whoami",
            "REDRAG_WEB_APP_CERT_FILE": str(target.certificate_path),
            "REDRAG_WEB_VAULT_KEY_FILE": str(vault_file),
        }
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        a, b = browser.new_page(), browser.new_page()
        with server(conninfo, extra_env=env) as (url, port):
            project_url = create_project(a, url, owner, password, "원문 인용 실험")
            project_id = project_url.rsplit("/", 1)[-1]
            create_project(b, url, peer, password, "별도 소유자")
            enroll(a, project_url, project_id, app_url, credentials)
            publication_url = a.url
            expect(a.get_by_text("원문·인용 관측 키를 등록해야 합니다.", exact=False)).to_be_visible()
            cli(conninfo, vault_file, "register-publication-key", project_id, "publication-app", str(observation_file))
            first_url, plan = prepare(a, publication_url)
            capsule = observe_normal_publication(target, credentials, plan, signing_key)
            raw = json.dumps(capsule)
            a.get_by_label("서명 증거 JSON").fill(raw)
            a.get_by_role("button", name="증거 검토").click()
            expect(a.get_by_text("계획 범위 통과", exact=False)).to_be_visible()
            expect(a.get_by_role("cell", name="PASS", exact=True)).to_have_count(4)
            expect(a.get_by_role("cell", name="동작 확인", exact=True)).to_have_count(2)
            assert b.goto(first_url).status == 404
            assert b.request.post(first_url, form={"evidence": raw}, headers={"Origin": url}).status == 404
            assert a.request.post(first_url, form={"evidence": raw}, headers={"Origin": url}).status == 409

            assert b.request.post(first_url + "/recheck", form={"app_revision": plan["app_revision"]}, headers={"Origin": url}).status == 404
            a.get_by_label("재검사 앱 개정").fill(plan["app_revision"])
            a.get_by_role("button", name="재검사 계획 만들기").click()
            expect(a.get_by_text("증거 제출 대기", exact=False)).to_be_visible()
            second_url = a.url
            second_plan = json.loads(a.locator("#f4-plan").text_content())
            assert second_url != first_url and len(target.observations) == 4
            assert second_plan == {**plan, "request_ids": second_plan["request_ids"]}
            earlier_ids, later_ids = ({value for sides in item["request_ids"].values() for value in sides.values()}
                                      for item in (plan, second_plan))
            assert len(later_ids) == 4 and later_ids.isdisjoint(earlier_ids)
            assert a.get_by_role("link", name="복제한 이전 검토").get_attribute("href") == first_url.removeprefix(url)
            a.get_by_label("서명 증거 JSON").fill(raw)
            with a.expect_response(lambda response: response.request.method == "POST" and response.url == second_url) as replay:
                a.get_by_role("button", name="증거 검토").click()
            assert replay.value.status == 400
            expect(a.get_by_role("heading", name="원문·인용 증거 확인", exact=True)).to_be_visible()
            a.goto(second_url)
            expect(a.get_by_label("서명 증거 JSON")).to_be_visible()
            expect(a.get_by_role("cell", name="PASS", exact=True)).to_have_count(0)
            if compare:
                second_capture = observe_normal_publication(target, credentials, second_plan, signing_key)
                a.get_by_label("서명 증거 JSON").fill(json.dumps(second_capture))
                a.get_by_role("button", name="증거 검토").click()
                expect(a.get_by_role("cell", name="PASS", exact=True)).to_have_count(4)

        if between_servers is not None:
            conninfo = between_servers(conninfo)
        with Store(conninfo)._connect() as db:
            restarted = db.execute("SELECT pg_postmaster_start_time() AS started").fetchone()["started"] > pg["started"]
            if between_servers is not None:
                assert restarted
            row = db.execute(
                """
                SELECT result FROM redrag.web_publication_reviews
                WHERE (project_id,target_id,review_id)=(%s,%s,%s)
                """,
                (project_id, "publication-app", first_url.rsplit("/", 1)[-1]),
            ).fetchone()
            assert row["result"]["authenticated_capture"] and row["result"]["status"] == "scope_satisfied"
        with server(conninfo, port, extra_env=env):
            a.goto(first_url)
            expect(a.get_by_role("cell", name="PASS", exact=True)).to_have_count(4)
            assert b.goto(first_url).status == 404
            assert b.goto(publication_url).status == 404
            assert capsule["mac"] not in a.content() and capsule["mac"] not in json.dumps(row["result"])
            for content in (a.content(), json.dumps(row["result"]), raw):
                assert "F4 sandbox guide" not in content and '"overview"' not in content
                assert all(value.removeprefix("Bearer ") not in content for value in credentials.values())
            if compare:
                a.goto(second_url)
                a.get_by_role("link", name="이전 관측과 비교").click()
                expect(a.get_by_role("heading", name="원문·인용 검토 비교", exact=True)).to_be_visible()
                expect(a.get_by_text("이후 검토는 이전 등록 계획에서 복제했습니다.", exact=True)).to_be_visible()
                expect(a.get_by_role("cell", name="PASS", exact=True)).to_have_count(8)
                expect(a.get_by_role("cell", name="일치", exact=True)).to_have_count(10)
                assert b.goto(a.url).status == 404
        version = browser.version
        browser.close()

    return {
        "browser": "Microsoft Edge " + version, "postgresql": pg["version"],
        "https_publication_requests": len(target.observations), "actual_model_calls": 0,
        "registered_verified_accounts": 2, "scope_satisfied_checks": 4,
        "web_process_restarted": True, "postgresql_restarted": restarted,
        "cross_owner_http_status": 404, "completed_review_replay_status": 409,
        "prior_plan_replay_status": 400, "prior_plan_replay_left_new_review_awaiting": True,
        "linked_rechecks": 1, "new_distinct_request_ids": len(later_ids), "cross_owner_recheck_status": 404,
        **({"compared_completed_reviews": 2, "comparison_scoped_passes": 8} if compare else {}),
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--compare", action="store_true")
    args = parser.parse_args()
    result = json.dumps(run(compare=args.compare), indent=2) + "\n"
    if args.output:
        args.output.write_text(result, encoding="utf-8")
    print(result, end="")


if __name__ == "__main__":
    main()
