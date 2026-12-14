"""Initial-state evidence binds only the approved request and observed input."""

from copy import deepcopy
import json
import secrets
import unittest

from redrag.core.source_comparison import capture_start, normalize_start, verify_start


class ReadbackTests(unittest.TestCase):
    def setUp(self):
        self.key = secrets.token_bytes(32)
        self.scope = {"request_id": "new"}
        self.observation = {"scope": self.scope, "receipts": []}
        self.state = dict(data_revision="fixture-data", index_revision="r1", access_revision="access",
                          cache_state="disabled", session_state="new")

    def test_requires_readback_and_keeps_values_local(self):
        with self.assertRaises(ValueError):
            capture_start(self.scope, self.key, lambda: {})
        with self.assertRaises(ValueError):
            capture_start(self.scope, self.key, lambda: dict(self.state, cache_state="unknown"))
        start = capture_start(self.scope, self.key, lambda: self.state)
        proof = start.bind(self.key, self.observation)
        self.assertNotIn("fixture-data", json.dumps(proof))
        self.assertEqual(verify_start(proof, self.scope, self.key, self.observation), start.fingerprint)
        self.assertNotEqual(capture_start(self.scope, self.key, lambda: dict(self.state, index_revision="r2")).fingerprint,
                            start.fingerprint)
        self.assertIsNone(verify_start(None, self.scope, self.key, self.observation))
        self.assertIsNone(verify_start(proof, self.scope, secrets.token_bytes(32), self.observation))
        self.assertIsNone(verify_start(proof, self.scope, self.key, dict(self.observation, rejected=1)))
        self.assertIsNone(verify_start(proof, {"request_id": "other"}, self.key, self.observation))
        self.assertIsNone(normalize_start({**proof, "unused": "data"}, self.scope))
        changed = deepcopy(proof)
        changed["body"]["state"] = "f" * 64
        self.assertIsNone(verify_start(changed, self.scope, self.key, self.observation))
        with self.assertRaises(ValueError):
            start.bind(self.key, {"scope": {"request_id": "other"}})
