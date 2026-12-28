"""Publish a complete set of offers or keep the last committed snapshot."""

from dataclasses import replace
from types import SimpleNamespace

from test_suite_web import App, SuiteCase

from redrag.sdk.ledger import LocalError
from redrag.sdk.suite import Suite


class PublicationTests(SuiteCase):
    def state(self, run):
        with self.store._connect() as db:
            return db.execute(
                """
                SELECT i.revision, r.status, c.plan FROM redrag.suite_inventory i
                JOIN redrag.suite_runs r USING(project_id, device_id)
                LEFT JOIN redrag.suite_cases c ON c.project_id=i.project_id AND c.device_id=i.device_id AND c.name=r.name
                WHERE i.project_id=%s AND r.run_id=%s
            """,
                (self.project, run),
            ).fetchone()

    def test_malformed_last_offer_rolls_back_new_directory_and_cancellation(self):
        app = App("F2")
        first = self.prepare(app)
        run = self.queue(first)
        before = self.state(run)
        app.rows[0]["text"] += " revised"
        case = app.case()
        update = Suite(self.connection, app.sources, [case, replace(case, name="added")], folder=self.folder)

        def broken(action, data):
            if action == "suite-publish":
                body = data["packet"]["body"]
                body["offers"][-1]["focus"][1] = "unregistered"
                return self.request(action, {"packet": update._packet("publish", body)})
            return self.request(action, data)

        update.project = SimpleNamespace(_request=broken)
        with self.assertRaises(LocalError):
            update.publish()
        self.assertEqual(self.state(run), before)
        self.assertEqual(self.web.get(self.url + "/cases/added").status_code, 404)
        update.project = self.connection
        self.assertEqual(update.publish()["pages_sent"], 0)
        after = self.state(run)
        self.assertEqual(after["revision"], update.corpus.revision)
        self.assertIsNone(after["plan"])
        self.assertEqual(after["status"], "cancelled")

    def test_one_signature_binds_all_64_and_replays_preserve_unchanged_approval(self):
        app = App("F1")
        first = self.prepare(app)
        run = self.queue(first)
        before = self.state(run)
        many = [app.case(), *(replace(app.case(), name=f"check-{i}") for i in range(63))]
        suite = Suite(self.connection, app.sources, many, folder=self.folder)
        self.sent.clear()
        self.assertEqual(suite.publish()["cases"], 64)
        self.assertEqual([a for a, _ in self.sent], ["inventory-status", "suite-publish"])
        data = self.sent[-1][1]
        self.assertEqual(self.request("suite-publish", data)["changed"], 0)
        self.assertEqual(self.state(run), before)
        body = data["packet"]["body"]
        body["offers"][-1]["name"] = many[0].name
        self.assertEqual(self.send("suite-publish", **data).status_code, 409)
        for purpose in ("offer", "publish"):
            self.assertEqual(self.send("suite-publish", packet=suite._packet(purpose, body)).status_code, 409)
        self.assertEqual(self.state(run), before)
        changed = Suite(
            self.connection, app.sources, [replace(app.case(), build="changed")], folder=self.folder
        )
        changed.publish()
        self.assertEqual(self.state(run)["status"], "cancelled")
        self.assertEqual(self.web.get(self.url + "/cases/check-2").status_code, 200)

    def test_no_downgrade_on_lost_receipt_and_old_server_compatibility(self):
        app = App("F2")
        actions = []

        def route(action, data):
            actions.append(action)
            result = self.request(action, data)
            if action == "inventory-status" and legacy:
                result.pop("publication", None)
            if action == "suite-publish":
                return {**result, "receipt": "0" * 64}
            return result

        legacy = False
        connection = SimpleNamespace(_request=route, _device=self.host.device)
        suite = Suite(connection, app.sources, [app.case()], folder=self.folder)
        with self.assertRaisesRegex(LocalError, "unexpected_publication"):
            suite.publish()
        self.assertNotIn("suite-offer", actions)
        legacy = True
        self.assertEqual(suite.publish()["cases"], 1)
        self.assertEqual(actions[-1], "suite-offer")
