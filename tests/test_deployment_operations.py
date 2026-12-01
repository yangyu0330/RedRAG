"""Backup confidentiality/integrity and target-bound vault rewrapping."""

import os
import secrets
import unittest
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from redrag.service.operations import seal_backup,open_backup,rotate_vault,require_restore_sanitation,bounded_dump,MAX_DUMP_BYTES
from redrag.service.secrets import SecretVault
from redrag.service.store import Store,StoreError
from redrag.service.web_store import WebStore


class BackupTests(unittest.TestCase):
    def test_dump_reader_terminates_oversized_producer(self):
        with self.assertRaisesRegex(StoreError,'backup_unavailable'):
            bounded_dump([sys.executable,'-c',f'import sys;sys.stdout.buffer.write(bytes({MAX_DUMP_BYTES+65536}))'])
        self.assertEqual(bounded_dump([sys.executable,'-c','import sys;sys.stdout.buffer.write(b"PGDMPsmall")']),b'PGDMPsmall')
    def test_encrypted_backup_roundtrip_tampering_and_wrong_key(self):
        dump=b'PGDMP'+b'raw-source-sentinel-9812'+os.urandom(64)
        keys={'key-1':secrets.token_bytes(32)};key=secrets.token_bytes(32)
        encrypted=seal_backup(dump,keys,'key-1',key)
        self.assertNotIn(b'raw-source-sentinel',encrypted)
        self.assertNotIn(keys['key-1'],encrypted)
        self.assertEqual(open_backup(encrypted,key),(dump,keys,'key-1'))
        for body,opening in ((encrypted,secrets.token_bytes(32)),(encrypted[:-1]+bytes([encrypted[-1]^1]),key),(encrypted[:25],key)):
            with self.assertRaisesRegex(StoreError,'backup_unavailable'):open_backup(body,opening)

    @unittest.skipUnless(os.environ.get('REDRAG_TEST_DATABASE_URL'),'isolated PostgreSQL is required')
    def test_rewrap_preserves_references_and_cross_target_binding(self):
        store=Store(os.environ['REDRAG_TEST_DATABASE_URL']);store.migrate()
        owner=WebStore(store);user='rotate-'+secrets.token_hex(8)
        owner.provision_user(user,secrets.token_urlsafe(32));project=owner.create_project(user,'rotation fixture')
        with store._connect() as db:
            db.execute('INSERT INTO redrag.targets(project_id,target_id,evidence_key_hash) VALUES (%s,%s,%s)',(project,'target',secrets.token_bytes(32)))
        old,new=secrets.token_bytes(32),secrets.token_bytes(32)
        vault=SecretVault(store,{'key-1':old},current_revision='key-1')
        vault.put(project,'target','credential','1',b'synthetic-account-secret')
        wrong=SecretVault(store,{'key-1':secrets.token_bytes(32),'key-2':new},current_revision='key-2')
        with self.assertRaisesRegex(StoreError,'key_unavailable'):rotate_vault(wrong,project_id=project,require_draining=False)
        changed=SecretVault(store,{'key-1':old,'key-2':new},current_revision='key-2')
        with self.assertRaisesRegex(StoreError,'rotation_requires_drain'):rotate_vault(changed,project_id=project)
        self.assertEqual(rotate_vault(changed,project_id=project,require_draining=False),1)
        self.assertEqual(rotate_vault(changed,project_id=project,require_draining=False),0)
        fresh=SecretVault(store,{'key-2':new},current_revision='key-2')
        self.assertEqual(fresh.read(project,'target','credential','1'),b'synthetic-account-secret')
        with self.assertRaises(StoreError):fresh.read(project,'other-target','credential','1')

    @unittest.skipUnless(os.environ.get('REDRAG_TEST_DATABASE_URL'),'isolated PostgreSQL is required')
    def test_restore_attempt_and_atomic_auth_sanitation_marker_are_required(self):
        store=Store(os.environ['REDRAG_TEST_DATABASE_URL']);store.migrate()
        with TemporaryDirectory() as folder:
            root=Path(folder);runtime=SimpleNamespace(store=store,drain_file=root/'draining')
            attempt,digest=secrets.token_hex(16),secrets.token_hex(32)
            record={'attempt':attempt,'database_sha256':digest}
            for name in ('restore-baselines.json','restore-intent.json'):(root/name).write_text(json.dumps(record))
            with self.assertRaisesRegex(StoreError,'restore_sanitation_unconfirmed'):require_restore_sanitation(runtime)
            with store._connect() as db:
                db.execute('UPDATE redrag.deployment_control SET restore_attempt=%s,restore_digest=%s,sanitized_at=clock_timestamp() WHERE singleton',(attempt,digest))
            require_restore_sanitation(runtime)
            # A later failed restore has persisted its new intent; the old
            # baseline+marker cannot authorize this later attempt.
            (root/'restore-intent.json').write_text(json.dumps({**record,'attempt':secrets.token_hex(16)}))
            with self.assertRaisesRegex(StoreError,'restore_sanitation_unconfirmed'):require_restore_sanitation(runtime)


if __name__=='__main__':unittest.main()
