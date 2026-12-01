"""The public proxy boundary must not inherit browser or loopback privileges."""

from types import SimpleNamespace
from contextlib import closing
import unittest

from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from redrag.service.ingress import WebIngress
from redrag.service.web import create_web
from redrag.service.settings import DeploymentSettingsError


class PublicIngressTests(unittest.TestCase):
    def test_explicit_proxy_host_tls_and_origin(self):
        ingress = WebIngress("https://redrag.example.com")
        app = create_web(None, port=8787, ingress=ingress)
        headers = {"X-Forwarded-Proto": "https"}
        # No lifespan/DB is needed to exercise the actual middleware and login
        # page. Authentication and ownership are covered by PostgreSQL tests.
        with closing(TestClient(app, base_url=ingress.origin, client=("127.0.0.1", 32100))) as client:
            self.assertEqual(client.get("/login", headers=headers).status_code, 200)
            for bad in ({}, {"X-Forwarded-Proto": "http"}, {**headers, "Forwarded": "proto=https"},
                        {**headers, "X-Forwarded-Host": "redrag.example.com"}, {**headers, "Host": "evil.example"}):
                self.assertEqual(client.get("/login", headers=bad).status_code, 400)
            for origin in (None, "https://evil.example", "http://redrag.example.com"):
                unsafe = dict(headers)
                if origin: unsafe["Origin"] = origin
                self.assertEqual(client.post("/logout", headers=unsafe).status_code, 403)
            response = client.get("/login", headers=headers)
            self.assertEqual(response.headers["strict-transport-security"], "max-age=86400")
        with closing(TestClient(app, base_url=ingress.origin, client=("198.51.100.4", 32100))) as client:
            self.assertEqual(client.get("/login", headers=headers).status_code, 400)

    def test_duplicate_headers_and_configuration_are_rejected(self):
        ingress = WebIngress("https://redrag.example.com")
        def request(pairs):
            return SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"), headers=Headers(raw=[(a.encode(), b.encode()) for a,b in pairs]))
        base = [("host", "redrag.example.com"), ("x-forwarded-proto", "https")]
        self.assertTrue(ingress.accepts(request(base)))
        for duplicate in base:
            self.assertFalse(ingress.accepts(request(base+[duplicate])))
        for origin in ("http://redrag.example.com", "https://127.0.0.1", "https://redrag.example.com/",
                       "https://redrag.example.com/path", "https://REDRAG.example.com", "https://redrag.example.com:443"):
            with self.subTest(origin=origin), self.assertRaises((ValueError, DeploymentSettingsError)):
                WebIngress(origin)
        with self.assertRaises(ValueError): WebIngress(ingress.origin, "0.0.0.0")

    def test_unexpected_errors_do_not_echo_exception_text(self):
        from redrag.service.api import create_api
        for app in (create_web(None,port=8787),create_api(None)):
            @app.get('/sentinel')
            def sentinel():raise RuntimeError('SYNTHETIC-UPSTREAM-CREDENTIAL-981239')
            with closing(TestClient(app,base_url='http://127.0.0.1:8787',client=('127.0.0.1',40000),raise_server_exceptions=False)) as client:
                response=client.get('/sentinel')
                self.assertIn(response.status_code,(500,503))
                self.assertNotIn('981239',response.text)

    def test_public_api_drain_blocks_ci_launch_but_keeps_reads_available(self):
        from redrag.service.api import create_api
        ingress=WebIngress('https://redrag.example.com')
        app=create_api(None,ingress=ingress,draining=lambda:True)
        with closing(TestClient(app,base_url=ingress.origin,client=('127.0.0.1',40000))) as client:
            headers={'X-Forwarded-Proto':'https'}
            self.assertEqual(client.post('/v1/ci/projects/p/sequence/s/launch',headers=headers).status_code,503)
            self.assertEqual(client.get('/health',headers=headers).status_code,200)
