"""Hosted SDK contract using synthetic records, an isolated DB and a simulated TLS proxy."""

from io import BytesIO, StringIO
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import secrets
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient

from deploy.build_sdk import stage
from redrag.sdk import LocalError
from redrag.sdk.linked import LinkedProject, _post, _validate, connect
from redrag.service.deployment import web_application
from redrag.service.ingress import LoopbackTLS, WebIngress
from redrag.service.store import Store, StoreError
from redrag.service.web import create_web
from redrag.service.web_linked import SetupBundle
from redrag.service.web_store import WebStore


ORIGIN = "https://workspace.example.org"
DB = os.environ.get("REDRAG_TEST_DATABASE_URL")


class HostedSDK(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, REDRAG_SDK_HOME=str(self.home)))
        self.project = secrets.token_hex(16)
        self.config = dict(version="redrag-https-1", project=self.project, origin=ORIGIN)
        self.wheel = self.home / "redrag-0.1.0.dev0+sdk.1234567890abcdef-py3-none-any.whl"
        self.wheel.write_bytes(b"test-package")

    def test_distribution_contains_only_sdk_and_required_libraries(self):
        version = stage(self.home)
        self.assertEqual(version, stage(self.home))
        self.assertRegex(version, r"\+sdk\.[0-9a-f]{16}$")
        package = self.home / "src/redrag"
        self.assertTrue((package / "sdk/linked.py").exists())
        self.assertTrue((package / "sdk/answer_privacy.py").is_file())
        self.assertTrue((package / "core/answer_privacy.py").is_file())
        self.assertTrue((package / "sdk/answer_review/linked.py").is_file())
        self.assertTrue((package / "core/answer_review.py").is_file())
        self.assertTrue((package / "core/schemas/v3/field-result.schema.json").is_file())
        self.assertTrue((package / "core/schemas/v2/policy.schema.json").is_file())
        self.assertEqual({path.name for path in (package / "service").iterdir()},
                         {"__init__.py", "settings.py", "ingress.py"})
        self.assertFalse((package / "connector").exists())
        self.assertNotIn("fastapi", (self.home / "pyproject.toml").read_text("utf8"))

    def test_bundle_uses_verified_https_without_embedded_authority(self):
        bundle = SetupBundle(self.wheel)
        with ZipFile(BytesIO(bundle.archive(ORIGIN, self.project))) as archive:
            self.assertEqual(json.loads(archive.read("redrag-project.json")), self.config)
            self.assertNotIn("CERTIFICATE", archive.read("redrag-project.json").decode())
            self.assertIn(self.wheel.name, archive.namelist())
        with patch("redrag.sdk.linked.httpx.Client") as factory:
            client = factory.return_value.__enter__.return_value
            client.post.return_value.status_code = 200
            client.post.return_value.json.return_value = {"state": "pending"}
            self.assertEqual(_post(self.config, secrets.token_hex(32), "status", {}), {"state": "pending"})
            factory.assert_called_once_with(verify=True, trust_env=False, timeout=15, follow_redirects=False)
            self.assertEqual(client.post.call_args.args[0], f"{ORIGIN}/app-link/{self.project}/status")
            self.assertEqual(client.post.call_args.kwargs["headers"]["Origin"], ORIGIN)

    def test_local_and_hosted_configuration_are_not_interchangeable(self):
        _validate(self.config)
        for settings in (
            {"origin": "http://workspace.example.org"}, {"origin": ORIGIN + "/other"},
            {"origin": ORIGIN + "?x"}, {"origin": "https://127.0.0.1:18793"},
            {"origin": "https://user@workspace.example.org"}, {"origin": "https://localhost"},
            {"ca": "-----BEGIN CERTIFICATE-----"}, {"version": "redrag-loopback-1"}, {"token": "unneeded"},
        ):
            with self.subTest(fields=tuple(settings)), self.assertRaises(LocalError):
                _validate({**self.config, **settings})
        with self.assertRaises(ValueError):
            create_web(None, port=18793, ingress=LoopbackTLS(18793), linked_bundle=SetupBundle(self.wheel))
        with self.assertRaises(ValueError):
            create_web(None, port=18793, ingress=WebIngress(ORIGIN),
                       linked_bundle=SetupBundle(self.wheel, "-----BEGIN CERTIFICATE-----"))
        with self.assertRaises(StoreError):
            web_application(SimpleNamespace(ingress=None), None, self.wheel)

    def test_pairing_saves_only_after_approval(self):
        settings = self.home / "redrag-project.json"
        settings.write_text(json.dumps(self.config))
        device_id = secrets.token_hex(16)
        with patch("redrag.sdk.linked._post", side_effect=[{"device": device_id}, {"state": "revoked"}]), \
                redirect_stdout(StringIO()), self.assertRaises(LocalError):
            connect(settings, browser=False)
        with self.assertRaises(LocalError):
            LinkedProject(self.project)
        with patch("redrag.sdk.linked._post", side_effect=[{"device": device_id}, {"state": "active"}]), \
                redirect_stdout(StringIO()) as out:
            connect(settings, browser=False)
        linked = LinkedProject(self.project)
        self.assertEqual(linked.config, self.config)
        self.assertIn(ORIGIN, out.getvalue())
        self.assertNotIn(linked._token, out.getvalue())

    @unittest.skipUnless(DB, "Requires a disposable PostgreSQL database")
    def test_sdk_only_site_download_owner_approval_and_operator_reset(self):
        store = Store(DB)
        store.migrate()
        runtime = SimpleNamespace(store=store, web_port=18001, ingress=WebIngress(ORIGIN), closed=lambda: False)
        app = web_application(runtime, None, self.wheel)

        def client():
            return self.enterContext(TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49150),
                                                headers={"X-Forwarded-Proto": "https", "Origin": ORIGIN},
                                                follow_redirects=False))

        web, other, sdk = client(), client(), client()
        self.assertEqual(web.get("/", headers={"X-Forwarded-Proto": "http"}).status_code, 400)
        self.assertEqual(web.post("/projects", headers={"Origin": "https://elsewhere.example.org"}).status_code, 403)
        name = "site-" + secrets.token_hex(6)
        for browser, username in ((web, name), (other, "other-" + name)):
            password = secrets.token_urlsafe(22)
            response = browser.post("/signup", data=dict(username=username, password=password, confirm=password))
            self.assertEqual(response.status_code, 200)
            self.assertIn("Secure", response.headers["set-cookie"])
        start = web.post("/projects", data={"name": "테스트 프로젝트"}).headers["location"]
        project = start.split("/")[2]
        root = f"/projects/{project}"
        self.assertEqual(web.get(root).headers["location"], start)
        self.assertEqual(other.get(start + "/setup.zip").status_code, 404)
        for path in ("/connections", "/review-policies", "/sdk", "/state-operations"):
            self.assertEqual(web.get(root + path).status_code, 404)
            self.assertNotIn(root + path, web.get(start).text)
        self.assertNotIn("owner_token", web.get("/").text)
        self.assertNotIn("일반 HTTPS 서버 연결", web.get("/guide").text)
        with ZipFile(BytesIO(web.get(start + "/setup.zip").content)) as archive:
            config = json.loads(archive.read("redrag-project.json"))
            self.assertEqual(config, dict(self.config, project=project))
        settings = self.home / "download.json"
        settings.write_text(json.dumps(config))
        device = {}

        def send(config, token, action, fields):
            response = sdk.post(f"/app-link/{project}/{action}", json=fields,
                                headers={"Authorization": "Bearer " + token})
            self.assertEqual(response.status_code, 200)
            if action == "pair":
                device.update(response.json())
                approval = {"device": device["device"]}
                self.assertEqual(other.post(start + "/approve", data=approval).status_code, 404)
                self.assertEqual(web.post(start + "/approve", data=approval).status_code, 303)
            return response.json()

        with patch("redrag.sdk.linked._post", side_effect=send), redirect_stdout(StringIO()):
            connect(settings, browser=False)
        linked = LinkedProject(project)
        self.assertEqual(linked.config, config)
        WebStore(store).reset_password(name, secrets.token_urlsafe(24))
        self.assertEqual(web.get(start).status_code, 303)
        res = sdk.post(f"/app-link/{project}/status", json={}, headers={"Authorization": "Bearer " + linked._token})
        self.assertEqual(res.json()["error"], "device_expired")
