"""Configuration boundaries, not proof that an HTTP connection is safe."""

import unittest

from redrag.service.settings import DeploymentSettings, DeploymentSettingsError
from support.local_endpoint import local_fixture_url


class DeploymentSettingsTests(unittest.TestCase):
    def test_valid_https_target_and_unrelated_environment(self):
        settings = DeploymentSettings.from_env({
            "REDRAG_TARGET_URL": "https://rag.example.com:443/query",
            "PATH": "irrelevant",
        })
        self.assertEqual(settings.target_url, "https://rag.example.com:443/query")

    def test_deployment_rejects_local_http_and_nonpublic_literal_addresses(self):
        invalid = (
            "http://127.0.0.1:8000/query",
            "https://localhost/query",
            "https://service.local/query",
            "https://127.0.0.1/query",
            "https://10.0.0.1/query",
            "https://169.254.169.254/query",
            "https://100.64.0.1/query",
            "https://224.0.0.1/query",
            "https://[::1]/query",
            "https://[::ffff:127.0.0.1]/query",
            "https://[ff02::1]/query",
            "https://rag.example.com:8443/query",
        )
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(DeploymentSettingsError):
                DeploymentSettings.from_env({"REDRAG_TARGET_URL": url})

    def test_local_test_helper_does_not_change_deployment_policy(self):
        url = local_fixture_url("http://127.0.0.1:8000/query")
        with self.assertRaises(DeploymentSettingsError):
            DeploymentSettings(target_url=url)
        with self.assertRaises(ValueError):
            local_fixture_url("http://example.com/query")

    def test_dev_switch_cannot_override_deployment_policy(self):
        for key in ("REDRAG_ALLOW_LOCAL", "REDRAG_ENV", "redrag_allow_local"):
            for url in ("http://127.0.0.1:8000/query", "https://rag.example.com/query"):
                with self.subTest(key=key, url=url), self.assertRaises(DeploymentSettingsError):
                    DeploymentSettings.from_env({"REDRAG_TARGET_URL": url, key: "true"})

    def test_bad_or_sensitive_url_is_rejected_without_echoing_value(self):
        invalid = (
            "https://secret@example.com/query", "https://example.com/?token=secret",
            "https://example.com/#secret", "https://example.com:99999/query",
            "https://example.com/\nsecret", "https://example.com\\secret",
            "https://127.1/query", "https://0x7f.1/query", "https://[::1%25secret]/query",
        )
        for url in invalid:
            with self.subTest(url=url):
                with self.assertRaises(DeploymentSettingsError) as caught:
                    DeploymentSettings(target_url=url)
                self.assertNotIn("secret", str(caught.exception))

    def test_missing_target_is_an_error(self):
        with self.assertRaises(DeploymentSettingsError):
            DeploymentSettings.from_env({})

    def test_settings_repr_does_not_print_the_target(self):
        self.assertNotIn("private-path", repr(DeploymentSettings("https://rag.example.com/private-path")))


if __name__ == "__main__":
    unittest.main()
