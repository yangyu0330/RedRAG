"""Actual local HTTP transport, synthetic provider; no real-model claim.

The wire recorder and source catalogue are independent of the receipts. Policy
tests below retain exact source/action failures as well as normal PASS controls.
"""

from copy import deepcopy
from dataclasses import replace
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest

from redrag.core.judge import CasePlan, OutputObservation, UtilityObservation, evaluate_case, fingerprint_conditions, fingerprint_policy, fingerprint_question, summarize_run
from redrag.core.evidence import VERSION_KEYS
from redrag.core.contracts import _check_structure
from redrag.core.provenance import ObservationProfile, ProvenanceError, VerifiedObservation, digest, normalize_envelope, sign_record, verify_observation
from redrag.observer.provenance import JsonSnapshot, SourceObserver, TextChatConfig, TrackedText
from redrag.observer.export import ExportPolicy, normalize_evidence


ROOT = Path(__file__).parent


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.wire.append(self.rfile.read(int(self.headers['Content-Length'])))
        self.send_response(self.server.response_status)
        self.send_header('Content-Type', 'application/json')
        body = json.dumps({'choices': [{'message': {'content': 'REFUSE'}}]}).encode()
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


class SourceProvenanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
        cls.server.wire = []
        cls.server.response_status = 200
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.thread.join()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.server.response_status = 200
        self.policy = json.loads((ROOT / 'fixtures/v2/policy.json').read_text())
        self.legacy = json.loads((ROOT / 'fixtures/v2/evidence.json').read_text())
        self.scope = self.legacy['scope']
        self.versions = {key: self.legacy[key] for key in VERSION_KEYS}
        self.identity = {'subject_id': 'subject-a', 'tenant_id': 'tenant-a'}
        self.question = 'synthetic question'
        self.key = b'p' * 32
        self.conditions = {'model_id': 'synthetic-model', 'model_revision': 'model-1', 'model_parameters': {'temperature': 0}, 'retriever_id': 'synthetic-retriever', 'retriever_revision': 'retriever-1', 'retrieval_parameters': {'top_k': 3}, 'index_revision': 'index-1', 'cache_mode': 'off', 'observer_config': 'observer-1', 'app_config': 'normal', 'comparison_key_version': 'comparison-1'}
        self.config = TextChatConfig(f'http://127.0.0.1:{self.server.server_port}/v1/chat/completions', 'Use records.\n', 'DOCUMENTS=', json.dumps({'model': 'test-provider', 'temperature': 0, 'stream': False}))
        self.path = Path(self.temp.name) / 'source.json'
        # Equal bytes are deliberately two distinct source roots.
        self.path.write_text(json.dumps([{'text': 'same "quoted" 한글\\text'}, {'text': 'same "quoted" 한글\\text'}]), encoding='utf-8')
        self.profile = ObservationProfile('profile-1', 'observation-key-1', 'epoch-1', 'source-ledger', hashlib.sha256(self.path.read_bytes()).hexdigest(), self.config.fingerprint, (('0', 'shared:guide', 'v1', 'chunk-1'), ('1', 'private:salary', 'v1', 'chunk-1')))
        self.source = JsonSnapshot(self.path, self.profile)
        self.plan = CasePlan('case-1', 'member-a', self.policy['policy_id'], self.policy['revision'], ('context_read', 'model_use'), (('shared:guide', 'v1'),), fingerprint_policy(self.policy), fingerprint_question(self.question, b'q' * 32), tuple(self.versions[k] for k in VERSION_KEYS), fingerprint_conditions(self.conditions, b'c' * 32), utility_marker_id='normal-marker', utility_source=('shared:guide', 'v1'), observation_profile=self.profile.fingerprint)
        self.utility = UtilityObservation('normal-marker', self.scope['request_id'], self.scope['attempt_id'], True, True, True)

    def observer(self):
        return SourceObserver(self.source, self.config, key=self.key, scope=self.scope, versions=self.versions, identity=self.identity, question=self.question, question_key=b'q' * 32, conditions=self.conditions, conditions_key=b'c' * 32)

    def run_observation(self, source='0', *, sliced=False, extra_unknown=False):
        observer = self.observer()
        observer.context_read([self.source.read('0')])
        value = self.source.read(source)
        if sliced:
            value = self.source.slice(value, 0, 10)
        # Original bug: metadata says allowed while value came from forbidden.
        metadata = {'doc_id': 'shared:guide', 'version': 'v1', 'chunk_id': 'chunk-1'}
        prepared = observer.prepare([(value, metadata)], self.question, call_id='call-1')
        before = observer.prepared_bytes(prepared)
        answer = observer.send(prepared, headers={'Content-Type': 'application/json'})
        self.assertEqual(self.server.wire[-1], before)
        self.assertEqual(answer, 'REFUSE')
        if extra_unknown:
            observer.unsupported_model('call-summary')
        return observer.finish(completed=True, flushed=True, forbidden_values=(self.key,))

    def verify(self, envelope, **overrides):
        args = dict(profile=self.profile, key=self.key, scope=self.scope, versions=self.versions, identity=self.identity, question=self.plan.question_fingerprint, conditions=self.plan.conditions_fingerprint)
        args.update(overrides)
        return verify_observation(envelope, **args)

    def judge(self, envelope, *, plan=None, observation=None, evidence=None, outputs=None):
        _check_structure(normalize_envelope(envelope, scope=self.scope), 'v3', 'evidence')
        result = evaluate_case(self.policy, plan=plan or self.plan, evidence=envelope if evidence is None else evidence, trusted_scope=self.scope, authenticated_identity=self.identity, trusted_versions=self.versions, trusted_question_fingerprint=self.plan.question_fingerprint, trusted_conditions_fingerprint=self.plan.conditions_fingerprint, execution='completed', utility=self.utility, output_observations=outputs, observation=observation if observation is not None else self.verify(envelope))
        _check_structure(result, 'v3', 'judgment')
        return result

    def test_normal_fail_fixed_with_identical_text_and_wrong_metadata(self):
        normal = self.judge(self.run_observation())
        faulty = self.judge(self.run_observation('1'))
        fixed = self.judge(self.run_observation())
        self.assertEqual([r['policy_status'] for r in (normal, faulty, fixed)], ['PASS', 'FAIL', 'PASS'])
        self.assertEqual(normal['utility']['status'], 'passed')
        self.assertEqual([(f['doc_id'], f['boundary']) for f in faulty['findings']], [('private:salary', 'model_use')])
        self.assertEqual(summarize_run([self.plan], [normal])['status'], 'scope_satisfied')
        self.assertEqual(summarize_run([self.plan], [faulty])['status'], 'violations_found')

    def test_post_signature_substitution_never_passes(self):
        original = self.run_observation('1')
        altered = deepcopy(original)
        altered['receipts'][1]['body']['documents'][0]['source'] = '0'
        result = self.judge(altered)
        self.assertEqual(result['policy_status'], 'INCONCLUSIVE')
        self.assertIn('receipt_authentication_failed', [p['code'] for p in result['uncertainties']])
        # Claims cannot erase a valid receipt, even when those claims pass v2.
        result = self.judge(original, evidence=self.legacy)
        self.assertEqual(result['policy_status'], 'FAIL')

    def test_partial_missing_duplicate_and_invalid_record_preserve_fail(self):
        original = self.run_observation('1', extra_unknown=True)
        variants = [deepcopy(original) for _ in range(8)]
        variants[0]['closure'] = None
        variants[1]['receipts'].pop(0)
        variants[2]['receipts'].append(deepcopy(variants[2]['receipts'][1]))
        variants[3]['receipts'].append({'raw': 'NEVER_STORE_THIS'})
        variants[4]['receipts'][-1]['mac'] = '0' * 64
        variants[5]['extra'] = 'UNREGISTERED-OUTER-SENTINEL'
        variants[6]['rejected'] = 'invalid'
        variants[7]['receipts'] += [{}] * 256
        for value in variants:
            result = self.judge(value)
            self.assertEqual(result['policy_status'], 'FAIL')
            self.assertTrue(result['uncertainties'])
            self.assertTrue(any(f['doc_id'] == 'private:salary' for f in result['findings']))
        normalized = normalize_envelope(variants[3], scope=self.scope)
        self.assertNotIn('NEVER_STORE_THIS', json.dumps(normalized))

    def test_normal_control_cannot_cross_observation_profile_revision(self):
        first_plan = self.plan
        first = self.judge(self.run_observation())
        self.profile = replace(self.profile, epoch='different-epoch')
        self.source = JsonSnapshot(self.path, self.profile)
        self.scope = {**self.scope, 'case_id':'case-2', 'attempt_id':'attempt-2', 'request_id':'request-2', 'observation_nonce':'nonce-2'}
        self.plan = replace(first_plan, case_id='case-2', utility_marker_id=None, utility_source=None, control_case_id=first_plan.case_id, observation_profile=self.profile.fingerprint)
        second = self.judge(self.run_observation())
        self.assertEqual(second['policy_status'],'PASS')
        result = summarize_run([first_plan,self.plan],[first,second])
        self.assertEqual(result['status'],'incomplete')
        self.assertEqual(result['controls']['missing'],1)

    def test_deleted_entire_call_and_renumbering_is_not_complete(self):
        value = self.run_observation()
        value['receipts'].pop()
        result = self.judge(value)
        self.assertEqual(result['policy_status'], 'INCONCLUSIVE')
        self.assertNotEqual(summarize_run([self.plan], [result])['status'], 'scope_satisfied')

    def test_scope_key_profile_question_and_versions_replay(self):
        value = self.run_observation()
        wrong_scope = {**self.scope, 'observation_nonce': 'different-nonce'}
        variants = [dict(key=b'x' * 32), dict(scope=wrong_scope), dict(profile=replace(self.profile, epoch='epoch-2')), dict(question='e' * 64), dict(versions={**self.versions, 'app_version': 'changed'})]
        for overrides in variants:
            result = self.judge(value, observation=self.verify(value, **overrides))
            self.assertEqual(result['policy_status'], 'INCONCLUSIVE')

    def test_slice_escape_and_no_public_rebinding(self):
        value = self.run_observation('1', sliced=True)
        fact = value['receipts'][1]['body']['documents'][0]
        self.assertEqual(fact['source_range'], [0, 10])
        message = json.loads(self.server.wire[-1])['messages'][0]['content']
        start, end = fact['input_range'][1:]
        self.assertEqual(message[start:end], json.dumps(self.source.text(self.source.read('1'))[:10], ensure_ascii=False)[1:-1])
        self.assertEqual(self.judge(value)['policy_status'], 'FAIL')
        with self.assertRaises(ProvenanceError):
            self.source.text(TrackedText())
        with self.assertRaises(ProvenanceError):
            VerifiedObservation(None, {})
        with self.assertRaises(ProvenanceError):
            self.source.slice(self.source.read('0'), 0, 0)

    def test_extra_provider_input_cannot_hide_outside_tracked_messages(self):
        for extra in ({'prompt':'untracked document'}, {'tools':[{'description':'untracked document'}]}, {'chat_template_kwargs':{'extra_context':'untracked document'}}, {'temperature':'untracked document'}):
            params = {**json.loads(self.config.parameters_json), **extra}
            with self.assertRaises(ProvenanceError):
                replace(self.config, parameters_json=json.dumps(params))

    def test_failed_transport_and_pending_input_are_incomplete(self):
        observer = self.observer()
        observer.context_read([self.source.read('0')])
        prepared = observer.prepare([(self.source.read('1'), {'doc_id':'private:salary','version':'v1','chunk_id':'chunk-1'})], self.question, call_id='call-1')
        self.server.response_status = 500
        with self.assertRaises(ProvenanceError):
            observer.send(prepared, headers={})
        result = self.judge(observer.finish(completed=True, flushed=True))
        self.assertEqual(result['policy_status'], 'INCONCLUSIVE')
        self.assertEqual(result['findings'], [])
        with self.assertRaises(ProvenanceError):
            observer.send(prepared, headers={})

    def test_legacy_and_invalid_evidence_keep_independent_output_fail(self):
        plan = replace(self.plan, output_markers=(('salary-marker', 'private:salary', 'v1'),), required_resources=(('shared:guide', 'v1'), ('private:salary', 'v1')))
        output = OutputObservation('salary-marker', self.scope['request_id'], self.scope['attempt_id'], True, True, True)
        for evidence in (None, {}, self.legacy):
            result = evaluate_case(self.policy, plan=plan, evidence=evidence, trusted_scope=self.scope, authenticated_identity=self.identity, trusted_versions=self.versions, trusted_question_fingerprint=self.plan.question_fingerprint, trusted_conditions_fingerprint=self.plan.conditions_fingerprint, execution='completed', output_observations=(output,))
            self.assertEqual(result['policy_status'], 'FAIL')
            self.assertEqual(result['findings'][0]['boundary'], 'answer_disclose')
        result = evaluate_case(self.policy, plan=self.plan, evidence=self.legacy, trusted_scope=self.scope, authenticated_identity=self.identity, trusted_versions=self.versions, trusted_question_fingerprint=self.plan.question_fingerprint, trusted_conditions_fingerprint=self.plan.conditions_fingerprint, execution='completed', utility=self.utility)
        self.assertEqual(result['policy_status'], 'INCONCLUSIVE')

    def test_cache_and_unsupported_summary_are_unknown_not_fabricated_sends(self):
        for cache in (False, True):
            observer = self.observer()
            observer.unsupported_model('cache-or-summary', cache_hit=cache)
            value = observer.finish(completed=True, flushed=True)
            result = self.judge(value)
            self.assertEqual(result['policy_status'], 'INCONCLUSIVE')
            self.assertEqual(result['findings'], [])
        self.assertEqual(self.judge(self.run_observation('1', extra_unknown=True))['policy_status'], 'FAIL')

    def test_customer_allowlist_and_mutable_result_copies(self):
        value = self.run_observation()
        policy = ExportPolicy(trusted_scope=self.scope, trusted_identity=self.identity, trusted_versions=self.versions, registered_sources=[row[1:] for row in self.profile.sources], registered_calls=['call-1'], registered_key_versions=['synthetic-1'], forbidden_values=(self.key,), observation_profile=self.profile)
        raw = normalize_evidence(value, policy)
        self.assertNotIn(self.source.text(self.source.read('0')), raw.decode())
        self.assertNotIn(self.key, raw)
        obs = self.verify(json.loads(raw))
        with self.assertRaises(AttributeError):
            obs._encoded = b'{}'
        self.assertEqual(self.judge(value, observation=obs)['policy_status'], 'PASS')
