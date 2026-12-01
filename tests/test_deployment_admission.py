"""Real PostgreSQL claim/drain barrier, no external model provider."""

from concurrent.futures import ThreadPoolExecutor
import os
from threading import Event
import time
import unittest
from unittest.mock import patch

from redrag.service.admission import LOCK,close_admission
from redrag.service.store import StoreError
from test_state_sequence_worker import workspace


@unittest.skipUnless(os.environ.get('REDRAG_TEST_DATABASE_URL'),'isolated PostgreSQL is required')
class AdmissionTests(unittest.TestCase):
    def test_claim_create_lease_share_one_transaction_and_drain_fences_new_work(self):
        with workspace() as w,ThreadPoolExecutor(2) as pool:
            model_before=len(w.proxy.records())
            sequence=w.prepare('F6');entered,release=Event(),Event()
            original=w.control.create
            def create(*args,**kwargs):
                self.assertIsNotNone(kwargs.get('_db'))
                entered.set()
                if not release.wait(10):raise RuntimeError('barrier_timeout')
                return original(*args,**kwargs)
            def close():
                with w.store._connect() as db:close_admission(db)
            token=None;operation=None
            try:
                with patch.object(w.control,'create',side_effect=create):
                    claim=pool.submit(w.worker._claim_next)
                    self.assertTrue(entered.wait(5))
                    draining=pool.submit(close)
                    time.sleep(.15)
                    self.assertFalse(draining.done())
                    release.set()
                    row,token,_=claim.result(timeout=5)
                    operation=row['operation_id']
                    draining.result(timeout=5)
                with self.assertRaisesRegex(RuntimeError,'ordinary_registration_failed:503'):w.prepare('F6')
                with self.assertRaisesRegex(StoreError,'deployment_draining'):
                    w.control_worker._call(w.project,operation,token,'apply')
                self.assertEqual(len(w.proxy.records()),model_before)
                w.control_worker._release(w.project,operation,token);token=None
                recovered=w.control_worker.recover(w.project,operation)
                self.assertEqual(recovered['status'],'restored')
                self.assertEqual(w.ledger.read()['state'],w.baseline)
            finally:
                release.set()
                if token:w.control_worker._release(w.project,operation,token)
                with w.store._connect() as db:
                    db.execute('SELECT pg_advisory_xact_lock(%s)',(LOCK,))
                    db.execute('UPDATE redrag.deployment_control SET draining=false WHERE singleton')


if __name__=='__main__':unittest.main()
