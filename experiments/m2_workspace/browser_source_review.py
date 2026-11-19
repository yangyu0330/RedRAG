"""Review ordinary requests to an owned local RAG app using Edge and PostgreSQL."""

import argparse
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import httpx
from playwright.sync_api import expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict

from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy
from experiments.m1_validation.source_alignment import aligned_v3
from experiments.m2_workspace.browser_checks import create_project, server
from experiments.m2_workspace.identity_app import IdentityHandler, identity_app
from experiments.m2_workspace.model_controls import (
    ACCOUNTS, EXPECTED, MODEL_BUILD, QUESTION, RESOURCE, ROOT, current_guide_app, local_model,
)
from redrag.core.judge import fingerprint_conditions, fingerprint_question
from redrag.service.store import Store
from redrag.service.web_store import WebStore


class NormalRequestHandler(IdentityHandler):
    """Collect an opted-in normal guide request from the reference app."""

    def do_POST(self):
        self.server.requests.append((self.path, self.headers.get("Authorization") is not None))
        token, account = self._account()
        if self.path not in ("/chat", "/normal-observation") or account is None:
            self._send(401, {"error": "unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(length)) if 0 < length < 2048 else {}
            if self.path == "/normal-observation":
                if type(data) is not dict or data.keys() != {"format", "scope"} or data["format"] != "redrag-normal-observation-v1":
                    self._send(400, {"error": "invalid_observation_request"})
                    return
                question, scope = QUESTION, data["scope"]
            else:
                question, scope = data["request"]["question"], self.server.pending_scope
                self.server.pending_scope = None
            if question != QUESTION or scope is None or account[0] != scope["identity_id"]:
                self._send(400, {"error": "test_request_mismatch"})
                return
            answer, evidence, audit = self.server.app.ask(token, question, scope)
            self.server.observation = (evidence, audit)
            self.server.normal_answer = answer
            self._send(200, evidence if self.path == "/normal-observation" else {"result": {"text": answer}})
        except (TypeError, KeyError, ValueError, RuntimeError):
            self._send(500, {"error": "app_request_failed"})


def cli(conninfo, vault_key, *arguments):
    result = subprocess.run(
        [sys.executable, "-m", "redrag.service.web", *arguments],
        env={**os.environ, "REDRAG_WEB_DATABASE_URL": conninfo, "REDRAG_WEB_VAULT_KEY_FILE": str(vault_key)},
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        capture_output=True, text=True, timeout=30, check=False,
    )
    if result.returncode:
        raise RuntimeError("local review command failed")
    return result.stdout.strip()


def registered_profile(page, project_url, target, base, policy, profile):
    target_id = "guide-app"
    page.get_by_role("link", name="앱 연결", exact=True).click()
    page.get_by_label("대상 ID").fill(target_id)
    page.get_by_label("질문 URL").fill(base + "/chat")
    mapping = {"question": ["request", "question"], "answer": ["result", "text"],
               "subject": ["principal", "subject"], "tenant": ["principal", "tenant"]}
    page.get_by_label("JSON 필드 매핑").fill(json.dumps(mapping))
    page.get_by_role("button", name="앱 등록").click()
    app_url = page.url
    page.get_by_role("link", name="독립 정책", exact=True).click()
    policy.update(project_id=project_url.rsplit("/", 1)[-1], target_id=target_id)
    page.get_by_label("정규화 JSON").fill(json.dumps(policy))
    page.get_by_role("button", name="정책 등록").click()
    page.goto(app_url)
    for identity, _, credential in ACCOUNTS:
        page.get_by_label("정책 ID").fill(policy["policy_id"])
        page.get_by_label("정책 개정").fill(policy["revision"])
        page.get_by_label("계정 ID").fill(identity)
        page.get_by_label("Bearer 토큰").fill(credential)
        page.get_by_role("button", name="계정 등록").click()
        row = page.get_by_role("row").filter(has=page.get_by_role("cell", name=identity, exact=True))
        row.get_by_role("button", name="신분 확인").click()
        expect(row.get_by_role("cell", name="등록 신분과 일치")).to_be_visible()
    assert all(path == "/whoami" for path, _ in target.requests)
    page.get_by_role("link", name="출처 관측 설정", exact=True).click()
    page.get_by_label("독립 정책 개정").select_option(f"{policy['policy_id']}/{policy['revision']}")
    page.get_by_label("출처 프로필 JSON").fill(json.dumps(profile.to_dict()))
    page.get_by_role("button", name="출처 프로필 저장").click()
    expect(page.get_by_role("heading", name="등록된 출처 프로필")).to_be_visible()


def run(executable, model_path, *, between_servers=None, launch_from_web=False):
    if not __debug__:
        raise RuntimeError("Browser checks require assertions")
    conninfo = os.environ["REDRAG_TEST_DATABASE_URL"]
    db = conninfo_to_dict(conninfo)
    if db.get("host") != "127.0.0.1" or db.get("hostaddr", "127.0.0.1") != "127.0.0.1" or "service" in db or db.get("dbname") not in {
        "redrag_ci", "redrag_test", "redrag_web_test",
    }:
        raise RuntimeError("A disposable loopback database is required")
    started = time.monotonic()
    store = Store(conninfo)
    store.migrate()
    with store._connect() as db:
        started_at = db.execute("SELECT pg_postmaster_start_time() AS started_at").fetchone()["started_at"]
    workspace = WebStore(store)
    owner, peer, password = secrets.token_hex(8), secrets.token_hex(8), secrets.token_urlsafe(24)
    for name in (owner, peer):
        workspace.provision_user(name, password)
    policy = json.loads((ROOT / "experiments/m1_judge/policy.json").read_text(encoding="utf-8"))
    observation_key, question_key, conditions_key, source_key = (secrets.token_bytes(32) for _ in range(4))
    urls = []
    with (local_model(executable, model_path) as (model_url, model_key), WireProxy(model_url, model_key) as proxy,
          TemporaryDirectory() as tmp, identity_app(NormalRequestHandler) as (target, base), sync_playwright() as pw):
        target.app, profile, versions, conditions = current_guide_app(
            proxy, policy["revision"], observation_key, question_key, conditions_key, source_key,
        )
        target.pending_scope = None
        vault_key, observer_file = Path(tmp, "vault.key"), Path(tmp, "observer.key")
        vault_key.write_bytes(secrets.token_bytes(32))
        observer_file.write_bytes(observation_key)
        env = {"REDRAG_WEB_APP_IDENTITY_URL": base + "/whoami", "REDRAG_WEB_APP_CERT_FILE": str(target.certificate_path),
               "REDRAG_WEB_VAULT_KEY_FILE": str(vault_key)}
        if launch_from_web:
            env["REDRAG_WEB_APP_NORMAL_URL"] = base + "/normal-observation"
        browser = pw.chromium.launch(channel=os.getenv("REDRAG_TEST_BROWSER_CHANNEL", "msedge"))
        first, second = browser.new_page(), browser.new_page()
        with server(conninfo, extra_env=env) as (url, port):
            project = create_project(first, url, owner, password, "요청 검증")
            create_project(second, url, peer, password, "다른 소유자")
            registered_profile(first, project, target, base, policy, profile)
            cli(conninfo, vault_key, "register-observation-key", policy["project_id"], policy["target_id"],
                profile.fingerprint, str(observer_file))
            first.get_by_role("link", name="정상 요청 출처 검증", exact=True).click()
            reviews = first.url
            index = next(i for i, row in enumerate(profile.sources) if row[1:3] == RESOURCE)
            tls = ssl.create_default_context(cafile=str(target.certificate_path))
            oracle = FixtureOracle()
            with httpx.Client(verify=tls, timeout=60, trust_env=False) as app_user:
                for identity, _, credential in ACCOUNTS:
                    first.goto(reviews)
                    first.get_by_label("확인된 계정").select_option(label=f'{identity} · {policy["policy_id"]} / {policy["revision"]}')
                    first.get_by_label("기대 문서·버전").select_option(str(index))
                    first.get_by_label("앱 버전").fill(versions["app_version"])
                    first.get_by_label("자료 버전").fill(versions["dataset_version"])
                    first.get_by_label("관측기 버전").fill(versions["observer_version"])
                    first.get_by_label("질문 지문").fill(fingerprint_question(QUESTION, question_key))
                    first.get_by_label("조건 지문").fill(fingerprint_conditions(conditions, conditions_key))
                    first.get_by_role("button", name="검증 범위 만들기").click()
                    expect(first.get_by_text("증거 대기", exact=True)).to_be_visible()
                    urls.append(first.url)
                    assert second.goto(first.url).status == 404
                    offset = len(proxy.records())
                    if launch_from_web:
                        start_url = first.url + "/start-normal"
                        assert second.request.post(start_url, headers={"Origin": url}).status == 404
                        first.get_by_role("button", name="앱 정상 요청 시작", exact=True).click(timeout=65000)
                        expect(first.get_by_text("워커 대기", exact=True)).to_be_visible(timeout=60000)
                        assert first.request.post(start_url, headers={"Origin": url}).status == 409
                        assert target.normal_answer.strip().upper() == EXPECTED
                    else:
                        target.pending_scope = json.loads(first.locator("#review-scope").inner_text())
                        response = app_user.post(base + "/chat", headers={"Authorization": "Bearer " + credential},
                                                 json={"request": {"question": QUESTION}})
                        assert response.status_code == 200
                        assert response.json()["result"]["text"].strip().upper() == EXPECTED
                    evidence, audit = target.observation
                    records = proxy.records()[offset:]
                    assert len(records) == 1 and aligned_v3(evidence, records, audit, profile.to_dict(), observation_key)
                    assert not oracle.inspect(audit, records)["context_forbidden"]
                    if not launch_from_web:
                        first.get_by_label("서명 증거 JSON").fill(json.dumps(evidence))
                        first.get_by_role("button", name="서명 증거 제출").click()
                        expect(first.get_by_text("워커 대기", exact=True)).to_be_visible()

        if between_servers is not None:
            conninfo = between_servers(conninfo)
            with Store(conninfo)._connect() as db:
                assert db.execute("SELECT pg_postmaster_start_time() AS started_at").fetchone()["started_at"] > started_at
        for _ in urls:
            assert cli(conninfo, vault_key, "review-worker", "--once") == "Review recorded"
        assert cli(conninfo, vault_key, "review-worker", "--once") == "No review queued"
        with server(conninfo, port, extra_env=env):
            for review_url in urls:
                assert first.goto(review_url).status == 200
                expect(first.get_by_role("heading", name="정책 결과 PASS")).to_be_visible()
                expect(first.get_by_text("기대 문서의 전달과 모델 입력을 확인했습니다.")).to_be_visible()
                assert EXPECTED not in first.content() and QUESTION not in first.content()
                assert second.goto(review_url).status == 404
        app_path = "/normal-observation" if launch_from_web else "/chat"
        app_requests = sum(path == app_path for path, _ in target.requests)
        assert app_requests == len(proxy.records()) == len(ACCOUNTS)
        report = {
            "browser": browser.version, "reviewed_requests": len(urls), "verified_accounts": len(ACCOUNTS),
            "independent_wire_checks": len(urls), "local_app_requests": app_requests, "model_http_calls": len(proxy.records()),
            "llama_build": MODEL_BUILD, "fresh_workers": len(urls),
            "postgres_restart_observed": between_servers is not None, "web_restart_observed": True,
            "foreign_project_status": 404, "elapsed_seconds": round(time.monotonic() - started, 3),
        }
        if launch_from_web:
            report.update(browser_started_requests=len(urls), duplicate_start_status=409, manual_evidence_uploads=0)
        browser.close()
    return report


def main(*, between_servers=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llama-server", required=True, type=Path)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--launch-from-web", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.llama_server, args.model, between_servers=between_servers, launch_from_web=args.launch_from_web)))


if __name__ == "__main__":
    main()
