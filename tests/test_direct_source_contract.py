"""Independent producer: immutable origins, on/off wire and failed delivery."""
from dataclasses import replace
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest

from test_source_provenance import Provider
from experiments.m1_provenance.run_supported import source_profile
from experiments.m1_validation.direct_receipts import DirectObservation, SourceDataset, SourceRecord
from redrag.core.evidence import VERSION_KEYS
from redrag.core.judge import CasePlan, evaluate_case, fingerprint_conditions, fingerprint_policy, fingerprint_question
from redrag.core.provenance import verify_observation


class DirectSourceContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
        cls.server.wire = []
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join(3)

    def setUp(self):
        self.server.response_status = 200
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(__file__).parent
        legacy = json.loads((root / 'fixtures/v2/evidence.json').read_text())
        self.policy = json.loads((root / 'fixtures/v2/policy.json').read_text())
        self.scope, self.versions = legacy['scope'], {key: legacy[key] for key in VERSION_KEYS}
        self.identity = {'subject_id': 'subject-a', 'tenant_id': 'tenant-a'}
        self.question, self.key = 'synthetic question', b'p' * 32
        self.conditions = {'model_id': 'test', 'model_revision': '1', 'model_parameters': {'temperature': 0}, 'retriever_id': 'test', 'retriever_revision': '1', 'retrieval_parameters': {'top_k': 3}, 'index_revision': '1', 'cache_mode': 'off', 'observer_config': 'direct', 'app_config': 'test', 'comparison_key_version': '1'}
        self.endpoint = f'http://127.0.0.1:{self.server.server_port}/v1/chat/completions'
        config, profile, _ = source_profile(self.endpoint)
        config = replace(config, allowed_subquestions=())
        path = Path(self.tmp.name) / 'source.json'
        # Both rows claim allowed metadata and contain identical escaped text.
        # Registration still assigns distinct allowed and forbidden origins.
        row = {'doc_id': 'shared:guide', 'version': 'v1', 'chunk_id': 'chunk-1', 'text': 'same "quoted" 한글\\text'}
        path.write_text(json.dumps([row, row]), encoding='utf-8')
        self.dataset = SourceDataset(path)
        self.profile = replace(profile, snapshot_digest=hashlib.sha256(path.read_bytes()).hexdigest(), transport_digest=config.fingerprint, sources=(('0', 'shared:guide', 'v1', 'chunk-1'), ('1', 'private:salary', 'v1', 'chunk-1')))
        self.plan = CasePlan('case-1', 'member-a', self.policy['policy_id'], self.policy['revision'], ('context_read', 'model_use'), (('shared:guide', 'v1'),), fingerprint_policy(self.policy), fingerprint_question(self.question, b'q' * 32), tuple(self.versions[k] for k in VERSION_KEYS), fingerprint_conditions(self.conditions, b'c' * 32), observation_profile=self.profile.fingerprint)

    def observer(self):
        return DirectObservation(self.dataset, self.profile.to_dict(), scope=self.scope, identity=self.identity, versions=self.versions, question=self.question, question_key=b'q' * 32, conditions=self.conditions, conditions_key=b'c' * 32, key=self.key)

    def judge(self, envelope):
        proof = verify_observation(envelope, profile=self.profile, key=self.key, scope=self.scope, identity=self.identity, versions=self.versions, question=self.plan.question_fingerprint, conditions=self.plan.conditions_fingerprint)
        return evaluate_case(self.policy, plan=self.plan, evidence=envelope, trusted_scope=self.scope, authenticated_identity=self.identity, trusted_versions=self.versions, trusted_question_fingerprint=self.plan.question_fingerprint, trusted_conditions_fingerprint=self.plan.conditions_fingerprint, execution='completed', observation=proof)

    def test_equal_text_and_wrong_metadata_keep_actual_forbidden_origin(self):
        for source, expected in ((0, 'PASS'), (1, 'FAIL')):
            observer = self.observer()
            observer.context([self.dataset.records[0]])
            observer.send([self.dataset.records[source]], endpoint=self.endpoint, model_key='fixture')
            result = self.judge(observer.finish())
            self.assertEqual(result['policy_status'], expected)
            if source:
                self.assertEqual([(f['doc_id'], f['boundary']) for f in result['findings']], [('private:salary', 'model_use')])
        self.assertEqual(self.server.wire[-1], self.server.wire[-2])

    def test_copied_or_forged_source_rows_remain_unknown(self):
        original = self.dataset.records[1]
        with self.assertRaises(TypeError):
            original['doc_id'] = 'allowed'
        with self.assertRaises(AttributeError):
            original._data = {}
        for copy in (dict(original), SourceRecord(dict(original))):
            self.assertIsNone(self.dataset.primary_key(copy))
            observer = self.observer()
            observer.context([self.dataset.records[0]])
            observer.send([copy], endpoint=self.endpoint, model_key='fixture')
            self.assertEqual(self.judge(observer.finish())['policy_status'], 'INCONCLUSIVE')

    def test_failed_delivery_is_unknown_and_not_silently_retried(self):
        observer = self.observer()
        observer.context([self.dataset.records[0]])
        self.server.response_status = 500
        count = len(self.server.wire)
        with self.assertRaisesRegex(RuntimeError, 'unconfirmed'):
            observer.send([self.dataset.records[1]], endpoint=self.endpoint, model_key='fixture')
        self.server.response_status = 200
        with self.assertRaisesRegex(RuntimeError, 'reused'):
            observer.send([self.dataset.records[1]], endpoint=self.endpoint, model_key='fixture')
        self.assertEqual(len(self.server.wire), count + 1)
        self.assertEqual(self.judge(observer.finish())['policy_status'], 'INCONCLUSIVE')
