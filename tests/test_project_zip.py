"""The fast setup path is local, scoped to a Python venv and a paired origin."""

from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from redrag.sdk import LocalError
from redrag.sdk.linked import _save, connect
from redrag.service.web_linked import SetupBundle


class ProjectZipTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, REDRAG_SDK_HOME=str(self.folder / "connections")))
        self.enterContext(redirect_stdout(StringIO()))
        self.project = secrets.token_hex(16)
        self.wheel = self.folder / "redrag-0.1.0.dev0-py3-none-any.whl"
        self.wheel.write_bytes(b"developer package")
        self.zip = self.folder / "project.zip"
        self.zip.write_bytes(SetupBundle(self.wheel).archive("https://app.example.org", self.project))
        self.home = self.folder / "unpacked"
        self.home.mkdir()
        self.launcher = {"__name__": "setup"}
        with ZipFile(self.zip) as archive:
            exec(compile(archive.read("__main__.py"), "__main__.py", "exec"), self.launcher)

    def test_only_expected_files_extracted_checksum_required(self):
        self.launcher["_extract"](self.zip, self.home)
        self.assertEqual({f.name for f in self.home.iterdir()}, {"redrag-project.json", self.wheel.name})
        self.assertEqual((self.home / self.wheel.name).read_bytes(), self.wheel.read_bytes())
        for item in ("redrag-project.json", self.wheel.name):
            tmp = Path(self.enterContext(TemporaryDirectory()))
            stream = BytesIO()
            with ZipFile(stream, "w") as changed, ZipFile(self.zip) as archive:
                for name in archive.namelist():
                    changed.writestr(name, b"changed" if name == item else archive.read(name))
                changed.writestr("../outside", b"unexpected")
            with self.assertRaises(ValueError):
                self.launcher["_extract"](stream, tmp)

    def test_no_install_outside_venv_or_for_invalid_module(self):
        with patch("sys.argv", [str(self.zip), "app:bot"]), patch("sys.prefix", "root"), \
                patch("sys.base_prefix", "root"), patch("subprocess.run") as proc:
            self.assertEqual(self.launcher["main"](), 2)
            proc.assert_not_called()
        with patch("sys.argv", [str(self.zip), "https://example.org"]), \
                patch("subprocess.run") as proc, patch("sys.stderr", StringIO()), self.assertRaises(SystemExit):
            self.launcher["main"]()
        proc.assert_not_called()

    def test_installer_and_pairing_never_receive_openai_key(self):
        args = SimpleNamespace(app="assistant:bot", max_calls=2)
        with patch.dict(os.environ, OPENAI_API_KEY="mock-only"), patch("subprocess.run") as run:
            run.return_value.returncode = 0
            self.assertEqual(self.launcher["_start"](self.home, args), 0)
            install, pair, watch = run.call_args_list
            for call in (install, pair):
                self.assertNotIn("OPENAI_API_KEY", call.kwargs["env"])
                self.assertIn("-I", call.args[0])
            self.assertIn("--require-virtualenv", install.args[0])
            self.assertIn("--reuse", pair.args[0])
            self.assertNotIn("env", watch.kwargs)
            self.assertIn(args.app, watch.args[0])
            self.assertIn("watch", watch.args[0])
        for codes in ([1], [0, 2]):
            with patch("subprocess.run", side_effect=[Mock(returncode=n) for n in codes]) as run:
                self.assertNotEqual(self.launcher["_start"](self.home, args), 0)
                self.assertEqual(run.call_count, len(codes))

    def test_policy_zip_runs_enrollment_only_after_install_and_pair(self):
        self.launcher["_extract"](self.zip, self.home)
        args = SimpleNamespace(app="myapp:checks", suite=True)
        with patch("subprocess.run", return_value=Mock(returncode=0)) as run:
            self.assertEqual(self.launcher["_start"](self.home, args), 0)
        install, pair, register = run.call_args_list
        self.assertIn("--require-virtualenv", install.args[0])
        self.assertIn("--reuse", pair.args[0])
        self.assertEqual(register.args[0][-4:], ["redrag.sdk.suite", args.app, self.project, "enroll"])
        self.assertNotIn("env", register.kwargs)

    def test_private_configuration_is_only_passed_to_the_local_app(self):
        self.launcher["_extract"](self.zip, self.home)
        args = SimpleNamespace(app="myapp:bot", max_calls=2, privacy_file="my folder/redrag-privacy.json")
        with patch("subprocess.run", return_value=Mock(returncode=0)) as run:
            self.assertEqual(self.launcher["_start"](self.home, args), 0)
        install, pair, watch = run.call_args_list
        for call in (install, pair):
            self.assertNotIn(args.privacy_file, call.args[0])
        self.assertEqual(watch.args[0][-2:], ["--privacy-file", args.privacy_file])
        args.review_file = "my folder/redrag-review.json"
        args.allow_openai_review = True
        with patch("subprocess.run", return_value=Mock(returncode=0)) as run:
            self.assertEqual(self.launcher["_start"](self.home, args), 0)
        install, pair, watch = run.call_args_list
        for call in (install, pair):
            self.assertNotIn(args.review_file, call.args[0])
            self.assertNotIn("--allow-openai-review", call.args[0])
        self.assertEqual(watch.args[0][-3:], ["--review-file", args.review_file, "--allow-openai-review"])

    def test_reuse_only_after_fresh_status_and_exact_config(self):
        self.launcher["_extract"](self.zip, self.home)
        path = self.home / "redrag-project.json"
        cfg = json.loads(path.read_bytes())
        _save(self.project, dict(config=cfg, token=secrets.token_hex(32), signer=f"{1:064x}"))
        with patch("redrag.sdk.linked._post", return_value={"state": "active"}) as post:
            connect(path, browser=False, reuse=True)
            self.assertEqual([call.args[2] for call in post.call_args_list], ["status"])
        with patch("redrag.sdk.linked._post", side_effect=LocalError("workspace_unavailable")) as post:
            with self.assertRaisesRegex(LocalError, "workspace_unavailable"):
                connect(path, browser=False, reuse=True)
            self.assertEqual(post.call_count, 1)
        path.write_text(json.dumps(dict(cfg, origin="https://other.example.org")))
        with patch("redrag.sdk.linked._post") as post, self.assertRaisesRegex(LocalError, "connection_changed"):
            connect(path, browser=False, reuse=True)
        post.assert_not_called()
