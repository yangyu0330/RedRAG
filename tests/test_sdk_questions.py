"""Normal question planning and optional local wording, without external traffic."""

import json
import unittest
from unittest.mock import Mock, patch

import httpx

from redrag.sdk import LocalError
from redrag.sdk.inventory import minimal_inventory
from redrag.sdk.linked import LinkedProject
from redrag.sdk.local_questions import local_paraphrases
from redrag.sdk.questions import drafts, selected


class QuestionsTests(unittest.TestCase):
    def setUp(self):
        self.inventory = minimal_inventory("c" * 64, [("guide", "v1"), ("guide", "v2")])
        for item in self.inventory["documents"]:
            item.update(title="복지 규정", description="직원 혜택과 신청 절차. 비공개 메모")
        self.first = drafts(self.inventory)[0]

    def test_normal_templates_are_reproducible_and_description_is_not_quoted(self):
        before = drafts(self.inventory)
        self.assertEqual(len(before), 6)
        self.assertEqual(len({item.key for item in before}), 6)
        self.assertEqual(drafts(self.inventory), before)
        self.assertIn("신청 절차", before[0].text)
        self.assertIn("대상", before[2].text)
        self.assertTrue(all("비공개" not in x.text for x in before))
        self.assertEqual(selected(self.inventory, [before[1].key, before[0].key]), (before[1], before[0]))
        self.assertEqual(selected(self.inventory, []), ())
        self.assertNotIn("복지 규정", repr(before))
        self.inventory["profile"] = "e" * 64
        with self.assertRaises(LocalError):
            selected(self.inventory, [before[0].key])

    def test_plan_rebuild_and_local_edit_have_no_execution_effect(self):
        project = LinkedProject.__new__(LinkedProject)
        project._request = Mock(return_value={"inventory": self.inventory, "selected": [self.first.key]})
        self.assertEqual(project.selected_questions(), (self.first,))
        changed = self.first.edited("복지 규정의 신청 기한이 언제인가요?")
        self.assertNotEqual(self.first.key, changed.key)
        self.assertEqual(changed.version, self.first.version)
        project._request.assert_called_once_with("questions", {})
        for bad in (["unrecognized"], [self.first.key] * 2, [["x"]], "other"):
            with self.assertRaises(LocalError):
                selected(self.inventory, bad)
        project._request.return_value["text"] = "untrusted"
        with self.assertRaises(LocalError):
            project.selected_questions()
        with self.assertRaises(LocalError):
            self.first.edited(" ")

    def test_large_list_and_selection_bound(self):
        data = minimal_inventory("a" * 64, [(f"item{i}", "v1") for i in range(128)])
        listing = drafts(data)
        self.assertEqual(len(listing), 384)
        self.assertEqual(len(selected(data, [i.key for i in listing[:12]])), 12)
        with self.assertRaises(LocalError):
            selected(data, [i.key for i in listing[:13]])

    def _call(self, output, code=200):
        def handler(request):
            self.assertEqual(str(request.url), "http://127.0.0.1:11434/api/chat")
            body = json.loads(request.content)
            self.assertEqual(body["messages"][-1]["content"], self.first.text)
            self.assertNotIn("비공개", request.content.decode())
            self.assertNotIn(self.first.key, request.content.decode())
            return httpx.Response(code, json=output)

        http = httpx.Client(transport=httpx.MockTransport(handler))
        with patch("redrag.sdk.local_questions.httpx.Client", return_value=http) as create:
            result = local_paraphrases(self.first)
            self.assertFalse(create.call_args.kwargs["trust_env"])
            self.assertFalse(create.call_args.kwargs["follow_redirects"])
            return result

    def test_optional_local_rewrite_is_bounded_and_deduplicated(self):
        extra = "복지 규정에 따라 어떻게 신청하나요?"
        payload = {"questions": [extra, self.first.text, extra]}
        variants = self._call({"done": True, "message": {"role": "assistant", "content": json.dumps(payload)}})
        self.assertEqual([v.text for v in variants], [extra])
        self.assertEqual(variants[0].kind, "edited")
        with self.assertRaises(LocalError):
            local_paraphrases(variants[0])

    def test_no_redirect_or_invalid_content_as_an_answer(self):
        for content in [None, {"questions": ["다른 주제인가요?"]}, {"questions": [self.first.text]},
                        {"questions": ["복지 규정"]}, {"questions": ["복지 규정이 무엇인가요?"] * 4}]:
            with self.assertRaises(LocalError):
                self._call({"done": True, "message": {"role": "assistant", "content": json.dumps(content)}})
        with self.assertRaisesRegex(LocalError, "local_model_unavailable"):
            self._call({"message": "unavailable"}, code=302)
        for args in [{"port": 0}, {"port": True}, {"model": "example:cloud"}, {"model": "invalid/model"}]:
            with self.assertRaisesRegex(LocalError, "invalid_local_model"):
                local_paraphrases(self.first, **args)
