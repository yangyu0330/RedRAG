"""Check the browser review, durable queue, and verified source requirements."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
import secrets
import unittest

from fastapi.testclient import TestClient

from experiments.m2_workspace.identity_app import MAPPING, identity_app
from experiments.m2_workspace.saved_runs import FIXTURES
from redrag.core.evidence import VERSION_KEYS
from redrag.core.provenance import REVISION, ObservationProfile, digest, sign_record
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, StoreError
from redrag.service.web import create_web
from redrag.service.web_archive import ArchiveStore
from redrag.service.web_identity import LocalIdentityEndpoint, WebIdentity
from redrag.service.web_observations import WebObservations
from redrag.service.web_source_reviews import WebSourceReviews
from redrag.service.web_store import WebStore


DB = os.environ.get("REDRAG_TEST_DATABASE_URL")
ORIGIN = "http://127.0.0.1:18791"


def signed_fixture(scope, plan, key, *, include_source: bool = True):
    """Small synthetic contract example with only an ordinary allowed source."""
    common = {
        "revision": REVISION, "profile": plan["observation_profile"], "scope": scope,
        "versions": dict(zip(VERSION_KEYS, plan["versions"])),
        "identity": {"subject_id": "subject-a", "tenant_id": "tenant-a"},
        "question": plan["question_fingerprint"], "conditions": plan["conditions_fingerprint"],
    }
    context_doc = dict(source="0", source_range=[0, 10], input_range=None, fingerprint=None, transform="exact")
    sent_doc = dict(context_doc, input_range=[0, 20, 30], fingerprint="a" * 64)
    receipts = [
        sign_record(dict(common, seq=1, kind="context_read", call_id=None, outcome="observed", request=None,
                         documents=[context_doc] if include_source else [], complete=True), key),
        sign_record(dict(common, seq=2, kind="model_use", call_id="call-1", outcome="response", request="b" * 64,
                         documents=[sent_doc] if include_source else [], complete=True), key),
    ]
    closure = sign_record(dict(common, seq=3, kind="closure", inventory=[digest(record) for record in receipts],
                               calls=["call-1"], completed=True, flushed=True), key)
    return {"schema_version": "3.0", "scope": scope, "receipts": receipts, "closure": closure, "rejected": 0}


@unittest.skipUnless(DB, "Set REDRAG_TEST_DATABASE_URL to an isolated disposable PostgreSQL database")
class WebSourceReviewTests(unittest.TestCase):
    def test_review_requires_verified_scope_key_and_observed_allowed_source(self):
        store = Store(DB)
        store.migrate()
        projects = WebStore(store)
        login, other_login, password = secrets.token_hex(8), secrets.token_hex(8), secrets.token_urlsafe(24)
        for name in (login, other_login):
            projects.provision_user(name, password)
        master, key = secrets.token_bytes(32), secrets.token_bytes(32)
        profile = ObservationProfile("fixture-observer", "fixture-key", "e1", "fixtures", "1" * 64, "2" * 64,
                                     (("0", "shared:guide", "v1", "chunk-1"), ("1", "private:salary", "v1", "chunk-2")))

        def post(client, path, fields):
            return client.post(path, data=fields, headers={"Origin": ORIGIN})

        def browser(app):
            return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49133), follow_redirects=False)

        with identity_app() as (target, base):
            vault = SecretVault(store, {"local-1": master}, current_revision="local-1")
            identity = WebIdentity(store, vault, LocalIdentityEndpoint(base + "/whoami", target.certificate))
            app = create_web(store, port=18791, identity=identity)
            with browser(app) as owner, browser(app) as peer:
                for client, name in ((owner, login), (peer, other_login)):
                    self.assertEqual(post(client, "/login", {"username": name, "password": password}).status_code, 303)
                project = post(owner, "/projects", {"name": "검증용"}).headers["location"]
                other = post(peer, "/projects", {"name": "다른 소유자"}).headers["location"]
                project_id = project.rsplit("/", 1)[-1]
                identity.register_target(project_id, "sample-app", base + "/chat", base + "/whoami", json.dumps(MAPPING))
                policy = json.loads((FIXTURES / "policy.json").read_text(encoding="utf-8"))
                policy.update(project_id=project_id, target_id="sample-app")
                ArchiveStore(store).import_policy(project_id, json.dumps(policy))
                identity.register_account(project_id, "sample-app", policy["policy_id"], policy["revision"], "member-a", "fixture-a-token")
                observation = WebObservations(store).register(project_id, "sample-app", f'{policy["policy_id"]}/{policy["revision"]}',
                                                              json.dumps(profile.to_dict()))
                root = f"{project}/connections/sample-app/observations/{observation}/reviews"
                queue = WebSourceReviews(store)
                account = identity.target(project_id, "sample-app")["accounts"][0]["account_id"]
                fields = {"account": account, "resource": "0", "app": "app-1", "dataset": "data-1", "observer": "observer-1",
                          "question": "c" * 64, "conditions": "d" * 64}
                self.assertEqual(post(owner, root, fields).status_code, 404)
                identity.check_account(project_id, "sample-app", account)
                self.assertEqual(post(owner, root, fields).status_code, 409)
                queue.register_key(vault, project_id, "sample-app", observation, key)
                self.assertEqual(post(owner, root, dict(fields, resource="1")).status_code, 400)
                self.assertEqual(post(peer, root, fields).status_code, 404)

                def start():
                    response = post(owner, root, fields)
                    self.assertEqual(response.status_code, 303)
                    url = response.headers["location"]
                    saved = queue.get(project_id, "sample-app", observation, url.rsplit("/", 1)[-1])
                    return url, saved

                url, saved = start()
                self.assertEqual(peer.get(url).status_code, 404)
                self.assertEqual(peer.get(url.replace(project, other, 1)).status_code, 404)
                good = signed_fixture(saved["scope"], saved["plan"], key)
                wrong = deepcopy(good)
                wrong["scope"]["observation_nonce"] = "different-nonce"
                self.assertEqual(post(owner, url, {"evidence": json.dumps(wrong)}).status_code, 400)
                self.assertEqual(post(peer, url, {"evidence": json.dumps(good)}).status_code, 404)
                self.assertEqual(post(owner, url, {"evidence": json.dumps(good)}).status_code, 303)
                self.assertEqual(post(owner, url, {"evidence": json.dumps(good)}).status_code, 409)
                self.assertIn("워커 대기", owner.get(url).text)

                fresh = Store(DB)
                fresh_vault = SecretVault(fresh, {"local-1": master}, current_revision="local-1")
                worker = WebSourceReviews(fresh)
                wrong_vault = SecretVault(fresh, {"local-1": secrets.token_bytes(32)}, current_revision="local-1")
                with self.assertRaisesRegex(StoreError, "key_unavailable"):
                    worker.verify_next(wrong_vault)
                self.assertIn("워커 대기", owner.get(url).text)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    self.assertCountEqual(pool.map(lambda _: worker.verify_next(fresh_vault), range(2)), (True, False))
                result = owner.get(url).text
                self.assertIn("정책 결과 PASS", result)
                self.assertIn("shared:guide", result)
                self.assertNotIn("fixture-a-token", result)
                for report_key, include, problem in (
                    (secrets.token_bytes(32), True, "receipt_authentication_failed"),
                    (key, False, "기대 문서의 전달 또는 모델 입력 근거가 부족합니다."),
                ):
                    url, saved = start()
                    report = signed_fixture(saved["scope"], saved["plan"], report_key, include_source=include)
                    self.assertEqual(post(owner, url, {"evidence": json.dumps(report)}).status_code, 303)
                    self.assertTrue(worker.verify_next(fresh_vault))
                    result = owner.get(url).text
                    self.assertIn("정책 결과 INCONCLUSIVE", result)
                    self.assertIn(problem, result)
                self.assertTrue(all(path == "/whoami" for path, _ in target.requests))
