"""Project-scoped identity enrollment using the real loopback HTTP transport."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import secrets
import time
from threading import Event
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from experiments.m2_workspace.identity_app import MAPPING, identity_app
from experiments.m2_workspace.saved_runs import FIXTURES
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, StoreError
from redrag.service.web import create_web
from redrag.service.web_identity import LocalIdentityEndpoint, WebIdentity
from redrag.service.web_store import WebStore
from redrag.connector.transport import ConnectorError


DB = os.environ.get("REDRAG_TEST_DATABASE_URL")
ORIGIN = "http://127.0.0.1:18787"


class LocalIdentityTransportTests(unittest.TestCase):
    def test_observation_headers_cannot_override_auth_host_or_inject_lines(self):
        with identity_app() as (server,root):
            endpoint = LocalIdentityEndpoint(root+"/whoami",server.certificate)
            for headers in ({"Authorization":"Bearer other"},{"Host":"example.com"},{"X-RedRAG-Request-Id":"value\r\nHost: example.com"},
                            {"X-RedRAG-Request-Id":"x"*4097},{"X-RedRAG-Request-Id":None}):
                with self.subTest(headers=list(headers)),self.assertRaises(ConnectorError):
                    endpoint._request("GET","/whoami",time.monotonic()+2,credential="fixture-a-token",limit=4096,observation_headers=headers)
            self.assertEqual(server.requests,[])

    def test_endpoint_certificate_and_authentication_precede_credentials(self):
        with identity_app() as (server, root), identity_app() as (other, _):
            endpoint = LocalIdentityEndpoint(root + "/whoami", server.certificate)
            endpoint.validate(root + "/chat", root + "/whoami")
            for destination in ("https://127.0.0.1:1/chat", "https://localhost:1/chat", root + "/chat?token=data", root.replace("https:", "http:") + "/chat"):
                with self.subTest(destination=destination), self.assertRaises(StoreError):
                    endpoint.validate(destination, root + "/whoami")
            with self.assertRaises(StoreError):
                endpoint.validate(root + "/chat", root + "/different")
            untrusted = LocalIdentityEndpoint(root + "/whoami", other.certificate)
            self.assertEqual(untrusted.check("fixture-a-token", None, ("subject-a", "tenant-a")), "control_unverified")
            self.assertEqual(server.requests, [])
            server.public_identity = True
            self.assertEqual(endpoint.check("fixture-a-token", None, ("subject-a", "tenant-a")), "authentication_unverified")
            self.assertEqual(server.requests, [("/whoami", False)])


@unittest.skipUnless(DB, "Set REDRAG_TEST_DATABASE_URL to an isolated disposable PostgreSQL database")
class LocalIdentityPostgresTests(unittest.TestCase):
    def test_enrollment_authentication_and_scope_survive_web_restart(self):
        with identity_app() as (target, base), identity_app() as (other, _):
            key = secrets.token_bytes(32)
            store = Store(DB)
            store.migrate()
            workspace = WebStore(store)
            alice, bob, password = secrets.token_hex(8), secrets.token_hex(8), secrets.token_urlsafe(20)
            workspace.provision_user(alice, password)
            workspace.provision_user(bob, password)

            def identity(active_store, certificate=target.certificate):
                vault = SecretVault(active_store, {"local-1": key}, current_revision="local-1")
                return WebIdentity(active_store, vault, LocalIdentityEndpoint(base + "/whoami", certificate))

            def web(active_store, certificate=target.certificate):
                return TestClient(create_web(active_store, port=18787, identity=identity(active_store, certificate)), base_url=ORIGIN, client=("127.0.0.1", 49152), follow_redirects=False)

            def post(client, path, data):
                return client.post(path, headers={"Origin": ORIGIN}, data=data)

            with web(store) as owner, web(store) as peer:
                for client, user in ((owner, alice), (peer, bob)):
                    self.assertEqual(post(client, "/login", {"username": user, "password": password}).status_code, 303)
                project_path = post(owner, "/projects", {"name": "정상 앱"}).headers["location"]
                other_path = post(peer, "/projects", {"name": "다른 프로젝트"}).headers["location"]
                project = project_path.rsplit("/", 1)[1]
                registration = {"target_id": "local-app", "query_url": base + "/chat", "identity_url": base + "/whoami", "mapping": json.dumps(MAPPING)}
                route = f"{project_path}/connections"
                self.assertEqual(post(peer, route, registration).status_code, 404)
                self.assertEqual(post(owner, route, dict(registration, identity_url=base + "/chat")).status_code, 400)
                registered = post(owner, route, registration)
                self.assertEqual(registered.status_code, 303)
                app_path = registered.headers["location"]
                self.assertEqual(post(peer, f"{other_path}/connections", registration).status_code, 303)
                self.assertEqual(peer.get(app_path).status_code, 404)

                policy = json.loads((FIXTURES / "policy.json").read_text(encoding="utf-8"))
                policy.update(project_id=project, target_id="local-app")
                self.assertEqual(post(owner, f"{project_path}/review-policies", {"record": json.dumps(policy)}).status_code, 303)
                credentials = {"member-a": "fixture-a-token", "manager-a": "fixture-manager-token", "member-b": "fixture-a-token"}
                for identity_id, credential in credentials.items():
                    fields = {"policy_id": policy["policy_id"], "policy_revision": policy["revision"],
                              "identity_id": identity_id, "credential": credential}
                    self.assertEqual(post(peer, app_path + "/accounts", fields).status_code, 404)
                    self.assertEqual(post(owner, app_path + "/accounts", fields).status_code, 303)
                self.assertEqual(post(owner, app_path + "/accounts", fields).status_code, 409)
                self.assertEqual(target.requests, [])

                page = owner.get(app_path).text
                actions = re.findall(r'action="([^"]+/check)"', page)
                self.assertEqual(len(actions), 3)
                for action in actions:
                    self.assertEqual(post(peer, action, {}).status_code, 404)
                    self.assertEqual(post(owner, action, {}).status_code, 303)
                self.assertEqual(target.requests, [("/whoami", False), ("/whoami", True)] * 3)
                checked_page = owner.get(app_path).text
                self.assertEqual(checked_page.count("등록 신분과 일치"), 2)
                self.assertEqual(checked_page.count("등록 신분과 불일치"), 1)
                session = owner.cookies["redrag_session"]

            with web(Store(DB)) as restarted:
                restarted.cookies.set("redrag_session", session)
                document = restarted.get(app_path).text
                self.assertEqual(document.count("등록 신분과 일치"), 2)
                for credential in credentials.values():
                    self.assertNotIn(credential, document)
                self.assertEqual(post(restarted, actions[0], {}).status_code, 303)
                self.assertEqual(target.requests[-2:], [("/whoami", False), ("/whoami", True)])

            with web(Store(DB), other.certificate) as changed_approval:
                changed_approval.cookies.set("redrag_session", session)
                request_count = len(target.requests)
                self.assertEqual(post(changed_approval, actions[0], {}).status_code, 303)
                self.assertIn("승인된 앱 설정이 변경됨", changed_approval.get(app_path).text)
                self.assertEqual(len(target.requests), request_count)

            service = identity(store)
            account = actions[0].split("/")[-2]
            started, release = Event(), Event()

            def delayed_check(*_args):
                if not started.is_set():
                    started.set()
                    if not release.wait(5):
                        raise RuntimeError("identity test did not release")
                    return "identity_mismatch"
                return "verified"

            with patch.object(service._endpoint, "check", side_effect=delayed_check), ThreadPoolExecutor(max_workers=2) as workers:
                older = workers.submit(service.check_account, project, "local-app", account)
                try:
                    self.assertTrue(started.wait(5))
                    workers.submit(service.check_account, project, "local-app", account).result(timeout=5)
                finally:
                    release.set()
                older.result(timeout=5)
            saved = service.target(project, "local-app")["accounts"]
            self.assertEqual(next(row for row in saved if row["account_id"] == account)["check_status"], "verified")

            with store._connect() as db:
                rows = db.execute("SELECT ciphertext FROM redrag.vault_entries WHERE (project_id,target_id)=(%s,%s)", (project, "local-app")).fetchall()
                self.assertEqual(len(rows), 3)
                self.assertTrue(all(token.encode("ascii") not in row["ciphertext"] for row in rows for token in credentials.values()))
                bound = db.execute("SELECT target_config_hash FROM redrag.targets WHERE (project_id,target_id)=(%s,%s)", (project, "local-app")).fetchone()
                self.assertIsNone(bound["target_config_hash"])
