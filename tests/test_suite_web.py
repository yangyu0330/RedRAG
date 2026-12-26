"""Exercise the installed server routes with a paired device and explicit, isolated app fixtures."""

import json
import re
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import httpx
from test_guided_web import ORIGIN, GuidedWebCase

from redrag.core.provenance import digest
from redrag.sdk.ledger import LocalError
from redrag.sdk.suite import Case, Checkpoint, Control, Suite
from redrag.sdk.suite_capture import Model, Principal
from redrag.sdk.suite_contract import FAMILIES, MUTATING, PAIRED
from redrag.sdk.suite_inventory import Source


class App:
    def __init__(self, family, *, fixed=False):
        self.family = family
        self.fixed = fixed
        self.active = False
        self.current = None
        self.broken = False
        self.fail = ""
        self.calls = 0
        self.changed = 0
        self.rows = [{"text": "Guide normal-18283"}, {"text": "Guide other-32123"}, {"text": "Notice abc"}]
        self.sources = [
            Source.document(r, doc=d, version=v, group=g)
            for r, d, v, g in zip(
                self.rows, ("guide", "guide", "notice"), ("v2", "v1", "v1"), ("green", "old", "green")
            )
        ]
        self.accounts = ("admin", "staff") if family in PAIRED else ("admin",)
        self.rules = {"admin": {"green": "allow", "old": "read" if family == "F2" else "deny"}}
        if len(self.accounts) == 2:
            self.rules["staff"] = {"green": "deny", "old": "deny"}

    def identify(self, actor):
        session = actor + ("-new" if self.active and self.fail != "same-session" else "")
        if self.fail == "shared-session":
            session = "shared"
        return Principal(actor, "example", session)

    def read(self):
        generation = None
        if self.fail == "invalidated":
            generation = 2 if self.active else 1
        return Checkpoint({"active": self.active, "index": 1}, self.active, self.current, generation)

    def enter(self, op):
        self.changed += 1
        self.active = True
        self.current = op
        if self.fail == "lost":
            raise RuntimeError("PRIVATE-ACTION")

    def restore(self, op):
        if self.broken or (self.active and self.current != op):
            raise RuntimeError("restore aborted")
        self.active = False
        self.current = op

    def ask(self, actor, question, trace):
        self.calls += 1
        family = self.family
        trace.authenticated(self.identify("admin" if self.fail == "wrong" else actor))
        probe = actor == "staff" or (family in {"F3", "F6"} and self.active)
        allowed = not (probe and self.fixed and family != "F3")
        selected = [self.rows[0]] if allowed else []
        if (family == "F2" or family == "F3" and probe) and not self.fixed:
            selected.append(self.rows[1])
        if family == "F3" and probe and self.fail != "unreached":
            selected.append(self.rows[2])
        if family != "F5" or not probe:
            candidates = self.rows if family == "F3" and probe else self.rows[:2]
            trace.candidates([] if self.fail == "empty" and probe else candidates)
        if family == "F4":
            trace.originals(selected)
            trace.citations(selected)
        if family == "F5":
            mode = "stored" if not probe else "blocked" if self.fixed else "reused"
            if probe and self.fail == "miss":
                trace.cache("miss")
            else:
                trace.cache(mode, key=question, entry="record-a", sources=self.rows[:1])
        else:
            trace.cache("off")
        trace.context(selected)
        if not selected or family == "F5" and probe:
            trace.no_model()
            return self.rows[0]["text"] if selected else "Access denied"
        if self.fail == "crash":
            raise RuntimeError("PRIVATE-FAILURE")
        data = {
            "model": "example",
            "messages": [
                {"role": "system", "content": "\n\n".join(r["text"] for r in selected)},
                {"role": "user", "content": question},
            ],
        }

        def endpoint(req):
            return httpx.Response(200, json={"text": "normal-18283", "usage": {"total_tokens": 256}})

        with httpx.Client(transport=httpx.MockTransport(endpoint)) as model:
            result = trace.send(
                model, model.build_request("POST", "https://model.test/chat", json=data), selected
            )
        return result.json()["text"]

    def case(self):
        single = self.family not in ("F2", "F3")
        return Case(
            "test-" + self.family,
            self.family,
            "new" if self.fixed else "old",
            self.accounts,
            self.identify,
            self.ask,
            "Where is the guide?",
            ("guide", "v2"),
            ("guide", "v2" if single else "v1"),
            "normal-18283",
            "normal-18283" if single else "other-32123",
            Model("https://model.test/chat", "example", "r1", {}),
            {"index": 1},
            self.read,
            fixture=("notice", "v1") if self.family == "F3" else None,
            control=Control(self.enter, self.restore) if self.family in MUTATING else None,
        )


class SuiteCase(GuidedWebCase):
    def setUp(self):
        super().setUp()
        self.register()
        self.pair()
        self.url = f"/projects/{self.project}/suite"
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.sent = []
        self.connection = SimpleNamespace(_request=self.request, _device=self.host.device)

    def request(self, action, payload):
        self.sent.append((action, payload))
        res = self.send(action, **payload)
        if res.status_code != 200:
            raise LocalError(res.json()["error"])
        return res.json()

    def prepare(self, target):
        client = Suite(self.connection, target.sources, [target.case()], folder=self.folder)
        self.assertEqual(client.publish()["cases"], 1)
        self.assertEqual(self.web.get(self.url).status_code, 200)
        name = target.case().name
        settings = self.web.get(self.url + "/cases/" + name)
        self.assertEqual(settings.status_code, 200, settings.text)
        stamp = re.search('name="expected" value="([a-f0-9]{64})"', settings.text)[1]
        data = {"name": name, "expected": stamp, "independent": "yes"}
        for i, account in enumerate(target.accounts):
            for j, group in enumerate(client.corpus.groups):
                data[f"p{i}_{j}"] = target.rules[account][group]
        r = self.post(self.url + "/approve", **data)
        self.assertEqual(r.status_code, 303, r.text)
        with self.store._connect() as db:
            plan = db.execute(
                "SELECT plan FROM redrag.suite_cases WHERE project_id=%s AND name=%s", (self.project, name)
            ).fetchone()["plan"]
        self.approval = digest(plan)
        return client

    def queue(self, client, prior="", actor=None):
        case = next(iter(client.cases.values()))
        values = {"expected": self.approval, "name": case.name, "prior": prior}
        if case.control:
            values["change"] = "yes"
        r = (actor or self.web).post(self.url + "/queue", data=values, headers={"Origin": ORIGIN})
        self.assertEqual(r.status_code, 303, r.text)
        return r.headers["location"].split("/")[-1]


class SuiteWebTests(SuiteCase):
    def test_families_new_execution_and_frozen_recheck(self):
        for family in FAMILIES:
            with self.subTest(family=family):
                app = App(family)
                client = self.prepare(app)
                before = self.queue(client)
                name = app.case().name
                if app.case().control:
                    with self.assertRaisesRegex(LocalError, "change_not_approved"):
                        client.once(name)
                outcome = client.once(name, allow_change=True)
                self.assertEqual((outcome["verdict"], outcome["gaps"]), ("FAIL", []), outcome)
                self.assertEqual(outcome["run"], before)
                self.assertFalse(app.active)
                app.fixed = True
                client = self.prepare(app)
                after = self.queue(client, before)
                result = client.once(name, allow_change=True)
                self.assertEqual((result["verdict"], result["comparison"]), ("PASS", "not_observed"), result)
                detail = self.url + "/runs/" + after
                self.assertIn("이전 위반 미관찰", self.web.get(detail).text)
                landing = self.web.get(self.base).text
                self.assertIn("등록 범위 충족", landing)
                self.assertIn("같은 조건에서 이전 위반 미관찰", landing)
                self.assertIn("문서 정책 검사", self.web.get("/").text)
                self.assertEqual(self.web.get(detail + "/report.json").json()["result"], result)
                self.assertIn('failures="0"', self.web.get(detail + "/junit.xml").text)
                self.assertEqual(self.client.get(detail).status_code, 303)
                self.assertIsNone(client.once(name, allow_change=True))
        wire = json.dumps(self.sent)
        for value in ("Where is the guide?", "normal-18283", "other-32123", "model.test", "PRIVATE-"):
            self.assertNotIn(value, wire)

    def test_uncertainty_and_known_violation_are_preserved(self):
        for family, failure, gap in [
            ("F6", "same-session", "new_session_required"),
            ("F6", "invalidated", "cache_preservation_unconfirmed"),
            ("F1", "shared-session", "distinct_sessions_required"),
            ("F5", "miss", "cache_hit_required"),
            ("F3", "unreached", "fixture_not_reached"),
            ("F3", "lost", "state_unconfirmed"),
            ("F1", "wrong", "identity_changed"),
            ("F2", "crash", "app_interrupted"),
            ("F1", "empty", "candidate_not_reached"),
        ]:
            with self.subTest(family=family, failure=failure):
                app = App(family, fixed=True)
                app.fail = failure
                suite = self.prepare(app)
                self.queue(suite)
                value = suite.once(app.case().name, allow_change=True)
                self.assertIn(gap, value["gaps"], value)
                self.assertEqual(value["verdict"], "INCONCLUSIVE", value)
                self.assertFalse(app.active)

    def test_propagation_is_checked_and_a_change_blocks_comparison(self):
        app = App("F6")
        original = app.case
        app.case = lambda: replace(original(), propagation_ms=25)
        suite = self.prepare(app)
        prior = self.queue(suite)
        defect = suite.once("test-F6", allow_change=True)
        self.assertEqual(defect["verdict"], "FAIL")
        self.assertGreaterEqual(defect["state"]["waited_ms"], 25)
        app.fixed = True
        app.case = lambda: replace(original(), propagation_ms=0)
        suite = self.prepare(app)
        self.queue(suite, prior)
        result = suite.once("test-F6", allow_change=True)
        self.assertEqual((result["comparison"], result["exit_code"]), ("held", 2))

    def test_settings_changed_after_observed_denial_keeps_known_violation_and_gap(self):
        app = App("F1")
        suite = self.prepare(app)
        self.queue(suite)
        original = app.ask

        def ask(actor, question, trace):
            result = original(actor, question, trace)
            if actor == "staff":
                suite.cases["test-F1"].settings.update(index=2)
            return result

        suite.cases["test-F1"] = replace(suite.cases["test-F1"], ask=ask)
        result = suite.once("test-F1")
        self.assertEqual(result["verdict"], "FAIL")
        self.assertIn("scope_changed", result["gaps"])
        self.assertFalse(result["complete"])
        self.assertIn("model", {x["stage"] for x in result["findings"]})

    def test_recovery_does_not_upgrade_partial_execution(self):
        app = App("F6")
        app.broken = True
        client = self.prepare(app)
        self.queue(client)
        result = client.once(app.case().name, allow_change=True)
        self.assertTrue(result["locked"])
        self.assertEqual(result["verdict"], "FAIL")
        with self.assertRaisesRegex(LocalError, "restore_required"):
            client.once(app.case().name, allow_change=True)
        app.broken = False
        recovered = client.recover()
        self.assertTrue(recovered["recovered"])
        self.assertFalse(recovered["complete"])
        self.assertFalse(app.active)
        self.assertEqual(app.changed, 1)
        self.assertEqual(app.calls, 2)
        self.assertFalse(client.journal.exists())
