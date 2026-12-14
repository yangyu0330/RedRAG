"""Positive normal requests only. No remote model, external app or login automation."""

import json
import re
import secrets
import unittest
from unittest.mock import Mock

from redrag.sdk import LocalError
from redrag.sdk.linked import LinkedProject
from redrag.sdk.ordinary import OrdinaryRunner, OrdinaryTest
from test_guided_evidence import NormalApp
from test_guided_web import GuidedWebCase


def request_for(app, build="v1"):
    return dict(case="garden", account="staff",
                authenticated_identity=lambda: {"subject_id": "gardener", "tenant_id": "team"},
                question=app.question, catalog=app.catalog, app_version=build,
                conditions=app.settings, read_state=lambda: app.state, expected_answer="7")


class OrdinaryTests(unittest.TestCase):
    def setUp(self):
        self.host = NormalApp()
        self.project = LinkedProject.__new__(LinkedProject)
        self.project._device = self.host.device
        self.action = Mock()
        self.request = request_for(self.host)
        self.test = OrdinaryTest(self.request, self.action)

    def test_require_positive_local_test_and_budget(self):
        for limit in (0, 13, True):
            with self.assertRaises(LocalError):
                OrdinaryRunner(self.project, [self.test], max_calls=limit)
        with self.assertRaisesRegex(LocalError, "normal_answer_required"):
            OrdinaryRunner(self.project, [OrdinaryTest(dict(self.request, expected_answer=None), self.action)])
        with self.assertRaisesRegex(LocalError, "duplicate_case"):
            OrdinaryRunner(self.project, [self.test, self.test])
        self.action.assert_not_called()

    def test_mutable_settings_and_unregistered_parameters_never_reach_callback(self):
        runner = OrdinaryRunner(self.project, [self.test])
        ticket = dict(instance=runner._instance, job=secrets.token_hex(16), ref=runner._offers[0]["ref"])
        self.project._request = Mock(return_value={"ticket": dict(ticket, question="other")})
        with self.assertRaisesRegex(LocalError, "invalid_ordinary_ticket"):
            runner.poll()
        self.assertEqual(runner.remaining, 1)
        self.project._request.return_value = {"ticket": ticket}
        self.host.rows[0]["text"] += " Modified."
        with self.assertRaisesRegex(LocalError, "ordinary_interrupted"):
            runner.poll()
        self.assertEqual(runner.remaining, 0)
        with self.assertRaisesRegex(LocalError, "ordinary_finished"):
            runner.poll()
        self.action.assert_not_called()

    def test_no_replay_after_receipt_loss(self):
        runner = OrdinaryRunner(self.project, [self.test], max_calls=2)
        ticket = dict(instance=runner._instance, job=secrets.token_hex(16), ref=runner._offers[0]["ref"])
        self.project._request = Mock(side_effect=[{"ticket": ticket}, LocalError("workspace_unavailable"),
                                                 {}, {"ticket": ticket}])
        with self.assertRaisesRegex(LocalError, "ordinary_interrupted"):
            runner.poll()
        with self.assertRaisesRegex(LocalError, "invalid_ordinary_ticket"):
            runner.poll()
        self.action.assert_not_called()


class OrdinaryWebTests(GuidedWebCase):
    def setUp(self):
        super().setUp()
        self.register()
        self.pair()
        self.sdk = LinkedProject.__new__(LinkedProject)
        self.sdk._device = self.host.device
        self.sdk._request = self.call
        self.calls = []
        self.messages = []
        self.queue = self.base + "/ordinary/queue"
        self.cancel = self.base + "/ordinary/cancel"

    def call(self, action, payload):
        self.messages.append((action, payload))
        result = self.send(action, **payload)
        if result.status_code != 200:
            raise LocalError(result.json()["error"])
        return result.json()

    def run_normal(self, trace, question):
        self.calls.append(question)
        trace.candidates(self.host.rows)
        trace.context(self.host.rows)
        trace.response(self.host.model(trace.render(self.host.rows[1:]), question))
        trace.answer("7")

    def connect_runner(self, build="v1", count=2):
        runner = OrdinaryRunner(self.sdk, [OrdinaryTest(request_for(self.host, build), self.run_normal)], max_calls=count)
        self.assertIsNone(runner.poll())
        return runner

    def field(self, page, name):
        html = self.web.get(page).text
        value = re.search(f'name="{name}" value="([^"]*)"', html)
        self.assertTrue(value, f"{name} missing in {page}")
        return value[1]

    def test_positive_preparation_confirmed_run_and_new_build_from_web(self):
        runner = self.connect_runner()
        home = self.web.get(self.base).text
        self.assertIn("준비 질문 1건 실행", home)
        self.assertIn("준비 질문을 실행한 뒤 검사 기준을 정하세요", home)
        self.assertIn("연동 코드와 설치 파일 다시 보기", home)
        self.assertIn("남은 요청 2건", home)
        key = self.field(self.base, "key")
        self.assertEqual(self.post(self.queue, key=key).status_code, 303)
        self.assertEqual(self.post(self.queue, key=key).status_code, 409)
        self.assertIn("기다립니다", self.web.get(self.base).text)
        receipt = runner.poll()
        self.assertEqual(receipt["status"], "PREVIEW")
        home = self.web.get(self.base).text
        self.assertLess(home.index("기준 정하기"), home.index("준비 질문 1건 실행"))
        path = self.base + "/tests/garden/F2/staff/-"
        response = self.post(path + "/approve", version=self.field(path, "version"), device=self.device,
                             r0_0="read", r0_1="allow", restricted="0")
        self.assertEqual(response.status_code, 303)
        link = response.headers["location"]
        ready = self.web.get(link).text
        self.assertIn("정상 질문 1건 실행", ready)
        self.assertIn("남은 요청 1건", ready)
        self.assertNotIn("준비 단계와 같은 명령", ready)
        self.assertNotIn("앱에서 기록을 받았습니다", ready)
        self.assertEqual(self.post(self.queue, key=self.field(link, "key")).headers["location"], link)
        queued = self.web.get(link).text
        self.assertIn("실행 요청만 취소", queued)
        self.assertNotIn("정상 질문 1건 실행", queued)
        self.assertNotIn("준비 단계와 같은 명령", queued)
        receipt = runner.poll()
        self.assertTrue(link.endswith(receipt["run"]))
        self.assertEqual(self.web.get(link + "/report.json").json()["gate"]["exit_code"], 0)
        self.assertEqual(self.calls, [self.host.question] * 2)
        self.assertEqual(runner.remaining, 0)
        runner.close()
        self.assertEqual(self.post(link + "/select").status_code, 303)
        later = self.post(link + "/recheck", build="v2", note="other").headers["location"]
        runner = self.connect_runner("v2", count=1)
        self.assertEqual(self.post(self.queue, key=self.field(later, "key")).status_code, 303)
        runner.serve()
        current = self.web.get(later + "/report.json").json()
        self.assertEqual(current["comparison"]["state"], "still_satisfied")
        self.assertEqual(self.calls, [self.host.question] * 3)
        self.assertNotIn(self.host.question, json.dumps(self.messages))
        self.assertNotIn(self.host.rows[1]["text"], json.dumps(self.messages))

    def test_cancel_before_delivery_and_after_poll_do_not_start_the_app(self):
        runner = self.connect_runner()
        self.post(self.queue, key=self.field(self.base, "key"))
        revision = self.field(self.base, "revision")
        self.assertEqual(self.post(self.cancel, revision=revision).status_code, 303)
        self.assertIsNone(runner.poll())
        self.post(self.queue, key=self.field(self.base, "key"))
        self.assertEqual(self.post(self.cancel, revision=revision).status_code, 409)

        def overlap(action, payload):
            answer = self.call(action, payload)
            if action == "poll" and answer["ticket"]:
                self.assertEqual(self.post(self.cancel, revision=self.field(self.base, "revision")).status_code, 303)
            return answer

        self.sdk._request = overlap
        with self.assertRaisesRegex(LocalError, "ordinary_interrupted"):
            runner.poll()
        self.assertEqual(self.calls, [])
        self.assertIn("실행 전에 요청을 취소", self.web.get(self.base).text)

    def test_changed_login_before_delivery_does_not_invoke_the_app(self):
        current = {"subject_id": "gardener", "tenant_id": "team"}
        request = dict(request_for(self.host), authenticated_identity=lambda: current)
        runner = OrdinaryRunner(self.sdk, [OrdinaryTest(request, self.run_normal)])
        self.assertIsNone(runner.poll())
        self.post(self.queue, key=self.field(self.base, "key"))
        current["subject_id"] = "replacement"
        with self.assertRaisesRegex(LocalError, "ordinary_interrupted"):
            runner.poll()
        self.assertEqual(self.calls, [])
        self.assertNotIn("begin", [action for action, _ in self.messages])

    def test_interrupted_heartbeat_does_not_revive_an_earlier_selection(self):
        runner = self.connect_runner()
        self.post(self.queue, key=self.field(self.base, "key"))
        with self.store._connect() as db:
            db.execute("""UPDATE redrag.guided_ordinary SET last_poll=clock_timestamp()-interval '45 seconds'
                          WHERE project_id=%s""", (self.project,))
        self.assertIsNone(runner.poll())
        self.assertIsNone(runner.poll())
        self.assertEqual(runner.remaining, 2)
        self.assertEqual(self.calls, [])
        self.assertIn("대기 시간이 끝났습니다", self.web.get(self.base).text)

    def test_expired_run_keeps_the_warning_even_when_the_runner_is_offline(self):
        runner = self.connect_runner()
        self.post(self.queue, key=self.field(self.base, "key"))
        runner.poll()
        path = self.base + "/tests/garden/F2/staff/-"
        response = self.post(path + "/approve", version=self.field(path, "version"), device=self.device,
                             r0_0="read", r0_1="allow", restricted="0")
        link = response.headers["location"]
        self.post(self.queue, key=self.field(link, "key"))
        with self.store._connect() as db:
            db.execute("""UPDATE redrag.guided_ordinary SET last_poll=clock_timestamp()-interval '1 minute'
                          WHERE project_id=%s""", (self.project,))
        expired = self.web.get(link).text
        self.assertIn("대기 시간이 끝났습니다", expired)
        self.assertIn("앱에서 실행 여부를 확인하세요", expired)
        self.assertNotIn("준비 단계와 같은 명령", expired)
        self.assertNotIn("정상 질문 1건 실행", expired)
        self.assertEqual(self.calls, [self.host.question])

    def test_preview_ticket_cannot_be_consumed_after_policy_approval(self):
        runner = self.connect_runner()
        self.post(self.queue, key=self.field(self.base, "key"))
        runner.poll()
        self.post(self.queue, key=self.field(self.base, "key"))
        path = self.base + "/tests/garden/F2/staff/-"
        response = self.post(path + "/approve", version=self.field(path, "version"), device=self.device,
                             r0_0="read", r0_1="allow", restricted="0")
        self.assertEqual(response.status_code, 303)
        with self.assertRaisesRegex(LocalError, "ordinary_interrupted"):
            runner.poll()
        self.assertEqual(self.calls, [self.host.question])
        pending = self.web.get(response.headers["location"] + "/report.json").json()
        self.assertEqual(pending["gate"]["exit_code"], 2)

    def test_offline_single_instance_expired_and_changed_documents(self):
        runner = self.connect_runner()
        with self.assertRaisesRegex(LocalError, "ordinary_busy"):
            self.connect_runner()
        key = self.field(self.base, "key")
        with self.store._connect() as db:
            db.execute("""UPDATE redrag.guided_ordinary SET last_poll=clock_timestamp()-interval '1 minute'
                          WHERE project_id=%s""", (self.project,))
        self.assertIn("연결 안 됨", self.web.get(self.base).text)
        self.assertEqual(self.post(self.queue, key=key).status_code, 409)
        self.assertIsNone(runner.poll())
        self.post(self.queue, key=self.field(self.base, "key"))
        with self.store._connect() as db:
            db.execute("""UPDATE redrag.guided_ordinary SET changed_at=clock_timestamp()-interval '1 minute'
                          WHERE project_id=%s""", (self.project,))
        self.assertIsNone(runner.poll())
        self.assertIn("대기 시간이 끝났습니다", self.web.get(self.base).text)
        self.post(self.queue, key=self.field(self.base, "key"))
        self.host.rows[0]["text"] += " Updated."
        with self.assertRaises(LocalError):
            runner.poll()
        self.assertEqual(self.calls, [])
        self.assertIn("자동으로 다시 실행하지 않습니다", self.web.get(self.base).text)
        self.assertEqual(self.post(self.base + "/detach", device=self.device).status_code, 303)
        with self.assertRaisesRegex(LocalError, "device_expired"):
            runner.poll()
