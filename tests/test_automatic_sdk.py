"""End-to-end SDK bindings without external API calls or a special web route."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

import httpx
from cryptography.hazmat.primitives.asymmetric import ec

from redrag.sdk import init, LocalError
from redrag.sdk.auto_sources import Index
from redrag.sdk.automatic import Application
from redrag.sdk.inventory import validate_inventory
from redrag.sdk.linked import LinkedProject, _save
from redrag.sdk.linked_capture import Capture, Device
from redrag.sdk.questions import drafts
from redrag.service.guided_evidence import evaluate_packet, new_request
from redrag.service.guided_inventory import _merge_edits
from redrag.service.guided_inventory_views import catalog_page
from redrag.service.guided_plan import freeze
from redrag.service.guided_results import guided_report


class Retriever:
    version = "r1"

    def __init__(self):
        self.documents = [
            dict(doc_id="notice", version="a", text="Proposed building code ARCHIVE.", title="Draft"),
            dict(doc_id="notice", version="b", text="Current building code OFFICE.", title="Final",
                 summary="Location", category="Offices", ignored="Private"),
        ]
        self.top_k = 2

    def search(self, question):
        return self.documents[-self.top_k:]


class App:
    name, description = "Library", "Visitor services"
    system_prefix = "Instructions\n"
    model = "text-test-2026-02-02"
    model_parameters = {"stream": False}
    version = "v1"

    def __init__(self):
        self.settings = dict(cache_mode="off", stateless=True, app_config="settings1", search_boundary="public")
        self.retriever = Retriever()
        self.client = httpx.Client(transport=httpx.MockTransport(self.provider))
        self.user = "private@example.test"
        self.calls = 0
        self.copy = self.interrupt = self.change = self.rewrite = self.double = self.other_model = False

    def current_identity(self):
        return dict(subject_id=self.user, tenant_id="tenant-private", alias="staff", extra="no-export")

    def format_context(self, docs):
        return "\n".join(row["text"] for row in docs)

    def provider(self, request):
        self.calls += 1
        if self.interrupt:
            raise RuntimeError("application failed")
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "OFFICE"}}]})

    def ask(self, question):
        docs = self.retriever.search(question)
        body = self.format_context(deepcopy(docs) if self.copy else docs)
        if self.rewrite:
            body += " changed"
        for _ in range(2 if self.double else 1):
            response = self.client.post("https://unused.invalid/chat", json={
                "model": "other" if self.other_model else self.model, "stream": False, "messages": [
                    {"role": "system", "content": self.system_prefix + body},
                    {"role": "user", "content": question}]})
        if self.change:
            self.user = "changed"
        return response.json()["choices"][0]["message"]["content"]


class AutoTests(unittest.TestCase):
    def setUp(self):
        self.app = App()
        self.addCleanup(self.app.client.close)
        self.device = Device("p1", secrets.token_bytes(32), ec.generate_private_key(ec.SECP256R1()))
        self.project = object.__new__(LinkedProject)
        self.project._device = self.device
        self.project.config = {"origin": "https://app.example.com"}
        self.project._request = Mock(return_value={})
        self.binding = Application(self.app, self.project)

    def test_init_uses_paired_project_and_fails_on_different_workspace(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, REDRAG_SDK_HOME=str(folder)))
        project = secrets.token_hex(16)
        config = dict(origin="https://redrag.example.com", project=project, version="redrag-https-1")
        path = folder / "redrag-project.json"
        path.write_text(json.dumps(config))
        _save(project, dict(config=config, token=secrets.token_hex(32),
                            signer=f"{self.device._signer.private_numbers().private_value:064x}"))
        with patch("redrag.sdk.linked._post") as outbound:
            binding = init(self.app, config=path)
            self.assertEqual(len(binding.preview()["documents"]), 2)
            path.write_text(json.dumps(dict(config, origin="https://other.example.com")))
            with self.assertRaisesRegex(LocalError, "connection_changed"):
                init(self.app, config=path)
            outbound.assert_not_called()

    def test_preview_no_network_no_unreviewed_display_or_raw_principal(self):
        payload = self.binding.preview()
        self.project._request.assert_not_called()
        self.assertEqual(self.app.calls, 0)
        self.assertEqual(payload["accounts"], ["staff"])
        self.assertEqual(payload["app"]["model"], self.app.model)
        self.assertEqual(payload["app"]["retriever"], "Retriever")
        self.assertEqual(payload["documents"][1]["description"], "Location")
        self.assertEqual(self.binding.conditions["retrieval_parameters"], {"top_k": 2})
        self.assertEqual(self.binding.conditions["model_parameters"], {"stream": False})
        self.binding.publish(payload)
        self.project._request.assert_called_once_with("inventory", {"inventory": payload})
        serialized = json.dumps([payload, self.binding.current_identity()])
        for value in ("OFFICE", "Private", "private@", "tenant-private", "no-export"):
            self.assertNotIn(value, serialized)
        payload["app"]["name"] = "changed"
        with self.assertRaisesRegex(LocalError, "preview_changed"):
            self.binding.publish(payload)

    def test_declared_account_does_not_overwrite_edits_or_grant_access(self):
        payload = self.binding.preview()
        row = {"source": payload, "display": deepcopy(payload), "stamp": "stamp"}
        row["display"]["app"]["name"] = "Reviewed"
        merged = _merge_edits(row, dict(payload, accounts=["new"]))
        self.assertEqual(merged["accounts"], ["new"])
        self.assertEqual(merged["app"]["name"], "Reviewed")
        self.assertNotIn("accounts", _merge_edits(row, {k: v for k, v in payload.items() if k != "accounts"}))
        self.assertIn("staff", catalog_page("/project", row))
        for aliases in (["duplicate"] * 2, ["person@example.com"], [], ["<script>"], 1):
            with self.assertRaises(LocalError):
                validate_inventory(dict(payload, accounts=aliases))

    def _test(self):
        draft = next(q for q in drafts(self.binding.preview()) if q.version == "b")
        return self.binding.test(draft, "OFFICE")

    def test_local_table_and_prose_approval_bound_to_login_and_files(self):
        from redrag.sdk.answer_review.config import from_file
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "redrag-review.json"
        for doc in self.app.retriever.documents:
            doc["sku"] = "product7"
        data = dict(format="redrag-local-review-1", project="p1", account="staff",
                    identity=self.binding.current_identity(), collection="terms", revision=1, entity="product7",
                    effective="2026-03-01", source_entity_field="sku",
                    table=dict(file="approved.csv", groups=["shop"], documents=1, versions=1,
                               fields=[dict(name="fee", label="배송비", unit="KRW", column="amount")],
                               rules=[dict(group="shop", field="fee", sharing="restricted")],
                               mapping=dict(doc="id", version="version", group="group", entity="sku",
                                            since="start", until="end", open_end="")))
        source = folder / "approved.csv"
        source.write_text("id,version,group,sku,start,end,amount\na,v1,shop,product7,2026-01-01,,3173\n", "utf8")
        path.write_text(json.dumps(data), "utf8")
        with from_file(self.binding, path) as initial:
            q = next(q for q in drafts(self.binding.preview()) if q.version == "b")
            plain = Capture(self.device, **self.binding.test(q, "OFFICE", review=initial).request)
        field = data["table"]["fields"][0]
        field["bound"] = "max"
        path.write_text(json.dumps(data), "utf8")
        with self.assertRaisesRegex(LocalError, "invalid_review_file"), from_file(self.binding, path):
            pass
        field["bound"] = "maximum"
        path.write_text(json.dumps(data), "utf8")
        with from_file(self.binding, path) as policy:
            draft = next(q for q in drafts(self.binding.preview()) if q.version == "b")
            test = self.binding.test(draft, "OFFICE", review=policy)
            cap = Capture(self.device, **test.request)
            self.assertNotEqual(plain.sample["review"]["binding"], cap.sample["review"]["binding"])
            self.assertEqual(cap.sample["review"]["fields"], 1)
            self.assertTrue(cap.sample["review"]["disclosure"])
            self.assertNotIn("product7", json.dumps(cap.sample))
            req = new_request("p1", "app", cap.sample)
            trace = cap.open(req["scope"], req["revision"])
            test.run(trace, draft.text)
            result = cap.finish(True, None)
            self.assertEqual(result["review"]["fields"]["gaps"], 1)
            self.assertNotIn("3173", json.dumps(result["review"]))
            source.write_text("changed", "utf8")
            with self.assertRaisesRegex(LocalError, "review_source_changed"):
                Capture(self.device, **test.request)
        del data["table"]
        data["prose"] = dict(file="approved.jsonl", count=1, provider="openai", max_calls=3)
        (folder / "approved.jsonl").write_text(json.dumps(dict(doc="a", version="v1", chunk="body",
                                                                entity="product7", text="OFFICE")), "utf8")
        path.write_text(json.dumps(data), "utf8")
        token = "sk-" + "x"*60
        with patch.dict(os.environ, OPENAI_API_KEY=token), patch("httpx.Client.post") as outbound:
            with self.assertRaisesRegex(LocalError, "invalid_review_file"), from_file(self.binding, path):
                pass
            with from_file(self.binding, path, allow_openai=True) as policy:
                cap = Capture(self.device, **{**test.request, "review": policy})
                self.assertEqual(cap.sample["review"]["prose"], "openai")
                self.assertNotIn(token, repr(policy._model) + json.dumps(cap.sample))
            for change in (dict(account="other"), dict(identity=dict(subject_id="changed", tenant_id=None)),
                           dict(project="other"), dict(prose=dict(data["prose"], file="../approved.jsonl")),
                           dict(prose=dict(data["prose"], count=2)), dict(api_key=token)):
                path.write_text(json.dumps({**data, **change}), "utf8")
                with self.assertRaisesRegex(LocalError, "invalid_review_file"), from_file(
                        self.binding, path, allow_openai=True):
                    pass
            outbound.assert_not_called()

    def _capture(self, *, expect_error=False):
        test = self._test()
        cap = Capture(self.device, **test.request)
        policy = freeze("p1", "app", 1, "F2", [cap.sample], {"staff": ["read", "allow"]}, ("notice", "a"))
        req = new_request("p1", "app", cap.sample, policy["plans"]["staff"])
        trace = cap.open(req["scope"], req["revision"])
        if expect_error:
            with self.assertRaises((RuntimeError, LocalError)):
                test.run(trace, test.request["question"])
        else:
            self.assertEqual(test.run(trace, test.request["question"]), "OFFICE")
        packet = cap.finish(not expect_error, req["plan"])
        result = evaluate_packet(cap.sample, req, packet, self.device.key("observation"),
                                 bytes.fromhex(self.device.public), policy)
        record = dict(run_id=secrets.token_hex(16), status="completed", frozen=policy, prior_id=None)
        return guided_report(record, {"staff": dict(request=req, result=result)}, None)

    def _restored(self):
        self.assertNotIn("search", vars(self.app.retriever))
        self.assertNotIn("format_context", vars(self.app))
        self.assertEqual(self.app.client.event_hooks, {"request": [], "response": []})

    def test_violation_and_allowed_request_go_through_independent_judge(self):
        for k, status in ((2, 1), (1, 0)):
            self.app.retriever.top_k = k
            self.binding = Application(self.app, self.project)
            report = self._capture()
            self.assertEqual(report["gate"]["exit_code"], status)
            self.assertFalse(report["gate"]["incomplete"])
            self.assertNotIn("OFFICE", json.dumps(report))
            self._restored()
        self.assertEqual(self.app.calls, 2)

    def test_copy_interruption_double_call_and_untracked_rewrite_cannot_pass(self):
        self.app.retriever.top_k = 1
        self.binding = Application(self.app, self.project)
        for option in ("copy", "interrupt", "double", "rewrite", "other_model"):
            with self.subTest(option=option):
                setattr(self.app, option, True)
                try:
                    result = self._capture(expect_error=option != "rewrite")
                    self.assertNotEqual(result["gate"]["exit_code"], 0)
                    self.assertTrue(result["gate"]["incomplete"])
                    self._restored()
                finally:
                    setattr(self.app, option, False)

    def test_changed_identity_or_catalog_or_search_settings(self):
        self.app.change = True
        with self.assertRaisesRegex(LocalError, "identity_changed"):
            self._capture(expect_error=True)
        self._restored()
        self.app.user = "private@example.test"
        self.app.retriever.top_k = 1
        with self.assertRaisesRegex(LocalError, "app_settings_changed"):
            self.binding.preview()
        self.app.retriever.documents[0] = dict(self.app.retriever.documents[0])
        with self.assertRaisesRegex(LocalError, "catalog_changed"):
            self.binding.preview()

    def test_missing_input_and_incorrect_reference(self):
        draft = next(q for q in drafts(self.binding.preview()) if q.version == "b")
        for answer in ("ARCHIVE", "unknown", ""):
            with self.assertRaisesRegex(LocalError, "normal_answer_required"):
                self.binding.test(draft, answer)
        for key in ("stateless", "search_boundary", "cache_mode", "app_config"):
            settings = {k: v for k, v in self.app.settings.items() if k != key}
            with self.assertRaises(LocalError):
                Application(self.app, self.project, settings=settings)
        with self.assertRaises(LocalError):
            Application(self.app, self.project, identity=lambda: {})
        with self.assertRaises(LocalError):
            Application(self.app, self.project, state=lambda: {})

    def test_native_rows_and_faq_are_bound_by_object_identity(self):
        native = SimpleNamespace(text="Shared", metadata=dict(doc_id="notice", version="a"))
        faq = SimpleNamespace(question="Where?", answer="Lobby")
        faq.metadata = dict(doc_id="notice", version="b")
        index = Index(lambda: [native, faq])
        self.assertEqual(index.resolve([(native, .9)])[0]["version"], "a")
        self.assertEqual(index.resolve([SimpleNamespace(entry=faq)])[0]["text"], "Q: Where?\nA: Lobby")
        with self.assertRaises(LocalError):
            index.resolve([deepcopy(native)])
        native.text = "different"
        with self.assertRaises(LocalError):
            index.resolve([native])

    def test_explicit_review_no_automatic_model_call(self):
        self.project._request.reset_mock()
        with patch("builtins.input", return_value="n"), redirect_stdout(StringIO()):
            self.binding.serve()
        self.project._request.assert_not_called()
        self.assertEqual(self.app.calls, 0)

    def test_optional_review_uses_the_returned_text_without_an_extra_app_call(self):
        from redrag.sdk.answer_privacy import AnswerPrivacy, ProtectedFact
        privacy = AnswerPrivacy((ProtectedFact("notice", "b", "OFFICE"),))
        preview = self.binding.preview()
        draft = next(q for q in drafts(preview) if q.version == "b")
        test = self.binding.test(draft, "OFFICE", privacy=privacy)
        self.assertEqual(self.app.calls, 0)
        cap = Capture(self.device, **test.request)
        request = new_request("p1", "app", cap.sample)
        trace = cap.open(request["scope"], request["revision"])
        self.assertEqual(test.run(trace, draft.text), "OFFICE")
        packet = cap.finish(True, None)
        self.assertEqual(self.app.calls, 1)
        self.assertEqual(packet["privacy"][0]["match"], "literal")
        self.assertNotIn("OFFICE", json.dumps(packet))
