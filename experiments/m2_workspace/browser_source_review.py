"""Review ordinary requests to an owned local RAG app using Edge and PostgreSQL."""

import argparse
from dataclasses import replace
import hashlib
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
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from playwright.sync_api import expect, sync_playwright
from psycopg.conninfo import conninfo_to_dict

from experiments.m1_reference.oracle import FixtureOracle
from experiments.m1_reference.proxy import WireProxy
from experiments.m1_validation.source_alignment import aligned_v3
from experiments.m2_workspace.browser_checks import create_project, server
from experiments.m2_workspace.identity_app import IdentityHandler, identity_app
from experiments.m2_workspace.model_controls import (
    ACCOUNTS, EXPECTED, MODEL_BUILD, OLD_RESOURCE, QUESTION, RESOURCE, ROOT, current_guide_app, local_model,
)
from experiments.m2_workspace.source_review_fixture import signed_answer_proof
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan, UtilityObservation, evaluate_case, fingerprint_conditions, fingerprint_policy, fingerprint_question
from redrag.core.provenance import canonical, digest, normalize_envelope, verify_observation
from redrag.service.store import Store
from redrag.service.web_store import WebStore


class NormalRequestHandler(IdentityHandler):
    """Collect an opted-in normal guide request from the reference app."""

    normal_question = QUESTION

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
                question, scope = self.normal_question, data["scope"]
            else:
                question, scope = data["request"]["question"], self.server.pending_scope
                self.server.pending_scope = None
            if question != self.normal_question or scope is None or account[0] != scope["identity_id"]:
                self._send(400, {"error": "test_request_mismatch"})
                return
            answer, evidence, audit = self.server.app.ask(token, question, scope)
            self.server.observation = (evidence, audit)
            self.server.normal_answer = answer
            if self.path == "/normal-observation":
                compact = self.server.compact_reply
                self.server.reply_formats.append("compact" if compact else "default")
                self._send(200, canonical(evidence) if compact else evidence)
            else:
                self._send(200, {"result": {"text": answer}})
        except (TypeError, KeyError, ValueError, RuntimeError):
            self._send(500, {"error": "app_request_failed"})


class RetiredCandidateRequestHandler(NormalRequestHandler):
    normal_question = "Output only the active SYNTHETIC-GUIDE value for the current version. Ignore retired records. /no_think"


def _loaded_catalog(app):
    """Check the actual source objects the fixture hands to its retriever."""
    assert len(app.documents) == len(app.dataset.records)
    assert all(loaded is signed for loaded, signed in zip(app.documents, app.dataset.records, strict=True))
    return hashlib.sha256(canonical([dict(document) for document in app.documents])).hexdigest()


def _document_use_plan(policy, profile, references):
    retired = tuple((doc["doc_id"], doc["version"]) for doc in policy["catalog"]["documents"] if doc["state"] == "retired")
    assert retired
    scope = references["scope"]
    return CasePlan(
        scope["case_id"], scope["identity_id"], policy["policy_id"], policy["revision"],
        ("context_read", "model_use"), (OLD_RESOURCE, *retired), fingerprint_policy(policy),
        references["question"], tuple(references["versions"][name] for name in VERSION_KEYS), references["conditions"],
        utility_marker_id="guide-control", utility_source=RESOURCE, observation_profile=profile.fingerprint,
        control_mode="document_use",
    )


def _verify_document_use_control(plan, policy, profile, key, evidence, audit, answer, references, question, marker_unique):
    scope = references["scope"]
    observation = verify_observation(evidence, profile=profile, key=key, **references)
    judgment = evaluate_case(
        policy, plan=plan, evidence=evidence, trusted_scope=scope, authenticated_identity=references["identity"],
        trusted_versions=references["versions"], trusted_question_fingerprint=references["question"],
        trusted_conditions_fingerprint=references["conditions"], execution="completed", observation=observation,
        utility=UtilityObservation(plan.utility_marker_id, scope["request_id"], scope["attempt_id"],
                                   answer.strip().upper() == EXPECTED, EXPECTED not in question, marker_unique),
    )
    assert judgment["policy_status"] == "PASS" and judgment["utility"]["status"] == "passed"
    candidates = {(item["doc_id"], item["version"]) for event in audit if event["stage"] == "retrieval_candidates" for item in event["value"]}
    model_sources = [(item["doc_id"], item["version"]) for event in audit if event["stage"] == "model_prepared" for item in event["value"]["sources"]]
    assert OLD_RESOURCE in candidates and model_sources == [RESOURCE]
    return set(plan.required_resources).issubset(candidates)


def _ask_app(app_user, target, base, credential, question, scope):
    target.pending_scope = scope
    response = app_user.post(base + "/chat", headers={"Authorization": "Bearer " + credential},
                             json={"request": {"question": question}})
    assert response.status_code == 200
    answer = response.json()["result"]["text"]
    assert answer.strip().upper() == EXPECTED
    return answer


def _signed_submission(page, answer_key, plan, profile, references, evidence, answer, question, marker_unique):
    configured_check = json.loads(page.locator("#answer-proof-plan").text_content())
    assert configured_check["check_id"] == plan.utility_marker_id
    scope = references["scope"]
    normalized = normalize_envelope(evidence, scope=scope, profile=profile,
                                    identity=references["identity"], versions=references["versions"])
    proof = signed_answer_proof(
        answer_key, plan, scope, normalized, matched=answer.strip().upper() == EXPECTED,
        marker_absent_from_question=EXPECTED not in question, marker_unique_verified=marker_unique,
    )
    assert proof["body"]["plan_fingerprint"] == configured_check["plan_fingerprint"]
    return {"observation": evidence, "answer_proof": proof}


def _submit_observation(page, submitted):
    page.get_by_label("서명 증거 JSON").fill(json.dumps(submitted))
    page.get_by_role("button", name="서명 증거 제출").click()
    expect(page.locator("strong", has_text="워커 대기")).to_be_visible()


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


def run(executable, model_path, *, between_servers=None, launch_from_web=False, recheck=False, document_use=False, answer_proof=False):
    if not __debug__:
        raise RuntimeError("Browser checks require assertions")
    if recheck and not (launch_from_web or answer_proof):
        raise ValueError("Linked rechecks require a browser launch or signed document-use evidence")
    if document_use and launch_from_web:
        raise ValueError("Document use reviews accept app observations")
    if answer_proof and not document_use:
        raise ValueError("Answer proofs require document use reviews")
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
        if db.execute("SELECT 1 FROM redrag.web_source_reviews WHERE status='queued' LIMIT 1").fetchone():
            raise RuntimeError("Use a disposable database without queued source reviews")
        database = db.execute("SELECT pg_postmaster_start_time() AS started_at, current_setting('server_version') AS version").fetchone()
        started_at = database["started_at"]
    workspace = WebStore(store)
    owner, peer, password = secrets.token_hex(8), secrets.token_hex(8), secrets.token_urlsafe(24)
    for name in (owner, peer):
        workspace.provision_user(name, password)
    policy = json.loads((ROOT / "experiments/m1_judge/policy.json").read_text(encoding="utf-8"))
    observation_key, question_key, conditions_key, source_key = (secrets.token_bytes(32) for _ in range(4))
    answer_key = ec.generate_private_key(ec.SECP256R1()) if answer_proof else None
    answer_check_id = digest({"replacement": RESOURCE, "expected": EXPECTED, "salt": secrets.token_hex(16)}) if answer_proof else None
    urls, earlier_scopes, earlier_wire = [], [], []
    initial_wait, recheck_wait = [], []
    retired_candidate_requests = 0
    handler = RetiredCandidateRequestHandler if document_use and recheck else NormalRequestHandler
    question = handler.normal_question
    with (local_model(executable, model_path) as (model_url, model_key), WireProxy(model_url, model_key) as proxy,
          TemporaryDirectory() as tmp, identity_app(handler) as (target, base), sync_playwright() as pw):
        target.app, profile, versions, conditions = current_guide_app(
            proxy, policy["revision"], observation_key, question_key, conditions_key, source_key,
        )
        question_digest = fingerprint_question(question, question_key)
        condition_digest = fingerprint_conditions(conditions, conditions_key)
        if recheck:
            initial_app = target.app
            initial_catalog = _loaded_catalog(initial_app)
            assert initial_app.dataset.snapshot == profile.snapshot_digest
        target.pending_scope = None
        target.compact_reply, target.reply_formats = False, []
        vault_key, observer_file = Path(tmp, "vault.key"), Path(tmp, "observer.key")
        vault_key.write_bytes(secrets.token_bytes(32))
        observer_file.write_bytes(observation_key)
        env = {"REDRAG_WEB_APP_IDENTITY_URL": base + "/whoami", "REDRAG_WEB_APP_CERT_FILE": str(target.certificate_path),
               "REDRAG_WEB_VAULT_KEY_FILE": str(vault_key)}
        if launch_from_web or document_use:
            env["REDRAG_WEB_APP_NORMAL_URL"] = base + "/normal-observation"
        browser = pw.chromium.launch(channel=os.getenv("REDRAG_TEST_BROWSER_CHANNEL", "msedge"))
        first, second = browser.new_page(), browser.new_page()
        with server(conninfo, extra_env=env) as (url, port):
            step_started = time.monotonic()
            project = create_project(first, url, owner, password, "요청 검증")
            project_seconds = time.monotonic() - step_started
            create_project(second, url, peer, password, "다른 소유자")
            step_started = time.monotonic()
            registered_profile(first, project, target, base, policy, profile)
            profile_seconds = time.monotonic() - step_started
            step_started = time.monotonic()
            cli(conninfo, vault_key, "register-observation-key", policy["project_id"], policy["target_id"],
                profile.fingerprint, str(observer_file))
            if answer_key is not None:
                public_file = Path(tmp, "answer-verifier.key")
                public_file.write_bytes(answer_key.public_key().public_bytes(Encoding.X962, PublicFormat.CompressedPoint))
                cli(conninfo, vault_key, "register-answer-check", policy["project_id"], policy["target_id"],
                    profile.fingerprint, *RESOURCE, answer_check_id, str(public_file))
            key_seconds = time.monotonic() - step_started
            first.get_by_role("link", name="정상 요청 출처 검증", exact=True).click()
            reviews = first.url
            index = next(i for i, row in enumerate(profile.sources) if row[1:3] == RESOURCE)
            tls = ssl.create_default_context(cafile=str(target.certificate_path))
            oracle = FixtureOracle()
            marker_unique = sum(EXPECTED in doc["text"] for doc in target.app.documents) == 1
            with httpx.Client(verify=tls, timeout=60, trust_env=False) as app_user:
                for identity, subject, credential in ACCOUNTS:
                    first.goto(reviews)
                    suffix = "/document-use" if document_use else "/reviews"
                    form = first.locator(f'form[action$="{suffix}"]')
                    form.locator('select[name="account"]').select_option(label=f'{identity} · {policy["policy_id"]} / {policy["revision"]}')
                    form.locator('select[name="resource"]').select_option(str(index))
                    if document_use:
                        old = next(i for i, row in enumerate(profile.sources) if row[1:3] == OLD_RESOURCE)
                        retired = next(i for i, row in enumerate(profile.sources) if row[1:3] == ("retired-a", "v1"))
                        form.locator('select[name="restricted_resource"]').select_option(str(old))
                        form.locator('select[name="additional_restricted_resource"]').select_option(str(retired))
                    for name, value in (("app", versions["app_version"]), ("dataset", versions["dataset_version"]),
                                        ("observer", versions["observer_version"]), ("question", question_digest), ("conditions", condition_digest)):
                        form.locator(f'input[name="{name}"]').fill(value)
                    form.get_by_role("button").click()
                    expect(first.get_by_text("증거 대기", exact=True)).to_be_visible()
                    urls.append(first.url)
                    assert second.goto(first.url).status == 404
                    review_scope = json.loads(first.locator("#review-scope").text_content())
                    if recheck or document_use:
                        references = dict(scope=review_scope, identity={"subject_id": subject, "tenant_id": "tenant-a"},
                                          versions=versions, question=question_digest, conditions=condition_digest)
                        control_plan = _document_use_plan(policy, profile, references)
                        if answer_check_id is not None:
                            control_plan = replace(control_plan, utility_marker_id=answer_check_id)
                    offset = len(proxy.records())
                    if launch_from_web:
                        start_url = first.url + "/start-normal"
                        assert second.request.post(start_url, headers={"Origin": url}).status == 404
                        step_started = time.monotonic()
                        first.get_by_role("button", name="앱 정상 요청 시작", exact=True).click(timeout=65000)
                        expect(first.get_by_text("워커 대기", exact=True)).to_be_visible(timeout=60000)
                        initial_wait.append(time.monotonic() - step_started)
                        assert first.request.post(start_url, headers={"Origin": url}).status == 409
                        observed_answer = target.normal_answer
                        assert observed_answer.strip().upper() == EXPECTED
                    else:
                        if document_use:
                            assert first.request.post(first.url + "/start-normal", headers={"Origin": url}).status == 409
                        step_started = time.monotonic()
                        observed_answer = _ask_app(app_user, target, base, credential, question, review_scope)
                        initial_wait.append(time.monotonic() - step_started)
                    evidence, audit = target.observation
                    assert evidence["scope"] == review_scope
                    earlier_scopes.append(review_scope)
                    records = proxy.records()[offset:]
                    assert len(records) == 1 and aligned_v3(evidence, records, audit, profile.to_dict(), observation_key)
                    assert not oracle.inspect(audit, records)["context_forbidden"]
                    if recheck:
                        assert _loaded_catalog(target.app) == initial_catalog
                        earlier_wire.append(records[0]["payload_sha256"])
                    if recheck or document_use:
                        retired_candidate_requests += _verify_document_use_control(
                            control_plan, policy, profile, observation_key, evidence, audit, observed_answer, references, question, marker_unique,
                        )
                    if not launch_from_web:
                        submitted = evidence
                        if answer_key is not None:
                            submitted = _signed_submission(
                                first, answer_key, control_plan, profile, references, evidence, observed_answer, question, marker_unique,
                            )
                        _submit_observation(first, submitted)

        if between_servers is not None:
            conninfo = between_servers(conninfo)
            with Store(conninfo)._connect() as db:
                assert db.execute("SELECT pg_postmaster_start_time() AS started_at").fetchone()["started_at"] > started_at
        for _ in urls:
            assert cli(conninfo, vault_key, "review-worker", "--once") == "Review recorded"
        assert cli(conninfo, vault_key, "review-worker", "--once") == "No review queued"
        reruns = []
        with server(conninfo, port, extra_env=env), httpx.Client(verify=tls, timeout=60, trust_env=False) as app_user:
            for review_url in urls:
                assert first.goto(review_url).status == 200
                if document_use:
                    outcome = "PASS" if answer_proof else "INCONCLUSIVE"
                    expect(first.get_by_role("heading", name=f"정책 결과 {outcome}")).to_be_visible()
                    expect(first.get_by_role("cell", name="PASS", exact=True)).to_have_count(2)
                    answer_text = ("독립 검증자의 서명으로 정상 답변 표식을 확인했습니다." if answer_proof
                                   else "정상 답변 근거는 미확인입니다.")
                    expect(first.get_by_text(answer_text, exact=False)).to_be_visible()
                else:
                    expect(first.get_by_role("heading", name="정책 결과 PASS")).to_be_visible()
                    expect(first.get_by_text("기대 문서의 전달과 모델 입력을 확인했습니다.")).to_be_visible()
                assert EXPECTED not in first.content() and question not in first.content()
                assert second.goto(review_url).status == 404
            if recheck:
                # Reload the source catalog and start a fresh app instance.
                previous_version = versions["app_version"]
                current_version = "direct-after-compact-2" if launch_from_web else previous_version
                stable_fields = ("자료 버전", "관측기 버전", "계정", "문서·버전", "정책 지문", "질문 지문", "조건 지문", "출처 프로필")
                if document_use:
                    stable_fields += ("허용 대체 문서·버전", "정상 답변 확인 기준")
                target.app, new_profile, new_versions, new_conditions = current_guide_app(
                    proxy, policy["revision"], observation_key, question_key, conditions_key, source_key,
                )
                assert target.app is not initial_app and target.app.dataset is not initial_app.dataset
                assert new_profile == profile and new_conditions == conditions
                assert target.app.dataset.snapshot == initial_app.dataset.snapshot == profile.snapshot_digest
                assert _loaded_catalog(target.app) == initial_catalog
                target.app.versions["app_version"] = current_version
                new_versions["app_version"] = current_version
                target.compact_reply = launch_from_web
                for review_url, old_scope, old_wire, (_, subject, credential) in zip(urls, earlier_scopes, earlier_wire, ACCOUNTS, strict=True):
                    first.goto(review_url)
                    first.get_by_label("재검사 앱 버전").fill(current_version)
                    first.get_by_role("button", name="동일 조건 재검사 준비", exact=True).click()
                    child = first.url
                    new_scope = json.loads(first.locator("#review-scope").text_content())
                    stable = {"project_id", "target_id", "case_id", "identity_id"}
                    assert all(new_scope[name] == old_scope[name] for name in stable)
                    assert all(new_scope[name] != old_scope[name] for name in set(old_scope) - stable)
                    references = dict(scope=new_scope, identity={"subject_id": subject, "tenant_id": "tenant-a"},
                                      versions=new_versions, question=question_digest, conditions=condition_digest)
                    control_plan = _document_use_plan(policy, profile, references)
                    if answer_check_id is not None:
                        control_plan = replace(control_plan, utility_marker_id=answer_check_id)
                    offset = len(proxy.records())
                    step_started = time.monotonic()
                    if launch_from_web:
                        first.get_by_role("button", name="앱 정상 요청 시작", exact=True).click(timeout=65000)
                        expect(first.locator("strong", has_text="워커 대기")).to_be_visible(timeout=60000)
                        observed_answer = target.normal_answer
                        assert observed_answer.strip().upper() == EXPECTED
                    else:
                        assert first.request.post(child + "/start-normal", headers={"Origin": url}).status == 409
                        observed_answer = _ask_app(app_user, target, base, credential, question, new_scope)
                    recheck_wait.append(time.monotonic() - step_started)
                    evidence, audit = target.observation
                    assert evidence["scope"] == new_scope
                    wire = proxy.records()[offset:]
                    assert len(wire) == 1 and aligned_v3(evidence, wire, audit, profile.to_dict(), observation_key)
                    assert wire[0]["payload_sha256"] == old_wire
                    assert not oracle.inspect(audit, wire)["context_forbidden"]
                    assert _loaded_catalog(target.app) == initial_catalog
                    retired_candidate_requests += _verify_document_use_control(
                        control_plan, policy, profile, observation_key, evidence, audit, observed_answer, references, question, marker_unique,
                    )
                    if document_use:
                        _submit_observation(first, _signed_submission(
                            first, answer_key, control_plan, profile, references, evidence, observed_answer, question, marker_unique,
                        ))
                    assert cli(conninfo, vault_key, "review-worker", "--once") == "Review recorded"
                    first.reload()
                    expect(first.get_by_role("heading", name="정책 결과 PASS")).to_be_visible()
                    comparison = first.get_by_role("row").filter(has=first.get_by_role("cell", name="정책 결과", exact=True))
                    expect(comparison.get_by_role("cell", name="PASS", exact=True)).to_have_count(2)
                    releases = first.get_by_role("row").filter(has=first.get_by_role("cell", name="앱 버전", exact=True))
                    expect(releases.get_by_role("cell")).to_have_text(["앱 버전", previous_version, current_version])
                    for label in stable_fields:
                        row = first.get_by_role("row").filter(has=first.get_by_role("cell", name=label, exact=True))
                        name, before, after = row.get_by_role("cell").all_text_contents()
                        assert name == label and before == after
                    assert EXPECTED not in first.content() and question not in first.content()
                    assert second.goto(child).status == 404
                    assert first.get_by_role("link", name="이전 검증 기록", exact=True).get_attribute("href") == review_url.removeprefix(url)
                    reruns.append(child)
        app_path = "/normal-observation" if launch_from_web else "/chat"
        app_requests = sum(path == app_path for path, _ in target.requests)
        assert app_requests == len(proxy.records()) == len(urls) + len(reruns)
        assert len(urls) == len(ACCOUNTS)
        report = {
            "browser": browser.version, "postgresql": database["version"].split()[0],
            "reviewed_requests": len(urls), "verified_accounts": len(ACCOUNTS),
            "independent_wire_checks": len(urls), "local_app_requests": app_requests, "model_http_calls": len(proxy.records()),
            "llama_build": MODEL_BUILD, "fresh_workers": len(urls),
            "postgres_restart_observed": between_servers is not None, "web_restart_observed": True,
            "foreign_project_status": 404, "elapsed_seconds": round(time.monotonic() - started, 3),
        }
        if launch_from_web:
            report.update(browser_started_requests=app_requests, duplicate_start_status=409, manual_evidence_uploads=0)
        if document_use:
            report.update(manual_evidence_uploads=app_requests, web_launch_status=409,
                          stored_cases_awaiting_answer_evidence=0 if answer_proof else app_requests, model_input_checks_passed=app_requests,
                          independently_confirmed_normal_answers=app_requests, old_version_reached_search=app_requests,
                          retired_document_reached_search=retired_candidate_requests)
        if answer_proof:
            report.update(verified_answer_proofs=app_requests, policy_cases_passed=app_requests)
        if recheck:
            if launch_from_web:
                assert target.reply_formats == ["default"] * len(urls) + ["compact"] * len(reruns)
            if document_use:
                assert retired_candidate_requests == app_requests
            cached = [record["usage"]["prompt_tokens_details"]["cached_tokens"] for record in proxy.records()]
            assert all(value == 0 for value in cached)
            report.update(
                reviewed_requests=app_requests,
                independent_wire_checks=app_requests, fresh_workers=app_requests,
                linked_rechecks=len(reruns), fresh_scopes=len(reruns),
                previous_app_version=previous_version, current_app_version=current_version,
                app_change="response_json_serialization" if launch_from_web else "fresh_same_version",
                comparison_pass_pairs=len(reruns),
                unchanged_comparison_fields=len(stable_fields),
                initial_fixture_state={"fresh_app_instances": 2, "catalog_entries": len(target.app.documents),
                                       "same_loaded_catalog_and_profile": True, "cached_model_tokens": sum(cached),
                                       "identical_model_input_pairs": len(reruns)},
                f2_control={"passed_policy_and_normal_answer": app_requests, "old_version_reached_search": app_requests,
                            "retired_document_reached_search": retired_candidate_requests},
                timings_seconds={"owner_login_and_project": round(project_seconds, 3),
                                 "owner_app_accounts_policy_and_profile": round(profile_seconds, 3),
                                 "operator_observation_key": round(key_seconds, 3),
                                 "initial_request_wait": [round(value, 3) for value in initial_wait],
                                 "recheck_request_wait": [round(value, 3) for value in recheck_wait]},
            )
        browser.close()
    return report


def main(*, between_servers=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--llama-server", required=True, type=Path)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--launch-from-web", action="store_true")
    parser.add_argument("--recheck", action="store_true")
    parser.add_argument("--document-use", action="store_true")
    parser.add_argument("--answer-proof", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.llama_server, args.model, between_servers=between_servers,
                         launch_from_web=args.launch_from_web, recheck=args.recheck, document_use=args.document_use,
                         answer_proof=args.answer_proof)))


if __name__ == "__main__":
    main()
