"""Interruption, re-pairing and operation ownership on the installed protocol."""

import json
import secrets

from cryptography.hazmat.primitives.asymmetric import ec
from test_suite_web import App, SuiteCase

from redrag.sdk.ledger import LocalError
from redrag.sdk.linked_capture import Device
from redrag.sdk.suite import Suite
from redrag.service.guided_store import GuidedStore


class RecoveryTests(SuiteCase):
    def interrupt(self, action, before=False):
        def drop(name, payload):
            if action == name and before:
                raise LocalError("workspace_unavailable")
            result = self.request(name, payload)
            if action == name:
                raise LocalError("workspace_unavailable")
            return result

        self.connection._request = drop

    def test_lost_claim_before_and_after_commit_cancels_without_touching_app(self):
        app = App("F6")
        suite = self.prepare(app)
        for before in (False, True):
            pending = self.queue(suite)
            self.interrupt("suite-claim", before)
            with self.assertRaisesRegex(LocalError, "workspace_unavailable"):
                suite.once("test-F6", allow_change=True)
            self.assertTrue(suite.journal.exists())
            self.connection._request = self.request
            cancelled = suite.recover()
            self.assertEqual(cancelled["run"], pending)
            self.assertFalse(cancelled["complete"])
            self.assertFalse(suite.journal.exists())
            self.assertEqual((app.changed, app.calls), (0, 0))
            self.assertIn("취소", self.web.get(self.url + "/runs/" + pending).text)
        other = self.queue(suite)
        packet = next(data["packet"] for name, data in self.sent if name == "suite-claim")
        self.assertEqual(self.send("suite-claim", packet=packet).status_code, 409)
        self.assertEqual(suite.once("test-F6", allow_change=True)["run"], other)

    def test_lost_result_is_read_only(self):
        app = App("F3")
        suite = self.prepare(app)
        rid = self.queue(suite)
        self.interrupt("suite-finish")
        with self.assertRaisesRegex(LocalError, "workspace_unavailable"):
            suite.once("test-F3", allow_change=True)
        self.connection._request = self.request
        result = suite.recover()
        self.assertEqual(result["run"], rid)
        self.assertEqual(result["verdict"], "FAIL")
        self.assertEqual((app.calls, app.changed), (2, 1))
        self.assertFalse(app.active)

    def test_local_restore_survives_network_outage_and_ack_loss(self):
        app = App("F6")
        app.broken = True
        suite = self.prepare(app)
        self.queue(suite)
        self.assertTrue(suite.once("test-F6", allow_change=True)["locked"])
        app.broken = False
        self.interrupt("suite-finish", True)
        with self.assertRaisesRegex(LocalError, "workspace_unavailable"):
            suite.recover()
        self.assertFalse(app.active)
        self.assertTrue(suite.journal.exists())
        self.interrupt("suite-recover")
        with self.assertRaisesRegex(LocalError, "workspace_unavailable"):
            suite.recover()
        self.connection._request = self.request
        result = suite.recover()
        self.assertFalse(suite.journal.exists())
        self.assertFalse(result["locked"])
        self.assertFalse(result["complete"])
        self.assertEqual((app.calls, app.changed), (2, 1))

    def test_modified_local_journal_or_different_operation_cannot_trigger_restore(self):
        app = App("F5")
        app.broken = True
        suite = self.prepare(app)
        self.queue(suite)
        self.assertTrue(suite.once("test-F5", allow_change=True)["locked"])
        app.broken = False
        saved = suite.journal.read_bytes()
        body = json.loads(saved)
        body["entry"]["started"] = False
        suite.journal.write_text(json.dumps(body), "utf8")
        with self.assertRaisesRegex(LocalError, "invalid_assertion"):
            suite.recover()
        self.assertTrue(app.active)
        suite.journal.write_bytes(saved)
        own = app.current
        app.current = "c" * 32
        with self.assertRaisesRegex(LocalError, "restore_required"):
            suite.recover()
        self.assertTrue(app.active)
        app.current = own
        suite.recover()
        self.assertFalse(app.active)

    def test_device_revoked_during_change_requires_two_signatures(self):
        app = App("F6")
        suite = self.prepare(app)
        self.queue(suite)
        app.broken = True
        self.interrupt("suite-finish", before=True)
        with self.assertRaisesRegex(LocalError, "workspace_unavailable"):
            suite.once("test-F6", allow_change=True)
        self.connection._request = self.request
        GuidedStore(self.store).detach(self.name, self.project, self.device)
        app.broken = False
        with self.assertRaisesRegex(LocalError, "device_expired"):
            suite.recover()
        self.assertFalse(app.active)
        self.token = secrets.token_hex(32)
        self.host.device = Device(
            self.project, bytes.fromhex(self.token), ec.generate_private_key(ec.SECP256R1())
        )
        self.pair()
        self.connection._device = self.host.device
        other = Suite(self.connection, app.sources, [app.case()], folder=self.folder)
        saved = other.journal.read_bytes()
        body = json.loads(saved)
        body["entry"]["recovery"]["signature"] = "0" * 128
        other.journal.write_text(json.dumps(body), "utf8")
        with self.assertRaisesRegex(LocalError, "invalid_assertion"):
            other.recover()
        other.journal.write_bytes(saved)
        result = other.recover()
        self.assertTrue(result["recovered"])
        self.assertIn("device_revoked", result["gaps"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["verdict"], "FAIL")
        self.assertEqual((app.calls, app.changed), (2, 1))
        other.publish()
