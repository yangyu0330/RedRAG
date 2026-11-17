"""Focused checks for the local binary key input boundary."""

import io
import unittest

from redrag.service.secrets import read_vault_key
from redrag.service.store import StoreError


class LocalSecretInputTests(unittest.TestCase):
    def test_key_frame_does_not_consume_following_configuration(self):
        stream = io.BytesIO(bytes(range(32)) + b"following-config")
        self.assertEqual(read_vault_key(stream), bytes(range(32)))
        self.assertEqual(stream.read(), b"following-config")

    def test_short_wrong_type_and_source_exception_fail_without_input_echo(self):
        class Failing:
            def read(self, _size):
                raise OSError("SYNTHETIC-SECRET-IN-ERROR")

        for stream in (io.BytesIO(b"short"), io.StringIO("x" * 32), Failing()):
            with self.subTest(source=type(stream).__name__):
                with self.assertRaises(StoreError) as caught:
                    read_vault_key(stream)
                self.assertEqual(caught.exception.code, "key_unavailable")
                self.assertNotIn("SYNTHETIC-SECRET", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
