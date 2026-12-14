"""A developer controls when to generate labels and when to publish them."""

from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import httpx

from redrag.sdk import Catalog, LocalError
from redrag.sdk.inventory import minimal_inventory
from redrag.sdk.linked import LinkedProject
from redrag.sdk.local_labels import local_labels
from redrag.sdk.questions import drafts
from test_guided_evidence import NormalApp


class PreviewAppTests(unittest.TestCase):
    def setUp(self):
        self.project = LinkedProject.__new__(LinkedProject)
        self.project._device = NormalApp().device
        self.project._request = Mock()

    def test_preview_before_question_or_login_with_allowlisted_metadata(self):
        sources = [
            dict(doc_id="doc", version="v1", text="unshared source", filename=r"C:\private\안내.pdf",
                 summary="행사 시간", category="안내", is_allowed=True, details="not a display value"),
            SimpleNamespace(page_content="not shared", metadata=dict(
                doc_id="doc", version="v2", title="새 안내", description="행사 장소",
                summary="ignored summary", group="공연", category="ignored category")),
        ]
        result = self.project.preview_app(
            sources, project_metadata={"name": "도우미", "description": "공연 안내", "framework": "python",
                                       "authors": ["private author"], "urls": {"home": "https://example.org"}},
            settings={"model_id": "model", "retriever_id": "search", "private": "unshared setting"},
        )
        self.assertEqual(result["app"], dict(name="도우미", description="공연 안내", model="model",
                                             retriever="search", framework="python"))
        self.assertEqual(result["documents"], [
            dict(doc_id="doc", version="v1", title="안내.pdf", description="행사 시간", group="안내"),
            dict(doc_id="doc", version="v2", title="새 안내", description="행사 장소", group="공연"),
        ])
        self.assertEqual(len(drafts(result)), 6)
        for value in ("private", "ignored", "is_allowed", "unshared", "not shared", "example.org"):
            self.assertNotIn(value, json.dumps(result))
        previous = self.project.preview_inventory(Catalog(sources), include_metadata=True)
        self.assertEqual(previous["profile"], result["profile"])
        self.assertEqual(previous["documents"][0], dict(doc_id="doc", version="v1", title="", description="", group=""))
        self.project._request.assert_not_called()

    def test_no_implicit_code_or_file_lookup_and_no_silent_group_choice(self):
        docs = [dict(doc_id="doc", version="v1", chunk_id=str(i), text="text", category=str(i)) for i in (1, 2)]
        with self.assertRaisesRegex(LocalError, "conflicting_chunk_metadata"):
            self.project.preview_app(docs)
        with self.assertRaises(LocalError):
            self.project.preview_app(docs[:1], project_metadata="pyproject.toml")
        self.assertFalse(any(self.project.preview_app(docs[:1])["app"].values()))
        self.project._request.assert_not_called()


class LocalSummaryTests(unittest.TestCase):
    def setUp(self):
        self.preview = minimal_inventory("a" * 64, [("doc", "v1"), ("doc", "v2")])
        self.preview["app"]["name"] = "unchanged-app"
        self.preview["documents"][0]["title"] = "other-version"
        self.preview["documents"][1]["title"] = "unchanged-title"
        self.excerpt = "옥상 정원의 위치를 안내합니다."
        self.kwargs = dict(document=("doc", "v2"), excerpt=self.excerpt, groups=("이용 안내", "공지"))
        self.good = {"description": "옥상 정원 위치", "group": "이용 안내"}

    def test_sends_only_selected_excerpt_and_options_and_keeps_existing_fields(self):
        before = deepcopy(self.preview)

        def respond(request):
            self.assertEqual(str(request.url), "http://127.0.0.1:11999/api/chat")
            payload = json.loads(request.content)
            self.assertEqual(payload["messages"][-1]["content"], self.excerpt)
            self.assertEqual(payload["format"]["required"], ["description", "group"])
            self.assertEqual(payload["format"]["properties"]["group"]["enum"], ["", "이용 안내", "공지"])
            self.assertFalse(payload["stream"])
            for hidden in (before["profile"], "unchanged", "other-version", '"v2"'):
                self.assertNotIn(hidden, request.content.decode())
            return httpx.Response(200, json={"done": True, "message": {"role": "assistant",
                                                                       "content": json.dumps(self.good)}})

        test_client = httpx.Client(transport=httpx.MockTransport(respond))
        with patch("redrag.sdk._ollama.httpx.Client", return_value=test_client) as client:
            result = local_labels(self.preview, **self.kwargs, port=11999)
        self.assertFalse(client.call_args.kwargs["trust_env"])
        self.assertFalse(client.call_args.kwargs["follow_redirects"])
        self.assertEqual(before, self.preview)
        before["documents"][1].update(self.good)
        self.assertEqual(result, before)

    def test_app_does_not_change_documents_or_existing_name(self):
        with patch("redrag.sdk.local_labels.structured_reply", return_value={"description": "공연 안내"}) as call:
            result = local_labels(self.preview, excerpt="공연을 소개하는 챗봇입니다.")
            self.assertEqual(result["app"]["name"], "unchanged-app")
            self.assertEqual(result["app"]["description"], "공연 안내")
            self.assertEqual(result["documents"], self.preview["documents"])
            self.assertEqual(local_labels(result, excerpt="이미 채운 칸"), result)
            self.assertEqual(call.call_count, 1)

    def test_do_not_call_model_for_missing_document_ineligible_excerpt_or_unbounded_options(self):
        with patch("redrag.sdk._ollama.httpx.Client") as client:
            for bad in [dict(document=("doc", "v3")), dict(document=("doc",)), dict(groups=("공지", "공지 ")),
                        dict(groups=["공지"] * 13), dict(document=None), dict(excerpt=""), dict(excerpt="a" * 1201),
                        dict(excerpt="user@example.org"), dict(excerpt="api_key=example"),
                        dict(model="sample:cloud"), dict(port=True)]:
                with self.subTest(change=tuple(bad)), self.assertRaises(LocalError):
                    local_labels(self.preview, **dict(self.kwargs, **bad))
            client.assert_not_called()

    def test_wrong_fields_and_unknown_group_never_go_into_a_preview(self):
        for reply in (None, {}, dict(self.good, group="다른 그룹"), dict(self.good, is_allowed=True),
                      dict(self.good, title="replace"), dict(self.good, description="name@example.org"),
                      dict(self.good, description="x" * 241)):
            with patch("redrag.sdk.local_labels.structured_reply", return_value=reply), self.assertRaises(LocalError):
                local_labels(self.preview, **self.kwargs)
            self.assertEqual(self.preview["documents"][1]["description"], "")

    def test_ambiguous_or_partial_reply_is_discarded(self):
        for reason, text in [("stop", '{"description":"one","description":"two","group":""}'),
                             ("length", json.dumps(self.good)), ("stop", "x" * 25000)]:
            reply = {"done": True, "done_reason": reason, "message": {"role": "assistant", "content": text}}
            test_client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply)))
            with patch("redrag.sdk._ollama.httpx.Client", return_value=test_client), self.assertRaises(LocalError):
                local_labels(self.preview, **self.kwargs)
