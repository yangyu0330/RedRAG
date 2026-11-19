"""Observation enrollment through the web router and disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import secrets
import unittest

from fastapi.testclient import TestClient

from experiments.m2_workspace.identity_app import MAPPING, identity_app
from experiments.m2_workspace.saved_runs import FIXTURES
from redrag.core.provenance import ObservationProfile
from redrag.service.secrets import SecretVault
from redrag.service.store import Store
from redrag.service.web import create_web
from redrag.service.web_identity import LocalIdentityEndpoint, WebIdentity
from redrag.service.web_observations import WebObservations
from redrag.service.web_store import WebStore


DB = os.environ.get("REDRAG_TEST_DATABASE_URL")
ORIGIN = "http://127.0.0.1:18789"


@unittest.skipUnless(DB, "Set REDRAG_TEST_DATABASE_URL to an isolated disposable PostgreSQL database")
class WebObservationPostgresTests(unittest.TestCase):
    def test_profiles_are_immutable_and_scoped_to_app_and_policy(self):
        store = Store(DB)
        store.migrate()
        projects = WebStore(store)
        alice, bob, password = secrets.token_hex(8), secrets.token_hex(8), secrets.token_urlsafe(20)
        for username in (alice, bob):
            projects.provision_user(username, password)

        def post(client, path, data):
            return client.post(path, headers={"Origin": ORIGIN}, data=data)

        def client(db, *, identity=None):
            return TestClient(create_web(db, port=18789, identity=identity), base_url=ORIGIN,
                              client=("127.0.0.1", 49019), follow_redirects=False)

        with identity_app() as (app, base):
            vault = SecretVault(store, {"local-1": secrets.token_bytes(32)}, current_revision="local-1")
            identity = WebIdentity(store, vault, LocalIdentityEndpoint(base + "/whoami", app.certificate))
            with client(store, identity=identity) as owner, client(store, identity=identity) as peer:
                for browser, username in ((owner, alice), (peer, bob)):
                    self.assertEqual(post(browser, "/login", {"username": username, "password": password}).status_code, 303)
                project_path = post(owner, "/projects", {"name": "등록 프로젝트"}).headers["location"]
                other_path = post(peer, "/projects", {"name": "다른 프로젝트"}).headers["location"]
                registration = {"target_id": "app-a", "query_url": base + "/chat", "identity_url": base + "/whoami",
                                "mapping": json.dumps(MAPPING)}
                for browser, path in ((owner, project_path), (peer, other_path)):
                    self.assertEqual(post(browser, path + "/connections", registration).status_code, 303)

                scope = project_path + "/connections/app-a/observations"
                self.assertIn("독립 정책</a>을 먼저 등록", owner.get(scope).text)
                policy = json.loads((FIXTURES / "policy.json").read_text(encoding="utf-8"))
                project_id = project_path.rsplit("/", 1)[1]
                policy.update(project_id=project_id, target_id="app-a")
                for revision in ("current", "new-policy"):
                    response = post(owner, project_path + "/review-policies", {"record": json.dumps(dict(policy, revision=revision))})
                    self.assertEqual(response.status_code, 303)
                self.assertEqual(post(owner, project_path + "/connections", dict(registration, target_id="app-b")).status_code, 303)

                profile = ObservationProfile("local-source", "source-key", "epoch-1", "local-json",
                                             "a" * 64, "b" * 64, (("0", "shared:guide", "v1", "guide-1"),))
                raw = profile.to_dict()
                fields = {"policy": f"{policy['policy_id']}/current", "profile": json.dumps(raw)}
                self.assertEqual(post(peer, scope, fields).status_code, 404)
                self.assertEqual(post(owner, scope.replace("app-a/observations", "app-b/observations"), fields).status_code, 404)
                bad_version = dict(raw, sources=[["0", "shared:guide", "v9", "guide-1"]])
                source_error = post(owner, scope, dict(fields, profile=json.dumps(bad_version)))
                self.assertEqual(source_error.status_code, 400)
                self.assertIn("독립 정책에 등록된 문서와 버전", source_error.text)
                self.assertEqual(post(owner, scope, dict(fields, profile=json.dumps(dict(raw, secret="extra")))).status_code, 400)
                cookie = owner.cookies.get("redrag_session")
                forbidden = post(owner, scope, dict(fields, profile=json.dumps(dict(raw, namespace=cookie))))
                self.assertEqual(forbidden.status_code, 400)
                self.assertNotIn(cookie, forbidden.text)
                duplicate = fields["profile"].replace('"epoch":', '"epoch":"another", "epoch":')
                self.assertEqual(post(owner, scope, dict(fields, profile=duplicate)).status_code, 400)

                with ThreadPoolExecutor(max_workers=2) as pool:
                    replies = list(pool.map(lambda _: post(owner, scope, fields), range(2)))
                detail = f"{scope}/{profile.fingerprint}"
                self.assertEqual([(response.status_code, response.headers.get("location")) for response in replies],
                                 [(303, detail)] * 2)
                changed = json.dumps(dict(raw, transport_digest="c" * 64))
                self.assertEqual(post(owner, scope, dict(fields, profile=changed)).status_code, 409)
                linked = post(owner, scope, dict(fields, policy=f"{policy['policy_id']}/new-policy"))
                self.assertEqual(linked.headers.get("location"), detail)
                next_epoch = json.dumps(dict(raw, epoch="epoch-2", transport_digest="c" * 64))
                new = post(owner, scope, dict(fields, profile=next_epoch))
                self.assertEqual(new.status_code, 303)
                self.assertNotEqual(new.headers["location"], detail)
                self.assertEqual(peer.get(detail).status_code, 404)
                self.assertEqual(peer.get(detail.replace(project_path, other_path)).status_code, 404)
                self.assertEqual(owner.get(detail.replace("app-a/observations", "app-b/observations")).status_code, 404)

                restarted = Store(DB)
                row = WebObservations(restarted).get(project_id, "app-a", profile.fingerprint)
                self.assertEqual(ObservationProfile.from_dict(row["profile"]), profile)
                self.assertEqual({policy["revision"] for policy in row["policies"]}, {"current", "new-policy"})
                with client(restarted) as reopened:
                    reopened.cookies.set("redrag_session", cookie)
                    self.assertIn("출처 설정 등록됨 · 실행 증거 미확인", reopened.get(detail).text)
                    self.assertIn("new-policy", reopened.get(detail).text)
                self.assertEqual(app.requests, [])
