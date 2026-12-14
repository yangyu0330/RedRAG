"""Check the browser review, durable queue, and verified source requirements."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
import secrets
from threading import Event
import unittest
import psycopg

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

from experiments.m2_workspace.identity_app import IdentityHandler, MAPPING, identity_app
from experiments.m2_workspace.saved_runs import FIXTURES
from experiments.m2_workspace.source_review_fixture import signed_answer_proof, signed_fixture
from redrag.core.provenance import ObservationProfile
from redrag.core.source_comparison import capture_start
from redrag.service.reports import Reports
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, StoreError, decode_case_plan
from redrag.service.web import create_web
from redrag.service.web_archive import ArchiveStore
from redrag.service.web_identity import LocalIdentityEndpoint, WebIdentity
from redrag.service.web_observations import WebObservations
from redrag.service.web_source_reviews import WebSourceReviews
from redrag.service.web_store import WebStore


DB = os.environ.get("REDRAG_TEST_DATABASE_URL")
ORIGIN = "http://127.0.0.1:18791"


class NormalObservationApp(IdentityHandler):
    def do_POST(self):
        self.server.requests.append((self.path, self.headers.get("Authorization") is not None))
        _, account = self._account()
        if self.path != "/normal-observation" or account is None:
            self._send(401, {})
            return
        size = int(self.headers["Content-Length"])
        payload = json.loads(self.rfile.read(size))
        self.server.payloads.append(payload)
        self.server.entered.set()
        if not self.server.release.wait(10):
            self._send(500, {})
            return
        if self.server.mode == "redirect":
            self.send_response(307)
            self.send_header("Location", "/other-path")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        evidence = signed_fixture(payload["scope"], self.server.plan, self.server.key)
        if self.server.mode == "invalid":
            evidence["unexpected_field"] = self.headers["Authorization"]
        self._send(200, evidence)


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
                                     (("0", "shared:guide", "v1", "chunk-1"), ("1", "private:salary", "v1", "chunk-2"),
                                      ("2", "shared:retired", "v1", "chunk-3")))

        def post(client, path, fields):
            return client.post(path, data=fields, headers={"Origin": ORIGIN})

        def browser(app):
            return TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49133), follow_redirects=False)

        with identity_app(NormalObservationApp) as (target, base):
            vault = SecretVault(store, {"local-1": master}, current_revision="local-1")
            identity = WebIdentity(store, vault, LocalIdentityEndpoint(base + "/whoami", target.certificate, normal_url=base + "/normal-observation"))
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
                self.assertEqual(post(owner, url + "/recheck", {"app": "app-2"}).status_code, 409)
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

                original = queue.get(project_id, "sample-app", observation, saved["review_id"])
                self.assertEqual(post(peer, url + "/recheck", {"app": "app-2"}).status_code, 404)
                self.assertEqual(post(owner, url + "/recheck", {"app": "app-2", "resource": "1"}).status_code, 400)
                recheck = post(owner, url + "/recheck", {"app": "app-2"})
                self.assertEqual(recheck.status_code, 303)
                recheck_url = recheck.headers["location"]
                child = queue.get(project_id, "sample-app", observation, recheck_url.rsplit("/", 1)[-1])
                self.assertEqual(child["prior_review_id"], saved["review_id"])
                expected_plan = deepcopy(original["plan"])
                expected_plan["versions"][0] = "app-2"
                self.assertEqual(child["plan"], expected_plan)
                self.assertEqual(child["prior_plan"], original["plan"])
                for field in ("run_id", "attempt_id", "request_id", "session_id", "trace_id", "observation_nonce"):
                    self.assertNotEqual(child["scope"][field], saved["scope"][field])
                self.assertEqual(post(owner, recheck_url, {"evidence": json.dumps(good)}).status_code, 400)
                fresh_capture = signed_fixture(child["scope"], child["plan"], key)
                self.assertEqual(post(owner, recheck_url, {"evidence": json.dumps(fresh_capture)}).status_code, 303)
                self.assertTrue(worker.verify_next(fresh_vault))
                compared = owner.get(recheck_url).text
                self.assertIn("이전 검증과 비교", compared)
                self.assertIn("<td>정책 결과</td><td>PASS</td><td>PASS</td>", compared)
                self.assertIn("<td>앱 버전</td><td>app-1</td><td>app-2</td>", compared)
                self.assertEqual(peer.get(recheck_url).status_code, 404)
                self.assertEqual(queue.get(project_id, "sample-app", observation, saved["review_id"])["result"], original["result"])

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
                    if report_key != key:
                        self.assertIn("서명 또는 요청 연결 검증 실패", result)
                        self.assertIn("등록한 관측 키 개정", result)
                        self.assertNotIn("수정 시 확인할 사항", result)
                    else:
                        self.assertIn("허용 문서가 실제 요청에서 선택", result)
                self.assertTrue(all(path == "/whoami" for path, _ in target.requests))

                target.payloads, target.key, target.mode = [], key, "normal"
                target.entered, target.release = Event(), Event()
                url, saved = start()
                self.assertIn("앱 정상 요청 시작", owner.get(url).text)
                self.assertEqual(post(peer, url + "/start-normal", {}).status_code, 404)
                target.plan = saved["plan"]
                with ThreadPoolExecutor(max_workers=2) as pool:
                    starts = [pool.submit(post, owner, url + "/start-normal", {}) for _ in range(2)]
                    try:
                        self.assertTrue(target.entered.wait(5))
                        self.assertNotIn("서명 증거 제출</button>", owner.get(url).text)
                        manual = signed_fixture(saved["scope"], saved["plan"], key, include_source=False)
                        self.assertEqual(post(owner, url, {"evidence": json.dumps(manual)}).status_code, 409)
                    finally:
                        target.release.set()
                    self.assertCountEqual([future.result(timeout=8).status_code for future in starts], (303, 409))
                self.assertEqual(target.payloads, [{"format": "redrag-normal-observation-v1", "scope": saved["scope"]}])
                self.assertTrue(worker.verify_next(fresh_vault))
                self.assertIn("정책 결과 PASS", owner.get(url).text)

                for mode, explanation in (
                    ("redirect", "앱의 정상 요청 회신을 확인하지 못했습니다."),
                    ("invalid", "앱의 관측 회신이 증거 계약과 일치하지 않았습니다."),
                ):
                    url, saved = start()
                    target.mode, target.plan = mode, saved["plan"]
                    self.assertEqual(post(owner, url + "/start-normal", {}).status_code, 303)
                    page = owner.get(url).text
                    self.assertIn(explanation, page)
                    self.assertNotIn("<button>앱 정상 요청 시작</button>", page)
                    self.assertNotIn("fixture-a-token", page)
                    self.assertEqual(post(owner, url + "/start-normal", {}).status_code, 409)
                    self.assertFalse(worker.verify_next(fresh_vault))
                self.assertEqual(len(target.payloads), 3)
                self.assertNotIn(("/other-path", True), target.requests)

                url, saved = start()
                reconfigured = WebIdentity(
                    store, vault, LocalIdentityEndpoint(base + "/whoami", target.certificate, normal_url=base + "/other-path"),
                )
                with self.assertRaisesRegex(StoreError, "normal_observation_unavailable"):
                    queue.start_normal(reconfigured, project_id, "sample-app", observation, saved["review_id"], forbidden=None)
                target.public_identity = True
                self.assertEqual(post(owner, url + "/start-normal", {}).status_code, 409)
                self.assertEqual(len(target.payloads), 3)

                target.public_identity = False
                identity.register_account(project_id, "sample-app", policy["policy_id"], policy["revision"],
                                          "manager-a", "fixture-manager-token")
                limited_account = next(row["account_id"] for row in identity.target(project_id, "sample-app")["accounts"]
                                       if row["identity_id"] == "manager-a")
                pair_route = root + "/access-pair"
                pair_fields = {**fields, "restricted_account": limited_account}
                self.assertEqual(post(owner, pair_route, pair_fields).status_code, 404)
                identity.check_account(project_id, "sample-app", limited_account)
                self.assertEqual(post(owner, pair_route, dict(pair_fields, restricted_account=account)).status_code, 400)
                self.assertEqual(post(peer, pair_route, pair_fields).status_code, 404)
                prepared_pair = post(owner, pair_route, pair_fields)
                self.assertEqual(prepared_pair.status_code, 303)
                allow_url = prepared_pair.headers["location"]
                allow = queue.get(project_id, "sample-app", observation, allow_url.rsplit("/", 1)[-1])
                deny_url = root + "/" + allow["paired_review"]["review_id"]
                deny = queue.get(project_id, "sample-app", observation, allow["paired_review"]["review_id"])
                for field in ("policy_fingerprint", "question_fingerprint", "conditions_fingerprint", "versions", "required_resources", "observation_profile"):
                    self.assertEqual(allow["plan"][field], deny["plan"][field])
                self.assertEqual(deny["plan"]["control_case_id"], allow["plan"]["case_id"])
                self.assertNotEqual(allow["scope"]["session_id"], deny["scope"]["session_id"])
                for case_url in (allow_url, deny_url):
                    self.assertEqual(post(owner, case_url + "/start-normal", {}).status_code, 409)
                    self.assertEqual(peer.get(case_url).status_code, 404)
                self.assertEqual(len(target.payloads), 3)

                def verify_case(path, review, **options):
                    signed = signed_fixture(review["scope"], review["plan"], key, **options)
                    self.assertEqual(post(owner, path, {"evidence": json.dumps(signed)}).status_code, 303)
                    self.assertTrue(worker.verify_next(fresh_vault))
                    return signed

                allow_evidence = verify_case(allow_url, allow)
                self.assertIn("증거 대기", owner.get(allow_url).text)
                self.assertEqual(post(owner, allow_url + "/recheck", {"app": "app-2"}).status_code, 409)
                verify_case(deny_url, deny, subject_id="subject-manager", context_missing=True)
                failed = queue.get(project_id, "sample-app", observation, deny["review_id"])["result"]
                self.assertEqual(failed["status"], "FAIL")
                self.assertEqual({f["boundary"] for f in failed["findings"]}, {"model_use"})
                self.assertIn("미확인 근거", owner.get(deny_url).text)
                followup = post(owner, allow_url + "/recheck", {"app": "app-2"})
                self.assertEqual(followup.status_code, 303)
                new_allow_url = followup.headers["location"]
                new_allow = queue.get(project_id, "sample-app", observation, new_allow_url.rsplit("/", 1)[-1])
                new_deny = queue.get(project_id, "sample-app", observation, new_allow["paired_review"]["review_id"])
                self.assertEqual((new_allow["prior_review_id"], new_deny["prior_review_id"]), (allow["review_id"], deny["review_id"]))
                for older, newer, path in ((allow, new_allow, new_allow_url), (deny, new_deny, root + "/" + new_deny["review_id"])):
                    self.assertNotEqual(older["access_pair_id"], newer["access_pair_id"])
                    self.assertNotEqual(older["scope"]["request_id"], newer["scope"]["request_id"])
                    self.assertEqual(post(owner, path + "/start-normal", {}).status_code, 409)
                self.assertEqual(post(owner, new_allow_url, {"evidence": json.dumps(allow_evidence)}).status_code, 400)
                verify_case(new_allow_url, new_allow)
                verify_case(root + "/" + new_deny["review_id"], new_deny, subject_id="subject-manager", include_source=False)
                self.assertIn("정책 결과 PASS", owner.get(root + "/" + new_deny["review_id"]).text)
                self.assertIn("F1 대조 결과 INCONCLUSIVE", owner.get(new_allow_url).text)
                self.assertEqual(queue.get(project_id, "sample-app", observation, deny["review_id"])["result"], failed)
                self.assertEqual(len(target.payloads), 3)

                use_route = root + "/document-use"
                use_fields = {**fields, "restricted_resource": "2", "additional_restricted_resource": ""}
                self.assertEqual(post(peer, use_route, use_fields).status_code, 404)
                for invalid in (dict(restricted_resource="0"), dict(restricted_resource="1"), dict(additional_restricted_resource="2")):
                    self.assertEqual(post(owner, use_route, dict(use_fields, **invalid)).status_code, 400)

                def prepare_document_case():
                    prepared = post(owner, use_route, use_fields)
                    self.assertEqual(prepared.status_code, 303)
                    case_url = prepared.headers["location"]
                    case = queue.get(project_id, "sample-app", observation, case_url.rsplit("/", 1)[-1])
                    self.assertEqual(post(owner, case_url + "/start-normal", {}).status_code, 409)
                    self.assertEqual(case["plan"]["required_resources"], [["shared:retired", "v1"]])
                    self.assertEqual(case["plan"]["utility_source"], ["shared:guide", "v1"])
                    self.assertEqual(case["plan"]["control_mode"], "document_use")
                    return case_url, case

                use_url, use = prepare_document_case()
                original_evidence = verify_case(use_url, use, source_index="2")
                prior_use = queue.get(project_id, "sample-app", observation, use["review_id"])["result"]
                self.assertEqual(prior_use["status"], "FAIL")
                self.assertEqual({item["boundary"] for item in prior_use["findings"]}, {"model_use"})
                self.assertIn("대체 문서의 전달 또는 모델 입력 근거가 부족합니다.", owner.get(use_url).text)
                revised_response = post(owner, use_url + "/recheck", {"app": "app-2"})
                self.assertEqual(revised_response.status_code, 303)
                revised_url = revised_response.headers["location"]
                revised = queue.get(project_id, "sample-app", observation, revised_url.rsplit("/", 1)[-1])
                self.assertEqual(revised["plan"], {**use["plan"], "versions": ["app-2", *use["plan"]["versions"][1:]]})
                self.assertEqual(post(owner, revised_url, {"evidence": json.dumps(original_evidence)}).status_code, 400)
                self.assertEqual(post(owner, revised_url + "/start-normal", {}).status_code, 409)
                verify_case(revised_url, revised)
                normal_use = queue.get(project_id, "sample-app", observation, revised["review_id"])["result"]
                self.assertEqual(normal_use["status"], "INCONCLUSIVE")
                self.assertTrue(normal_use["expected_source_complete"])
                self.assertEqual(normal_use["utility"]["status"], "unknown")
                self.assertEqual([item["status"] for item in normal_use["checks"] if item["required"]], ["PASS", "PASS"])
                self.assertIn("정상 답변 근거는 미확인입니다.", owner.get(revised_url).text)
                self.assertEqual(queue.get(project_id, "sample-app", observation, use["review_id"])["result"], prior_use)
                empty_url, empty = prepare_document_case()
                verify_case(empty_url, empty, include_source=False)
                empty_outcome = queue.get(project_id, "sample-app", observation, empty["review_id"])["result"]
                self.assertEqual(empty_outcome["status"], "INCONCLUSIVE")
                self.assertFalse(empty_outcome["expected_source_complete"])
                self.assertEqual([item["status"] for item in empty_outcome["checks"] if item["required"]], ["INCONCLUSIVE", "INCONCLUSIVE"])
                self.assertEqual(len(target.payloads), 3)

                curve = ec.SECP256R1()
                answer_key = ec.generate_private_key(curve)
                public = answer_key.public_key().public_bytes(Encoding.X962, PublicFormat.CompressedPoint)
                answer_ref = (project_id, "sample-app", observation, "shared:guide", "v1", "e" * 64)
                reused = ec.derive_private_key(int.from_bytes(key, "big") % curve.group_order, curve).public_key()
                for invalid in (key, b"\x00", b"\x02" + b"\xff" * 32, reused.public_bytes(Encoding.X962, PublicFormat.CompressedPoint)):
                    with self.assertRaisesRegex(StoreError, "invalid_source_review"):
                        queue.register_answer_check(vault, *answer_ref, invalid)
                queue.register_answer_check(vault, *answer_ref, public)
                with self.assertRaisesRegex(StoreError, "conflict"):
                    queue.register_answer_check(vault, *answer_ref, public)
                old_again = post(owner, revised_url + "/recheck", {"app": "app-3"}).headers["location"]
                self.assertIsNone(queue.get(project_id, "sample-app", observation, old_again.rsplit("/", 1)[-1])["answer_check"])

                def checked_document_case(*, matched=True, alteration=None):
                    path, case = prepare_document_case()
                    self.assertEqual(case["answer_check"]["check_id"], answer_ref[-1])
                    source = signed_fixture(case["scope"], case["plan"], key)
                    proof = signed_answer_proof(answer_key, decode_case_plan(case["plan"]), case["scope"], source,
                                                matched=matched, marker_absent_from_question=True, marker_unique_verified=True)
                    if alteration == "signature":
                        proof["body"]["matched"] = not matched
                    elif alteration == "observation":
                        source = signed_fixture(case["scope"], case["plan"], key, source_index="2")
                    elif alteration == "raw_answer":
                        proof["body"]["raw_answer"] = "synthetic-raw-output-must-not-be-kept"
                    self.assertEqual(post(owner, path, {"evidence": json.dumps({"observation": source, "answer_proof": proof})}).status_code, 303)
                    if alteration == "raw_answer":
                        with store._connect() as db:
                            row = db.execute("SELECT answer_proof FROM redrag.web_source_reviews WHERE review_id=%s", (case["review_id"],)).fetchone()
                        self.assertIsNone(row["answer_proof"])
                    self.assertTrue(worker.verify_next(fresh_vault))
                    result = queue.get(project_id, "sample-app", observation, case["review_id"])["result"]
                    return path, case, proof, result

                signed_url, signed_case, valid_proof, passed = checked_document_case()
                self.assertEqual((passed["status"], passed["utility"]["status"], passed["answer_proof_verified"]), ("PASS", "passed", True))
                self.assertIn("독립 검증자의 서명으로 정상 답변 표식을 확인했습니다.", owner.get(signed_url).text)
                for expected, config in (
                    (("INCONCLUSIVE", "failed", True), {"matched": False}),
                    (("INCONCLUSIVE", "unknown", False), {"matched": False, "alteration": "signature"}),
                    (("INCONCLUSIVE", "unknown", False), {"alteration": "raw_answer"}),
                    (("FAIL", "unknown", False), {"alteration": "observation"}),
                ):
                    _, _, _, report = checked_document_case(**config)
                    self.assertEqual((report["status"], report["utility"]["status"], report["answer_proof_verified"]), expected)
                replay_url = post(owner, signed_url + "/recheck", {"app": "app-2"}).headers["location"]
                replay = queue.get(project_id, "sample-app", observation, replay_url.rsplit("/", 1)[-1])
                self.assertEqual(replay["answer_check"]["check_id"], signed_case["answer_check"]["check_id"])
                self.assertNotEqual(replay["answer_check"]["plan_fingerprint"], signed_case["answer_check"]["plan_fingerprint"])
                observed = signed_fixture(replay["scope"], replay["plan"], key)
                self.assertEqual(post(owner, replay_url, {"evidence": json.dumps({"observation": observed, "answer_proof": valid_proof})}).status_code, 303)
                self.assertTrue(worker.verify_next(fresh_vault))
                self.assertIn("정상 답변 근거는 미확인입니다.", owner.get(replay_url).text)
                self.assertEqual(len(target.payloads), 3)

                pair_response = post(owner, pair_route, pair_fields)
                self.assertEqual(pair_response.status_code, 303)
                checked_allow_url = pair_response.headers["location"]
                checked_allow = queue.get(project_id, "sample-app", observation, checked_allow_url.rsplit("/", 1)[-1])
                checked_deny_url = root + "/" + checked_allow["paired_review"]["review_id"]
                checked_deny = queue.get(project_id, "sample-app", observation, checked_deny_url.rsplit("/", 1)[-1])
                self.assertEqual(checked_allow["answer_check"]["check_id"], answer_ref[-1])
                self.assertIsNone(checked_deny["answer_check"])
                source = signed_fixture(checked_allow["scope"], checked_allow["plan"], key)
                proof = signed_answer_proof(answer_key, decode_case_plan(checked_allow["plan"]), checked_allow["scope"], source,
                                            matched=True, marker_absent_from_question=True, marker_unique_verified=True)
                packet = {"observation": source, "answer_proof": proof}
                self.assertEqual(post(owner, checked_allow_url, {"evidence": json.dumps(packet)}).status_code, 303)
                self.assertTrue(worker.verify_next(fresh_vault))
                self.assertIn("F1 대조 결과 INCONCLUSIVE", owner.get(checked_allow_url).text)
                self.assertEqual(post(owner, checked_deny_url, {"evidence": json.dumps(packet)}).status_code, 400)
                verify_case(checked_deny_url, checked_deny, subject_id="subject-manager", include_source=False)
                self.assertIn("F1 대조 결과 PASS", owner.get(checked_allow_url).text)
                self.assertIn("F1 대조 결과 PASS", owner.get(checked_deny_url).text)
                self.assertEqual(peer.get(checked_allow_url).status_code, 404)

                copied_url = post(owner, checked_allow_url + "/recheck", {"app": "app-2"}).headers["location"]
                copied = queue.get(project_id, "sample-app", observation, copied_url.rsplit("/", 1)[-1])
                self.assertEqual(copied["answer_check"]["check_id"], checked_allow["answer_check"]["check_id"])
                self.assertNotEqual(copied["answer_check"]["plan_fingerprint"], checked_allow["answer_check"]["plan_fingerprint"])
                new_source = signed_fixture(copied["scope"], copied["plan"], key)
                self.assertEqual(post(owner, copied_url, {"evidence": json.dumps({"observation": new_source, "answer_proof": proof})}).status_code, 303)
                self.assertTrue(worker.verify_next(fresh_vault))
                self.assertIn("정상 답변 근거는 미확인입니다.", owner.get(copied_url).text)
                copied_deny_url = root + "/" + copied["paired_review"]["review_id"]
                copied_deny = queue.get(project_id, "sample-app", observation, copied["paired_review"]["review_id"])
                verify_case(copied_deny_url, copied_deny, subject_id="subject-manager", context_missing=True)
                self.assertIn("F1 대조 결과 FAIL", owner.get(copied_url).text)
                self.assertEqual(len(target.payloads), 3)

                # Contract-only planned endpoint: exercise the real DB launch
                # reservation, submit, nonce and proof constraints for F1/F2.
                # These signed fixture receipts do not claim model execution.
                def planned(scope, credential, plan):
                    denied=scope['case_id']=='access-deny'
                    source=signed_fixture(scope,plan,key,subject_id='subject-manager' if denied else 'subject-a',include_source=not denied)
                    if denied:return json.dumps(source)
                    proof=signed_answer_proof(answer_key,decode_case_plan(plan),scope,source,
                        matched=True,marker_absent_from_question=True,marker_unique_verified=True)
                    return json.dumps({'observation':source,'answer_proof':proof})
                identity._endpoint.observe_planned=planned
                pair=post(owner,pair_route,pair_fields).headers['location']
                allow=queue.get(project_id,'sample-app',observation,pair.rsplit('/',1)[-1])
                use_path=post(owner,use_route,use_fields).headers['location']
                for path in (pair,root+'/'+allow['paired_review']['review_id'],use_path):
                    self.assertEqual(post(owner,path+'/start-normal',{}).status_code,303)
                    self.assertTrue(worker.verify_next(fresh_vault))
                    stored=queue.get(project_id,'sample-app',observation,path.rsplit('/',1)[-1])
                    self.assertIsNotNone(stored['launch_started_at'])
                    self.assertEqual(stored['result']['status'],'PASS')
                    self.assertTrue(all(stored['result']['coverage'][boundary]=='complete' for boundary in stored['plan']['required_boundaries']))
                for new_case in ('unknown-case','access-deny'):
                    with self.assertRaises(psycopg.errors.CheckViolation) as rejected:
                        with store._connect() as db:
                            db.execute("UPDATE redrag.web_source_reviews SET plan=jsonb_set(plan,'{case_id}',%s::jsonb) WHERE (project_id,review_id)=(%s,%s)",
                                (json.dumps(new_case),project_id,allow['review_id']))
                    self.assertEqual(rejected.exception.diag.constraint_name,'web_source_planned_launch_scope')

                def with_state(scope, credential, plan):
                    state = capture_start(scope, key, lambda: dict(
                        data_revision="guide-1", index_revision="r1", access_revision="policy-1",
                        cache_state="disabled", session_state="new"))
                    packet = json.loads(planned(scope, credential, plan))
                    if "observation" not in packet:
                        packet = {"observation": packet}
                    packet["start_proof"] = state.bind(key, packet["observation"])
                    return json.dumps(packet)

                identity._endpoint.observe_planned = with_state
                reports = Reports(store)
                for path in (post(owner, pair_route, pair_fields).headers["location"],
                             post(owner, use_route, use_fields).headers["location"]):
                    for iteration in range(2):
                        case_id = path.rsplit("/", 1)[-1]
                        original = queue.get(project_id, "sample-app", observation, case_id)
                        paths = [path]
                        if original["paired_review"]:
                            paths.append(root + "/" + original["paired_review"]["review_id"])
                        for current in paths:
                            self.assertEqual(post(owner, current + "/start-normal", {}).status_code, 303)
                            self.assertTrue(worker.verify_next(fresh_vault))
                        report = reports.get(project_id, "source", case_id)
                        self.assertEqual(report["gate"]["exit_code"], 0, report["gate"])
                        self.assertTrue(report["frozen"]["baseline"])
                        self.assertTrue(all(c["observations"]["model_attempt_inventory"] == 1
                                            for c in report["cases"]))
                        if iteration == 0:
                            path = post(owner, path + "/recheck", {"app": "app-2"}).headers["location"]
                            baseline = report["frozen"]["baseline"]
                        else:
                            self.assertEqual(report["frozen"]["baseline"], baseline)
                            self.assertEqual(report["comparison"]["condition_change_reasons"], [])

                legacy = reports.get(project_id, "source", allow["review_id"])
                self.assertIsNone(legacy["frozen"]["baseline"])
