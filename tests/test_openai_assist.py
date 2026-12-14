"""No traffic or real credentials. Inspect the same HTTPX request used by the wheel."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import json
import os
from unittest import TestCase
from unittest.mock import patch

import httpx

from redrag.sdk import LocalError
from redrag.sdk.inventory import minimal_inventory
from redrag.sdk.openai_assist import MODEL, openai_labels, openai_paraphrases
from redrag.sdk.questions import drafts


def answer(value, *, reason="stop", refusal=None):
    content = value if isinstance(value, str) else json.dumps(value)
    return httpx.Response(200, json={"choices": [{"finish_reason": reason, "message": {
        "role": "assistant", "content": content, "refusal": refusal}}]})


class OpenAIInputTests(TestCase):
    def setUp(self):
        self.sample = minimal_inventory("d" * 64, [("room", "v1"), ("room", "v2")])
        self.sample["app"]["name"] = "앱 별칭"
        self.sample["documents"][0].update(title="스터디룸", description="신청 절차. 전송하지 않을 자료")
        self.draft = drafts(self.sample)[0]
        self.proposal = "스터디룸 신청 절차를 알려 주시겠어요?"
        self.key = "local-placeholder-for-mock-only"
        self.enterContext(patch.dict(os.environ, OPENAI_API_KEY=self.key, OPENAI_BASE_URL="https://unused.invalid"))
        self.calls = []

    @contextmanager
    def mock(self, result):
        def handle(request):
            self.calls.append(request)
            if isinstance(result, Exception):
                raise result
            return result

        client = httpx.Client(transport=httpx.MockTransport(handle))
        with patch("redrag.sdk.openai_assist.httpx.Client", return_value=client) as factory:
            yield
        self.assertFalse(factory.call_args.kwargs["trust_env"])
        self.assertFalse(factory.call_args.kwargs["follow_redirects"])

    def check_post(self, key, text):
        self.assertEqual(len(self.calls), 1)
        req = self.calls[0]
        self.assertEqual(str(req.url), "https://api.openai.com/v1/chat/completions")
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.headers["Authorization"], "Bearer " + key)
        body = json.loads(req.content)
        self.assertEqual(body["model"], MODEL)
        self.assertIs(body["store"], False)
        self.assertIs(body["stream"], False)
        self.assertLessEqual(body["max_completion_tokens"], 512)
        self.assertEqual(body["messages"][1:], [{"role": "user", "content": text}])
        for hidden in (self.key, key, self.draft.key, self.sample["profile"], "앱 별칭", "전송하지 않을 자료", '"v2"'):
            self.assertNotIn(hidden, req.content.decode())
        option = body["response_format"]
        self.assertEqual(option["type"], "json_schema")
        self.assertTrue(option["json_schema"]["strict"])
        return option["json_schema"]["schema"]

    def test_one_selected_question_without_catalog_or_credentials_in_body(self):
        with self.mock(answer({"questions": [self.draft.text, self.proposal, self.proposal]})):
            items = openai_paraphrases(self.draft)
        self.assertEqual([x.text for x in items], [self.proposal])
        self.assertEqual(items[0].version, self.draft.version)
        self.assertEqual(self.check_post(self.key, self.draft.text)["required"], ["questions"])

    def test_reviewed_excerpt_only_and_no_overwrite(self):
        before = deepcopy(self.sample)
        text = "동아리 활동을 위한 소모임실입니다."
        with self.mock(answer(dict(description="소모임실", title="활동 안내", group="시설"))):
            new = openai_labels(self.sample, document=("room", "v2"), excerpt=text,
                                groups=("시설", "학사"), api_key="one-session-mock")
        self.assertEqual(before, self.sample)
        self.assertEqual(new["documents"][0], before["documents"][0])
        self.assertEqual(new["documents"][1]["group"], "시설")
        schema = self.check_post("one-session-mock", text)
        self.assertEqual(schema["properties"]["group"]["enum"], ["", "시설", "학사"])

    def test_no_request_without_consent_usable_key_or_valid_content(self):
        with patch("redrag.sdk.openai_assist.httpx.Client") as client:
            with patch.dict(os.environ, OPENAI_API_KEY=""):
                self.assertEqual(len(drafts(self.sample)), 6)
                with self.assertRaisesRegex(LocalError, "openai_key_missing"):
                    openai_paraphrases(self.draft)
            for k in ("", "bad\nheader", "bad key", "한글", "x" * 513):
                with self.assertRaises(LocalError):
                    openai_paraphrases(self.draft, api_key=k)
            for bad in (self.draft.edited("편집한 문장"), replace(self.draft, text="owner@example.org"),
                        replace(self.draft, text=self.key), replace(self.draft, text="a" * 321)):
                with self.assertRaises(LocalError):
                    openai_paraphrases(bad)
            with self.assertRaises(LocalError):
                openai_labels(self.sample, excerpt="owner@example.org")
            self.assertEqual(openai_labels(self.sample, document=("room", "v1"), excerpt="미사용"), self.sample)
            client.assert_not_called()

    def test_refusal_truncation_limit_and_unavailable_are_not_retried(self):
        variants = {"questions": [self.proposal]}
        for result, code in [
            (answer(variants, reason="length"), "invalid_openai_response"),
            (answer(variants, refusal="unavailable"), "invalid_openai_response"),
            (answer('{"questions":[],"questions":[]}'), "invalid_openai_response"),
            (answer("x" * 33000), "invalid_openai_response"),
            (answer({"questions": [self.key]}), "invalid_openai_response"),
            (httpx.Response(302, headers={"Location": "https://unused.invalid"}), "openai_unavailable"),
            (httpx.Response(403, text=self.key), "openai_access_denied"),
            (httpx.Response(429, text=self.key), "openai_limit"),
            (httpx.ReadTimeout(self.key), "openai_unavailable"),
        ]:
            self.calls.clear()
            with self.subTest(code=code), self.mock(result):
                with self.assertRaises(LocalError) as error:
                    openai_paraphrases(self.draft)
                self.assertEqual(str(error.exception), code)
                self.assertEqual(len(self.calls), 1)

    def test_display_fields_are_never_policy_fields(self):
        for wrong in [dict(name="replace", description="소개"), dict(description="소개", allowed=True)]:
            with self.mock(answer(wrong)), self.assertRaises(LocalError):
                openai_labels(self.sample, excerpt="건물 안내")
        self.assertEqual(self.sample["app"]["name"], "앱 별칭")
