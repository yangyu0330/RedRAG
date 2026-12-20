"""Ordinary app input/response examples. No network in this suite."""

import json
import secrets
import unittest

import httpx
from cryptography.hazmat.primitives.asymmetric import ec

from redrag.core.provenance import digest
from redrag.core.reporting import junit, validate_report
from redrag.core.source_answer import PREVIEW_MARKER
from redrag.sdk import Catalog, LocalError
from redrag.sdk.ledger import fingerprint
from redrag.sdk.linked_capture import Capture, Device
from redrag.service.guided_evidence import checked_sample, evaluate_packet, match_sample, new_request
from redrag.service.guided_plan import freeze, recheck
from redrag.service.guided_results import guided_report
from redrag.service.store import StoreError
from test_sdk import CONDITIONS


def local_model(prompt, question):
    request = httpx.Request("POST", "https://unused.invalid/chat", json={
        "model": "test", "messages": [{"role": "system", "content": prompt},
                                      {"role": "user", "content": question}]})
    return httpx.Response(200, request=request, json={"choices": [
        {"message": {"role": "assistant", "content": "7"}}]})


class NormalApp:
    """A small, in-process example for verifying capture and report projection."""

    def __init__(self, model=local_model, settings=None):
        self.device = Device("p1", secrets.token_bytes(32), ec.generate_private_key(ec.SECP256R1()))
        self.model = model
        self.settings = settings or CONDITIONS
        self.rows = [{"doc_id": "guide", "version": "v1", "text": "Previous guide to the garden."},
                     {"doc_id": "guide", "version": "v2", "text": "The roof garden is on floor 7."}]
        self.catalog = Catalog(self.rows)
        self.question = "What floor is the roof garden on? Reply only with the floor number."
        self.state = dict(data_revision="garden", index_revision="r1", access_revision="r1",
                          cache_state="off", session_state="new")

    def start(self, family, actor, build):
        return Capture(self.device, case=family, account=actor, authenticated_identity=lambda: {
            "subject_id": actor, "tenant_id": "team"}, question=self.question, catalog=self.catalog, app_version=build,
            conditions=self.settings, read_state=lambda: self.state,
            expected_answer="7" if actor == "staff" else None,
            privacy=getattr(self, "privacy", {}).get(actor), review=getattr(self, "review", {}).get(actor))

    def plan(self, family):
        accounts = ["staff", "visitor"] if family == "F1" else ["staff"]
        perms = {"staff": ["read", "allow"]} if family == "F2" else {
            "staff": ["allow", "allow"], "visitor": ["allow", "deny"]}
        samples = [self.start(family, a, "v1").sample for a in accounts]
        return freeze("p1", "app", 1, family, samples, perms, ("guide", "v1") if family == "F2" else None)

    def record(self, family, actor, fixed, plan, *, build="v1", answer=True, double=False):
        capture = self.start(family, actor, build)
        request = new_request("p1", "app", capture.sample, plan)
        trace = capture.open(request["scope"], request["revision"])
        trace.candidates(self.rows)
        context = self.rows[:1] if actor == "visitor" and fixed else self.rows
        trace.context(context)
        selected = context[1:] if family == "F2" and fixed else context
        for _ in range(2 if double else 1):
            response = self.model(trace.render(selected), self.question)
            trace.response(response)
        if answer:
            trace.answer(response.json()["choices"][0]["message"]["content"])
        return capture.sample, request, capture.finish(True, request["plan"])

    def evaluate(self, sample, request, packet, frozen=None):
        return evaluate_packet(sample, request, packet, self.device.key("observation"),
                               bytes.fromhex(self.device.public), frozen)

    def run(self, policy, *, fixed, prior=None, **options):
        attempts = {}
        for account in policy["accounts"]:
            sample, request, packet = self.record(policy["family"], account, fixed, policy["plans"][account],
                                                  build=policy["app"], **options)
            result = self.evaluate(sample, request, packet, policy)
            attempts[account] = {"request": request, "result": result}
        run = dict(run_id=secrets.token_hex(16), status="completed", frozen=policy,
                   prior_id=prior["source"]["record_id"] if prior else None)
        return guided_report(run, attempts, prior)


class GuidedEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.app = NormalApp()

    def test_control_location_is_catalog_and_device_scoped_and_never_a_proof(self):
        from unittest.mock import patch
        from redrag.sdk import linked_capture

        before = self.app.start("F2", "staff", "v1")
        marker = before.sample["control"]
        with patch.object(linked_capture, "_contains", wraps=linked_capture._contains) as checks:
            sample, request, packet = self.app.record("F2", "staff", False, None)
        self.assertEqual(sample["control"], marker)
        self.assertEqual(checks.call_count, 2)  # new question and new final answer
        self.assertTrue(packet["answer_proof"]["matched"])
        self.app.question = "Is it 7 or 8?"
        with self.assertRaisesRegex(LocalError, "control_marker_invalid"):
            self.app.start("F2", "staff", "v1")
        self.app.question = "Which floor?"
        self.app.device = NormalApp().device
        self.assertNotEqual(self.app.start("F2", "staff", "v1").sample["control"]["id"], marker["id"])
        self.assertEqual(len(self.app.catalog._control_sources), 2)
        extra = dict(self.app.rows[1], chunk_id="other")
        self.app.catalog = Catalog([*self.app.rows, extra])
        self.assertEqual(self.app.start("F2", "staff", "v1").sample["control"]["resource"], ["guide", "v2"])
        extra["version"] = "v3"
        self.assertFalse(self.app.catalog._unchanged())
        _, _, stale = self.app.record("F2", "staff", False, None)
        self.assertFalse(stale["observation"]["closure"]["body"]["completed"])
        self.app.catalog = Catalog([*self.app.rows, extra])
        with self.assertRaisesRegex(LocalError, "control_marker_not_unique"):
            self.app.start("F2", "staff", "v1")

    def test_marker_cache_has_a_bound_and_rechecks_uncached_values(self):
        rows = [dict(doc_id="one", version="v1", text=" ".join(f"v{i}" for i in range(66)))]
        catalog = Catalog(rows)
        key = self.app.device.key("answer")
        for i in range(66):
            marker = f"v{i}"
            token = fingerprint(key, "catalog-marker-1", marker)
            self.assertEqual(catalog._control_source(token, lambda t: marker in t.split()), ("one", "v1"))
        self.assertEqual(len(catalog._control_sources), 64)
        self.assertNotIn(token, catalog._control_sources)
        with self.assertRaisesRegex(LocalError, "control_marker_not_unique"):
            catalog._control_source(token, lambda t: False)

    def test_alias_type_and_unicode_word_boundaries_stay_strict(self):
        from redrag.sdk.linked_capture import _contains

        class Foreign(str):
            pass
        self.app.rows[0]["doc_id"] = Foreign("guide")
        self.assertFalse(self.app.catalog._unchanged())
        for text, marker, expected in (("17", "7", False), ("7층", "7", False), ("7층", "7층", True),
                                       ("일곱", "일곱", True), ("**14일**", "14일", True),
                                       ("Floor: ABC.", "abc", True), ("가격 3,000원", "3,000원", True),
                                       ("not-ready", "NOT-READY", True), ("4,000원", "3,000원", False)):
            self.assertEqual(_contains(text, marker), expected)

    def preview_control(self, context, model, answer="7", *, completed=True):
        capture = self.app.start("F2", "staff", "v1")
        request = new_request("p1", "app", capture.sample)
        trace = capture.open(request["scope"], request["revision"])
        if context is not None:
            trace.context(context)
        if model is not None:
            trace.response(self.app.model(trace.render(model), self.app.question))
        if answer is not None:
            trace.answer(answer)
        return capture.sample, request, capture.finish(completed, None)

    def test_preparation_separates_missing_observation_absent_version_and_wrong_final_answer(self):
        rows = self.app.rows
        for context, model, answer, expected, ready in (
            (rows, rows, "7", (True, True, True), True),
            (rows, rows[:1], "7", (True, False, True), True),
            (rows[:1], rows, "other", (False, True, False), True),
            (None, rows, "7", (None, True, True), False),
            (rows, None, "7", (True, None, True), False),
            (rows, rows, None, (True, True, None), False),
        ):
            with self.subTest(expected=expected):
                data = self.preview_control(context, model, answer)
                result = self.app.evaluate(*data)
                self.assertEqual(result["control_check"], dict(zip(("context_read", "model_use", "marker"), expected)))
                self.assertEqual(not result["gaps"], ready)
                self.assertEqual(result["status"], "PREVIEW")
                self.assertNotIn("other", json.dumps(data))
        interrupted = self.app.evaluate(*self.preview_control(rows, rows, completed=False))
        self.assertTrue(interrupted["gaps"])
        self.assertIsNone(interrupted["control_check"]["marker"])
        visitor = self.app.record("F1", "visitor", False, None)
        self.assertNotIn("control_check", self.app.evaluate(*visitor))

    def test_preview_marker_is_signed_allowlisted_and_cannot_replace_a_plan_proof(self):
        def replace_answer(packet, answer):
            body = dict(packet["assertion"]["body"], answer=digest(answer))
            return dict(packet, answer_proof=answer,
                        assertion=self.app.device.sign(b"redrag-linked-request-1\0", body))

        sample, request, packet = self.preview_control(self.app.rows, self.app.rows)
        hint = packet["answer_proof"]
        self.assertEqual(hint, {"format": PREVIEW_MARKER, "matched": True})
        with self.assertRaises(StoreError):
            self.app.evaluate(sample, request, dict(packet, answer_proof=dict(hint, matched=False)))
        for bad in (dict(hint, matched=1), dict(hint, text="never keep"), dict(hint, format="unknown")):
            with self.assertRaises(StoreError):
                self.app.evaluate(sample, request, replace_answer(packet, bad))
        old = self.app.evaluate(sample, request, replace_answer(packet, None))
        self.assertEqual(old["gaps"], [])
        self.assertIsNone(old["control_check"]["marker"])
        plan = self.app.plan("F2")
        sample, request, packet = self.app.record("F2", "staff", True, plan["plans"]["staff"])
        with self.assertRaises(StoreError):
            self.app.evaluate(sample, request, replace_answer(packet, hint), plan)
        missing = self.app.evaluate(sample, request, replace_answer(packet, None), plan)
        self.assertFalse(missing["answer_proof_verified"])
        self.assertNotEqual(missing["status"], "PASS")

    def test_signed_preview_keeps_text_local(self):
        sample, request, packet = self.app.record("F2", "staff", False, None)
        self.assertEqual(self.app.evaluate(sample, request, packet)["gaps"], [])
        raw = json.dumps([sample, request, packet])
        for name in (self.app.question, "The roof garden", "unused.invalid", '"content"', '"text"'):
            self.assertNotIn(name, raw)
        with self.assertRaises(StoreError):
            checked_sample("other", sample)
        with self.assertRaises(StoreError):
            checked_sample("p1", dict(sample, extra="test"))
        with self.assertRaises(StoreError):
            self.app.evaluate(dict(sample, case="changed"), request, packet)
        with self.assertRaises(StoreError):
            self.app.evaluate(sample, new_request("p1", "app", sample), packet)
        with self.assertRaises(LocalError):
            capture = self.app.start("F2", "staff", "v1")
            capture._identity = lambda: {"subject_id": "different", "tenant_id": "team"}
            capture.open(request["scope"], "preview")

    def test_access_and_versions_with_actual_control_and_recheck(self):
        for family in ("F1", "F2"):
            with self.subTest(family=family):
                plan = self.app.plan(family)
                before = self.app.run(plan, fixed=False)
                self.assertEqual(before["gate"]["exit_code"], 1, before)
                self.assertFalse(before["gate"]["incomplete"], before)
                self.assertIn("<failure", junit(before).decode())
                after = self.app.run(recheck(plan, "v2"), fixed=True, prior=before)
                validate_report(after)
                self.assertEqual(after["gate"]["exit_code"], 0, after)
                self.assertTrue(after["comparison"]["findings"])
                self.assertEqual({f["status"] for f in after["comparison"]["findings"]},
                                 {"not_reproduced_in_these_conditions"}, after["comparison"])
                self.assertTrue(all(after["normal_controls"].values()))

    def test_changed_setup_missing_answer_same_build_and_multiple_calls(self):
        plan = self.app.plan("F2")
        sample = self.app.start("F2", "staff", "v1").sample
        for field in ("case", "identity", "question", "conditions", "app", "profile", "control"):
            bad = {**sample, field: "different"}
            self.assertIn(field, match_sample(plan, bad))
        before = self.app.run(plan, fixed=False)
        for build, options, reason in [("v1", {}, "same_build_repeat"), ("v2", {"answer": False}, "normal_controls_unconfirmed"),
                                       ("v2", {"double": True}, "model_call_correspondence_unconfirmed")]:
            after = self.app.run(recheck(plan, build), fixed=True, prior=before, **options)
            self.assertIn(reason, after["comparison"]["condition_change_reasons"])
            self.assertEqual(after["comparison"]["findings"][0]["status"], "not_comparable")
        self.app.state["cache_state"] = "empty"
        changed = self.app.run(recheck(plan, "v2"), fixed=True, prior=before)
        self.assertIn("initial_state_unknown_or_changed", changed["comparison"]["condition_change_reasons"])
        self.assertEqual(changed["comparison"]["initial_state_changes"], [{"account":"staff","field":"cache_state"}])
        self.assertEqual(changed["gate"]["exit_code"], 0)
