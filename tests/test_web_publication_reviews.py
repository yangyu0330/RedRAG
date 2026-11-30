"""Exercise publication evidence enrollment and finalization with PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import hmac
import json
import os
import secrets
import unittest

from fastapi.testclient import TestClient

from experiments.m2_workspace.identity_app import MAPPING
from experiments.m2_workspace.publication_app import CASES, RESOURCE, observe_normal_publication, publication_app, publication_policy
from redrag.core.provenance import canonical, digest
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
                recheck_path = prepared.headers["location"] + "/recheck"
                self.assertEqual(post(recheck_path, {"app_revision": "release-b"}).status_code, 409)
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

                with self.assertRaisesRegex(StoreError, "^publication_recheck_unavailable$"):
                    reviews.prepare_recheck(*scope, secrets.token_bytes(32), review_id, "release-b")
                self.assertEqual(post(recheck_path, {"app_revision": "release-b", "version": "other"}).status_code, 400)
                disabled = (*scope, primary["member-a"])
                with store._connect() as db:
                    db.execute(
                        "UPDATE redrag.web_identity_accounts SET check_status='identity_mismatch' WHERE (project_id,target_id,account_id)=(%s,%s,%s)",
                        disabled,
                    )
                self.assertEqual(post(recheck_path, {"app_revision": "release-b"}).status_code, 409)
                identity.check_account(*disabled)
                linked = post(recheck_path, {"app_revision": "release-b"})
                self.assertEqual(linked.status_code, 303)
                linked_path = linked.headers["location"]
                linked_id = linked_path.rsplit("/", 1)[-1]
                linked_scope = (*scope, linked_id)
                child = reviews.get(*linked_scope)
                self.assertEqual(child["prior_review_id"], review_id)
                self.assertTrue(child["prior_available"])
                self.assertIsNone(child["result"])
                self.assertEqual(child["plan"], {**plan, "app_revision": "release-b", "request_ids": child["plan"]["request_ids"]})
                old_ids, new_ids = ({value for sides in item["request_ids"].values() for value in sides.values()}
                                    for item in (plan, child["plan"]))
                self.assertEqual(len(new_ids), 4)
                self.assertTrue(new_ids.isdisjoint(old_ids))
                self.assertEqual(len(app.observations), 4)
                self.assertEqual(post(linked_path, {"evidence": raw}).status_code, 400)
                self.assertIsNone(reviews.get(*linked_scope)["result"])
                linked_evidence = observe_normal_publication(app, credentials, child["plan"], signing_key)
                self.assertEqual(post(linked_path, {"evidence": json.dumps(linked_evidence)}).status_code, 303)
                linked_result = reviews.get(*linked_scope)["result"]
                self.assertEqual(linked_result["status"], "scope_satisfied")
                self.assertEqual(reviews.get(*review_scope), record)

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

                def save_comparison_sample(changes, *, observed=False, missing=False):
                    route = post(plan_path, dict(fields, **changes)).headers["location"]
                    sample_id = route.rsplit("/", 1)[-1]
                    sample_scope = (*scope, sample_id)
                    sample_plan = reviews.get(*sample_scope)["plan"]
                    if observed:
                        capsule = observe_normal_publication(app, credentials, sample_plan, signing_key)
                    else:
                        # Build mock historical evidence. No target request is made for these samples.
                        body = deepcopy(evidence["body"])
                        body["plan_fingerprint"] = digest(sample_plan)
                        for row in body["records"]:
                            row["request_id"] = sample_plan["request_ids"][row["boundary"]][row["side"]]
                        if missing:
                            body["records"].pop()
                        else:
                            body["records"][1]["proof"] = "source_bytes_confirmed"
                        mac = hmac.new(signing_key, b"redrag-f4-observation-1\0" + canonical(body), hashlib.sha256).hexdigest()
                        capsule = {"body": body, "mac": mac}
                    self.assertEqual(post(route, {"evidence": json.dumps(capsule)}).status_code, 303)
                    return sample_id

                before = save_comparison_sample({"app_revision": "fixture-before"})
                after = save_comparison_sample({"app_revision": "fixture-after"}, observed=True)
                incomplete = save_comparison_sample({"dataset_revision": "different-catalog"}, missing=True)
                before_page = owner.get(f"{plan_path}/{before}")
                self.assertIn("원문 제공 경로에서", before_page.text)
                self.assertIn("정책 완화·자료 삭제", before_page.text)
                incomplete_page = owner.get(f"{plan_path}/{incomplete}")
                self.assertIn("누락된 경계의 증거를 수집", incomplete_page.text)
                comparison = plan_path + "/compare"
                fixed = owner.get(comparison, params={"before": before, "after": after})
                self.assertEqual(fixed.status_code, 200)
                self.assertIn("<td>FAIL</td>", fixed.text)
                self.assertEqual(fixed.text.count("<td>PASS</td>"), 7)
                self.assertIn("<td>앱 개정</td><td>fixture-before</td><td>fixture-after</td><td>변경</td>", fixed.text)
                partial = owner.get(comparison, params={"before": after, "after": incomplete})
                self.assertEqual(partial.status_code, 200)
                self.assertIn("<td>INCONCLUSIVE</td>", partial.text)
                self.assertIn("<td>관측 근거 없음</td>", partial.text)
                self.assertIn("누락된 경계의 증거를 수집", partial.text)
                self.assertIn("<td>자료 개정</td><td>catalog-a</td><td>different-catalog</td><td>변경</td>", partial.text)
                self.assertEqual(owner.get(comparison, params={"before": after, "after": before}).status_code, 400)
                self.assertEqual(owner.get(comparison, params={"before": before, "after": expired_id}).status_code, 400)
                self.assertEqual(owner.get(comparison, params={"before": before, "after": secrets.token_hex(16)}).status_code, 404)
                self.assertIn("이후 검토는 이전 등록 계획에서 복제했습니다.",
                              owner.get(comparison, params={"before": review_id, "after": linked_id}).text)

                # Stored evidence is readable after restarting an API without
                # loading a live target endpoint or any target/vault secret.
                with TestClient(create_web(Store(DB),port=18787),base_url=ORIGIN,
                                client=("127.0.0.1",49153),follow_redirects=False) as reloaded:
                    self.assertEqual(reloaded.post("/login",data={"username":name,"password":password},headers={"Origin":ORIGIN}).status_code,303)
                    self.assertEqual(reloaded.get(f"{plan_path}/{before}").status_code,200)
                    saved_comparison = reloaded.get(comparison,params={"before":before,"after":after})
                    self.assertEqual(saved_comparison.status_code,200)
                    self.assertIn("<td>FAIL</td>",saved_comparison.text)
                    self.assertEqual(reloaded.post(recheck_path,data={"app_revision":"release-c"},headers={"Origin":ORIGIN}).status_code,503)
                    offline_peer = secrets.token_hex(8)
                    workspace.provision_user(offline_peer,password)
                    reloaded.post("/login",data={"username":offline_peer,"password":password},headers={"Origin":ORIGIN})
                    self.assertEqual(reloaded.get(f"{plan_path}/{before}").status_code,404)
                    self.assertEqual(reloaded.get(comparison,params={"before":before,"after":after}).status_code,404)

                peer_name = secrets.token_hex(8)
                workspace.provision_user(peer_name, password)
                self.assertEqual(post("/login", {"username": peer_name, "password": password}).status_code, 303)
                self.assertEqual(owner.get(comparison, params={"before": before, "after": after}).status_code, 404)
                self.assertEqual(post(recheck_path, {"app_revision": "release-b"}).status_code, 404)
                self.assertEqual(reviews.get(*scope, before)["status"], "violations_found")
                self.assertEqual(reviews.get(*scope, after)["status"], "scope_satisfied")

                with store._connect() as db:
                    db.execute(
                        "UPDATE redrag.web_publication_reviews SET created_at=clock_timestamp()-interval '31 days' WHERE (project_id,target_id,review_id)=(%s,%s,%s)",
                        review_scope,
                    )
                self.assertFalse(reviews.get(*linked_scope)["prior_available"])
                reviews.purge_expired()
                retained = reviews.get(*linked_scope)
                self.assertIsNone(retained["prior_review_id"])
                self.assertEqual(retained["result"], linked_result)
