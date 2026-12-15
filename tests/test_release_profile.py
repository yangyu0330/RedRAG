"""Regression checks for the local Docker Desktop profile of the release image."""

from contextlib import closing, redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from deploy import release
from deploy.m5.prepare import prepare
from redrag.sdk.linked import _validate
from redrag.service.deployment import _loopback_ca, load_runtime, web_application
from redrag.service.ingress import LoopbackProxy, WebIngress
from redrag.service.store import StoreError
from redrag.service.web import create_web
from redrag.service.web_linked import SetupBundle


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.site = release.Release(folder / "release")
        self.enterContext(patch.object(os, "chown", create=True))
        self.enterContext(redirect_stdout(StringIO()))
        self.site.initialize()
        self.root = self.site.home
        self.wheel = folder / "redrag-0.1.0.dev0-py3-none-any.whl"
        self.wheel.write_bytes(b"packaged")
        self.runtime = load_runtime(self.root / "runtime/runtime.json")

    def test_deployment_and_release_services(self):
        self.site.initialize()
        name = self.site.check_profile()
        compose = json.loads((self.root / "compose.json").read_bytes())
        self.assertNotIn("external", compose["networks"]["default"])
        self.assertTrue(compose["networks"]["default"]["ipam"]["config"][0]["subnet"].endswith("/29"))
        services = compose["services"]
        self.assertEqual(set(services), {"db", "worker", "web", "ci", "proxy"})
        self.assertNotIn("docker.sock", str(services))
        self.assertNotIn("network_mode", services["db"])
        self.assertEqual(services["db"]["ports"], ["127.0.0.1:18793:8443"])
        for service in ("worker", "web", "ci", "proxy"):
            spec = services[service]
            self.assertEqual(spec["network_mode"], "service:db")
            self.assertEqual(spec["container_name"], name + "-" + service)
            self.assertNotIn("ports", spec)
            self.assertTrue(spec["read_only"])
            if service != "proxy":
                self.assertEqual(spec["image"], "redrag-product:$" + "{REDRAG_LOCAL_REVISION:?}")
                self.assertEqual(len(spec["volumes"]), 1)
                self.assertTrue(spec["volumes"][0].endswith(":/run/redrag:ro"))
        self.assertEqual(services["web"]["command"], ["serve-web"])
        with self.assertRaises(release.SetupError):
            release.Release(self.root, 18797).initialize()
        (self.root / "compose.env").write_text("COMPOSE_PROFILES=other")
        with self.assertRaises(release.SetupError):
            self.site.check_profile()

    def test_public_host_and_local_config_cannot_mix(self):
        for host, port in (("https://example.org", 18793), ("https://127.0.0.1", True),
                           ("https://127.0.0.1", 443), ("https://127.0.0.1", 65536)):
            with self.assertRaises(ValueError):
                prepare(self.root / "invalid", host, loopback_port=port, tls_port=8443)
        with self.assertRaises(ValueError):
            create_web(None, port=18001, ingress=self.runtime.ingress)
        with self.assertRaises(ValueError):
            create_web(None, port=18001, ingress=self.runtime.ingress, linked_bundle=SetupBundle(self.wheel))
        with self.assertRaises(ValueError):
            create_web(None, port=18001, ingress=WebIngress("https://app.example.com"),
                       linked_bundle=SetupBundle(self.wheel, self.runtime.loopback_ca))
        for raw in (self.root / "certificates/fullchain.pem", self.root / "certificates/privkey.pem"):
            with self.assertRaises(StoreError):
                _loopback_ca(raw.read_bytes())
            with self.assertRaises(StoreError):
                _loopback_ca(self.runtime.loopback_ca.encode() + raw.read_bytes())

    def test_only_local_caddy_can_route_the_service(self):
        ingress = self.runtime.ingress
        self.assertIs(type(ingress), LoopbackProxy)
        self.assertEqual(ingress.origin, self.site.origin)
        def request(headers, peer="127.0.0.1"):
            return SimpleNamespace(client=SimpleNamespace(host=peer), headers=Headers(raw=headers))
        base = [(b"host", b"127.0.0.1"), (b"x-forwarded-proto", b"https")]
        self.assertTrue(ingress.accepts(request(base)))
        self.assertFalse(ingress.accepts(request(base, "10.0.0.1")))
        for extra in (*base, (b"forwarded", b"host=example.org"), (b"x-forwarded-host", b"example.org")):
            self.assertFalse(ingress.accepts(request(base + [extra])))
        app = web_application(self.runtime, None, self.wheel)
        with closing(TestClient(app, base_url=ingress.origin, client=("127.0.0.1", 4000))) as browser:
            self.assertEqual(browser.get("/login").status_code, 400)
            headers = {"Host": "127.0.0.1", "X-Forwarded-Proto": "https"}
            self.assertEqual(browser.get("/login", headers=headers).status_code, 200)
            self.assertEqual(browser.post("/logout", headers={**headers, "Origin": "http://127.0.0.1:18793"}).status_code, 403)

    def test_packaged_wheel_and_only_public_authority_enter_local_bundle(self):
        bundle = SetupBundle(self.wheel, self.runtime.loopback_ca)
        with ZipFile(BytesIO(bundle.archive(self.site.origin, "a" * 32))) as archive:
            config = json.loads(archive.read("redrag-project.json"))
            _validate(config)
            self.assertEqual(config["ca"], (self.root / "certificates/workspace-ca.pem").read_text())
            self.assertEqual(archive.read(self.wheel.name), b"packaged")
            self.assertFalse(any(b"PRIVATE KEY" in archive.read(path) for path in archive.namelist()))

    def test_clean_build_context_and_environment(self):
        with patch.dict(os.environ, OPENAI_API_KEY="test-only", COMPOSE_PROJECT_NAME="other", REDRAG_SDK_HOME="x"), \
                patch("deploy.release.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=b"tar")) as run:
            release.build("1" * 40)
        first, second = run.call_args_list
        self.assertEqual(first.args[0][:3], ("git", "archive", "--format=tar"))
        self.assertEqual(second.kwargs["input"], b"tar")
        for call in (first, second):
            for key in ("OPENAI_API_KEY", "COMPOSE_PROJECT_NAME", "REDRAG_SDK_HOME"):
                self.assertNotIn(key, call.kwargs["env"])
