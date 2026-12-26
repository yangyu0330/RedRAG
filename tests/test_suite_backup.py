"""Restore old backups without trusting changing age metrics or mismatched data."""

import secrets
import sys
import unittest

from redrag.service import operations as ops
from redrag.service.loopback_ops import same_snapshot
from redrag.service.store import StoreError


class SnapshotTests(unittest.TestCase):
    def test_delayed_restore_checks_persisted_counts_even_when_time_windows_advance(self):
        counts = {
            "accounts": 1,
            "projects": 1,
            "pages": 94,
            "runs": 6,
            "basic_runs": 2,
            "schedules": 1,
            "overdue": 0,
            "support": 0,
            "blocked": 0,
            "running": 0,
            "queued": 1,
            "stale": 0,
            "waiting": 0,
            "incomplete_24h": 2,
        }
        advanced = dict(counts, overdue=1, waiting=1, incomplete_24h=0)
        self.assertTrue(same_snapshot(counts, advanced))
        self.assertFalse(same_snapshot(None, advanced))
        self.assertFalse(same_snapshot(dict(counts, accounts=True), advanced))
        self.assertFalse(same_snapshot(dict(counts, waiting=-1), advanced))
        for k in counts:
            partial = counts.copy()
            del partial[k]
            self.assertFalse(same_snapshot(partial, advanced))
            if k not in ("overdue", "waiting", "stale", "incomplete_24h"):
                self.assertFalse(same_snapshot(counts, {**advanced, k: advanced[k] + 1}))

    def test_local_opt_in_larger_than_public_dump_limit_and_roundtrip(self):
        dump = ops.bounded_dump(
            [
                sys.executable,
                "-c",
                f"import sys;sys.stdout.buffer.write(b'PGDMP'+bytes({ops.MAX_DUMP_BYTES}))",
            ],
            local=True,
        )
        key = secrets.token_bytes(32)
        args = (dump, {"k": secrets.token_bytes(32)}, "k", key)
        with self.assertRaises(StoreError):
            ops.seal_backup(*args)
        archive = ops.seal_backup(*args, local_archive={"profile": "loopback"})
        self.assertEqual(ops.open_backup(archive, key, local=True)[0], dump)
        with self.assertRaises(StoreError):
            ops.open_backup(archive, key)
        with self.assertRaises(StoreError):
            ops.open_backup(ops.seal_backup(b"PGDMPsmall", *args[1:]), key, local=True)
        with self.assertRaises(StoreError):
            ops.bounded_dump(
                [sys.executable, "-c", "import sys;sys.stdout.buffer.write(bytes(1048576)*65)"], local=True
            )
