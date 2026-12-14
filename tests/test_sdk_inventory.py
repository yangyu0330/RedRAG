"""Opt-in labels never become document provenance, policy, or a source of free text."""

from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from redrag.sdk import Catalog, LocalError
from redrag.sdk.inventory import preview_inventory, validate_inventory
from redrag.sdk.linked import LinkedProject
from redrag.service.guided_inventory import labels_for
from test_guided_evidence import NormalApp


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.app = NormalApp()
        self.project = LinkedProject.__new__(LinkedProject)
        self.project._device = self.app.device
        self.project._request = Mock(return_value={"revision": 1, "confirmed": False})

    def test_explicit_labels_only_no_implicit_send(self):
        self.app.rows[0].update(title="구판", description="정원 위치", notes="internal note", group="안내")
        self.app.rows[1].update(file_name=r"D:\private\정원 안내.pdf", owner="unshared")
        minimal = self.project.preview_inventory(self.app.catalog)
        self.assertFalse(any(minimal["app"].values()))
        self.assertFalse(minimal["documents"][0]["title"])
        shown = self.project.preview_inventory(
            self.app.catalog, include_metadata=True, app={"name": "방문 안내"},
            conditions={"model_id": "model-name", "retriever_id": "finder", "other": "not shared"})
        self.project._request.assert_not_called()
        self.assertEqual(minimal["profile"], shown["profile"])
        self.assertEqual(shown["app"]["model"], "model-name")
        self.assertEqual(shown["app"]["retriever"], "finder")
        self.assertEqual(shown["documents"][1]["title"], "정원 안내.pdf")
        self.assertEqual(shown["documents"][0]["group"], "안내")
        self.assertEqual(self.project.publish_inventory(shown)["revision"], 1)
        self.project._request.assert_called_once_with("inventory", {"inventory": shown})
        for value in ["internal note", "private", "not shared", "unshared", self.app.question, self.app.rows[0]["text"]]:
            self.assertNotIn(value, json.dumps(shown))
        sample = self.app.start("F2", "staff", "v1").sample
        self.assertEqual(len(labels_for({"display": shown}, sample)), 2)
        mismatch = deepcopy(shown)
        mismatch["documents"][0]["version"] = "other"
        self.assertFalse(labels_for({"display": mismatch}, sample))
        self.app.rows[0]["text"] += " Changed."
        with self.assertRaises(LocalError):
            self.project.preview_inventory(self.app.catalog)

    def test_merge_chunk_labels_or_refuse_ambiguity(self):
        first = dict(doc_id="a", version="1", chunk_id="one", text="First", title="정원")
        second = SimpleNamespace(metadata=dict(doc_id="a", version="1", chunk_id="two", description="위치"),
                                 page_content="Second")
        catalog = Catalog([second, first])
        listing = preview_inventory(self.app.device, catalog, include_metadata=True)
        self.assertEqual(listing["documents"], [dict(doc_id="a", version="1", title="정원", description="위치", group="")])
        second.metadata["title"] = "다른 제목"
        with self.assertRaisesRegex(LocalError, "conflicting_chunk_metadata"):
            preview_inventory(self.app.device, catalog, include_metadata=True)

    def test_revalidate_after_manual_edit_out_of_order_and_unexpected_fields(self):
        data = self.project.preview_inventory(self.app.catalog)
        reverse = deepcopy(data)
        reverse["documents"].reverse()
        self.assertEqual(validate_inventory(reverse), data)
        for field, value in [("description", "file/path"), ("group", "a@company.invalid"), ("title", "<>"),
                             ("title", "x" * 101), ("group", "A\u202eB"), ("title", "API_KEY=example"),
                             ("text", "body"), ("title", 1), ("is_allowed", True)]:
            edited = deepcopy(data)
            edited["documents"][0][field] = value
            with self.subTest(field=field), self.assertRaises(LocalError):
                self.project.publish_inventory(edited)
        with self.assertRaises(LocalError):
            self.project.publish_inventory(dict(data, documents=data["documents"] * 2))
        self.project._request.assert_not_called()
