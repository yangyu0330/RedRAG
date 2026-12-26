import re
from unittest.mock import patch

from test_suite_web import SuiteCase

from redrag.service import suite_billing as billing
from redrag.service import suite_team as team
from redrag.service.store import StoreError
from redrag.service.suite_operator import answer


class BillingTests(SuiteCase):
    def test_trial_never_grants_production_quota(self):
        target = self.url + "/billing"
        self.assertIn("시험 결제", self.web.get(target).text)
        fields = {"mode": "sandbox", "amount": "10000", "intent": "create", "order": ""}
        self.assertEqual(self.post(target, **dict(fields, amount="1")).status_code, 409)
        self.assertEqual(self.post(target, **fields).status_code, 303)
        self.assertEqual(self.post(target, **fields).status_code, 409)
        order = re.search('name="order" value="([0-9a-f]{32})"', self.web.get(target).text)[1]
        for _ in range(2):
            self.assertEqual(self.post(target, order=order, intent="simulate").status_code, 303)
        with self.store._connect() as db:
            result = team.usage(db, self.project)
            self.assertIsNotNone(result["sandbox"])
            self.assertFalse(result["paid"])
        self.assertEqual(self.post(target, order=order, intent="simulate-refund").status_code, 303)
        self.assertIn("환불 확인", self.web.get(target).text)
        self.assertEqual(self.post(target, order=order, intent="simulate").status_code, 409)

    def test_only_confirmed_operator_payment_changes_access(self):
        merchant = billing.Merchant("transfer", 23456, "Use the approved test instructions")
        with patch.object(billing, "merchant", return_value=merchant):
            target = self.url + "/billing"
            self.assertEqual(
                self.post(target, mode="transfer", amount="23456", intent="create", order="").status_code, 303
            )
            page = self.web.get(target).text
            key = re.search('name="order" value="([0-9a-f]{32})"', page)[1]
            self.assertNotIn('value="simulate"', page)
            self.assertEqual(self.post(target, order=key, intent="simulate").status_code, 404)
        reference = "test-bank-reference-" + key
        reversal = "test-bank-reversal-" + key
        with self.store._connect() as db:
            for value in (1, 23455):
                with self.assertRaises(StoreError):
                    billing.reconcile(db, self.project, key, value, reference, mode="transfer")
            for _ in range(2):
                billing.reconcile(db, self.project, key, 23456, reference, mode="transfer")
                self.assertTrue(team.usage(db, self.project)["paid"])
            billing.reconcile(db, self.project, key, 23456, reversal, mode="transfer", refund=True)
            self.assertFalse(team.usage(db, self.project)["paid"])
            other = billing.order(db, self.project, merchant)
            for used in (reference, reversal):
                with self.assertRaisesRegex(StoreError, "billing_conflict"):
                    billing.reconcile(db, self.project, other, 23456, used, mode="transfer")
            self.assertNotIn(
                "test-bank-reference",
                str(db.execute("SELECT * FROM redrag.suite_orders WHERE order_id=%s", (key,)).fetchone()),
            )

    def test_ticket_round_trip(self):
        self.post(self.url + "/support", topic="connect", code="failure")
        with self.store._connect() as db:
            key = db.execute(
                "SELECT ticket_id FROM redrag.suite_tickets WHERE project_id=%s", (self.project,)
            ).fetchone()["ticket_id"]
            answer(db, key, "Review setup <demo>")
        self.assertIn("지원 답변 도착", self.web.get(self.url + "/team").text)
        self.assertIn("Review setup &lt;demo&gt;", self.web.get(self.url + "/usage").text)
        self.assertEqual(self.post(self.url + "/close", ticket=key).status_code, 303)
        self.assertIn("종료", self.web.get(self.url + "/usage").text)
        self.assertEqual(self.client.get("/privacy").status_code, 200)
