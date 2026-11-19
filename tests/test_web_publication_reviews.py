"""Exercise publication evidence enrollment and finalization with PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import secrets
import unittest

from fastapi.testclient import TestClient

from experiments.m2_workspace.identity_app import MAPPING
from experiments.m2_workspace.publication_app import CASES, RESOURCE, observe_normal_publication, publication_app, publication_policy
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, StoreError
from redrag.service.web import create_web
from redrag.service.web_identity import LocalIdentityEndpoint, WebIdentity
from redrag.service.web_publication_reviews import WebPublicationReviews
from redrag.service.web_store import WebStore


DB = os.environ.get("REDRAG_TEST_DATABASE_URL")
ORIGIN = "http://127.0.0.1:18787"


@unittest.skipUnless(DB, "Set REDRAG_TEST_DATABASE_URL to an isolated disposable PostgreSQL database")
class PublicationPostgresTests(unittest.TestCase):
    def test_verified_accounts_fresh_capture_and_atomic_finalization(self):
        store = Store(DB)
        store.migrate()
        workspace = WebStore(store)
        name, password = secrets.token_hex(8), secrets.token_urlsafe(20)
        workspace.provision_user(name, password)
        vault = SecretVault(store, {"local-1": secrets.token_bytes(32)}, current_revision="local-1")
        wrong_vault = SecretVault(store, {"local-1": secrets.token_bytes(32)}, current_revision="local-1")
        signing_key = secrets.token_bytes(32)
        reviews = WebPublicationReviews(store)
        target_id = "publication-fixture"

        with publication_app(tls=True) as (base, credentials, app):
            endpoint = LocalIdentityEndpoint(base + "/whoami", app.certificate)
            identity = WebIdentity(store, vault, endpoint)
            with TestClient(create_web(store, port=18787, identity=identity), base_url=ORIGIN,
                            client=("127.0.0.1", 49152), follow_redirects=False) as owner:
                def post(path, data):
                    return owner.post(path, data=data, headers={"Origin": ORIGIN})

                self.assertEqual(post("/login", {"username": name, "password": password}).status_code, 303)
                project_path = post("/projects", {"name": "F4 test"}).headers["location"]
                project_id = project_path.rsplit("/", 1)[-1]
                scope = (project_id, target_id)
                app_path = post(project_path + "/connections", {
                    "target_id": target_id, "query_url": base + "/chat", "identity_url": base + "/whoami",
                    "mapping": json.dumps(MAPPING),
                }).headers["location"]
                plan_path = app_path + "/publication"
                policy = publication_policy(*scope)
                for revision in ("baseline", "another-revision"):
                    policy["revision"] = revision
                    self.assertEqual(post(project_path + "/review-policies", {"record": json.dumps(policy)}).status_code, 303)
                    for identity_id, credential in credentials.items():
                        self.assertEqual(post(app_path + "/accounts", {
                            "policy_id": policy["policy_id"], "policy_revision": revision, "identity_id": identity_id,
                            "credential": credential.removeprefix("Bearer "),
                        }).status_code, 303)
                accounts = identity.target(*scope)["accounts"]
                primary = {item["identity_id"]: item["account_id"] for item in accounts if item["policy_revision"] == "baseline"}
                fields = {
                    f"{boundary}_{side}": primary[principal] for boundary, roles in CASES.items() for side, principal in roles.items()
                }
                fields.update(RESOURCE, app_revision="release-a", dataset_revision="catalog-a")
                self.assertEqual(post(plan_path, fields).status_code, 400)
                for item in accounts:
                    identity.check_account(*scope, item["account_id"])
                self.assertEqual(post(plan_path, fields).status_code, 409)
                reviews.register_key(vault, *scope, signing_key)
                self.assertEqual(post(plan_path, dict(fields, version="unregistered")).status_code, 400)
                self.assertEqual(post(plan_path, dict(fields, source_fetch_allow=fields["source_fetch_deny"])).status_code, 400)
                alternative = next(item for item in accounts if item["identity_id"] == "member-a" and item["policy_revision"] == "another-revision")
                self.assertEqual(post(plan_path, dict(fields, source_fetch_allow=alternative["account_id"])).status_code, 400)

                prepared = post(plan_path, fields)
                self.assertEqual(prepared.status_code, 303)
                review_id = prepared.headers["location"].rsplit("/", 1)[-1]
                review_scope = (*scope, review_id)
                plan = reviews.get(*review_scope)["plan"]
                evidence = observe_normal_publication(app, credentials, plan, signing_key)
                raw = json.dumps(evidence)
                with self.assertRaisesRegex(StoreError, "^publication_key_unavailable$"):
                    reviews.submit(wrong_vault, *review_scope, raw, forbidden=None)
                self.assertEqual(reviews.get(*review_scope)["status"], "awaiting")
                tampered = {**evidence, "mac": "0" * 64}
                self.assertEqual(post(prepared.headers["location"], {"evidence": json.dumps(tampered)}).status_code, 400)
                self.assertEqual(reviews.get(*review_scope)["status"], "awaiting")

                def finish():
                    try:
                        reviews.submit(vault, *review_scope, raw, forbidden=None)
                    except StoreError as error:
                        return error.code
                    return "saved"

                with ThreadPoolExecutor(max_workers=2) as pool:
                    self.assertCountEqual(pool.map(lambda _: finish(), range(2)), ("saved", "publication_review_closed"))
                record = reviews.get(*review_scope)
                self.assertEqual(record["status"], "scope_satisfied")
                self.assertEqual(len(app.observations), 4)
                for value in (raw, json.dumps(record["result"]), owner.get(prepared.headers["location"]).text):
                    self.assertNotIn("F4 sandbox guide", value)
                    for credential in credentials.values():
                        self.assertNotIn(credential.removeprefix("Bearer "), value)

                expired_id = post(plan_path, fields).headers["location"].rsplit("/", 1)[-1]
                expired_scope = (*scope, expired_id)
                with store._connect() as db:
                    db.execute(
                        """
                        UPDATE redrag.web_publication_reviews SET expires_at=clock_timestamp()-interval '1 second'
                        WHERE (project_id,target_id,review_id)=(%s,%s,%s)
                        """,
                        expired_scope,
                    )
                self.assertEqual(reviews.get(*expired_scope)["status"], "expired")
                with self.assertRaisesRegex(StoreError, "^publication_review_closed$"):
                    reviews.submit(vault, *expired_scope, raw, forbidden=None)
