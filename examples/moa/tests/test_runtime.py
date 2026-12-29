"""Self-contained Windows lifecycle and upstream provenance tests."""

import hashlib
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from runtime import HERE
from workers import ownership


class Upstream(unittest.TestCase):
    def test_git_blobs_from_a7137e7(self):
        blobs = {
            "LICENSE": "93963dee6f60f052f8798ed11e84c091820cdb17",
            "rag_chatbot/__init__.py": "8cd187c5a9d9f062d1c592feeedfdc1565a99c1b",
            "rag_chatbot/chatbot.py": "c0f06066fdac87e8bd4b608bfa2186804c8cbbde",
            "rag_chatbot/embeddings.py": "8199923489aa8b66b70d9c059235c85339860ec2",
            "rag_chatbot/generator.py": "a8d54caff4c8bf28c295d7c0a79e2aff209867cb",
            "rag_chatbot/ingest.py": "58cd68d02d05acdf95e2b0467311697147a947f2",
            "rag_chatbot/vectorstore.py": "f3b2a1b257d682058e3f52b0d9804997aab4ec96",
        }
        for path, ref in blobs.items():
            raw = (HERE / "vendor" / path).read_bytes()
            data = f"blob {len(raw)}\0".encode() + raw
            self.assertEqual(hashlib.sha1(data, usedforsecurity=False).hexdigest(), ref, path)

    @unittest.skipUnless(os.name == "nt", "Windows process group")
    def test_guard_excludes_duplicate_and_closes_own_worker(self):
        with TemporaryDirectory() as tmp:
            with ownership(Path(tmp)) as attach:
                with self.assertRaises(OSError), ownership(Path(tmp)):
                    self.fail("duplicate guard")
                proc = subprocess.Popen(
                    [sys.executable, "-I", "-c", "import time; time.sleep(10)"],
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.addCleanup(proc.wait)
                self.addCleanup(proc.terminate)
                attach(proc)
                self.assertIsNone(proc.poll())
            self.assertIsNotNone(proc.wait(timeout=3))
            with ownership(Path(tmp)):
                pass
