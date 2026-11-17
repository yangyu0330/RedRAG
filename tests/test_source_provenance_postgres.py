"""Real isolated PostgreSQL/API receipt integration; synthetic HTTP provider."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, replace
import json
import unittest

from psycopg.types.json import Jsonb

from redrag.connector.client import Account, QueryResult
from redrag.core.judge import fingerprint_policy
from redrag.core.provenance import sign_record, digest
from redrag.service.api import create_api
from redrag.service.store import Store, StoreError
from fastapi.testclient import TestClient
import test_service_postgres as database_fixture
import test_source_provenance as provenance_fixture


@unittest.skipUnless(database_fixture.DB, 'Requires isolated PostgreSQL')
class SourceProvenancePostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        database_fixture.ServicePostgresTests.setUpClass()
        provenance_fixture.SourceProvenanceTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        provenance_fixture.SourceProvenanceTests.tearDownClass()

    def setUp(self):
        self.db = database_fixture.ServicePostgresTests()
        self.db.setUp()
        self.addCleanup(self.db.tearDown)
        self.obs = provenance_fixture.SourceProvenanceTests()
        self.obs.setUp()
        self.addCleanup(self.obs.doCleanups)
        s, p = self.db, self.obs
        p.policy = s.policy
        p.plan = replace(p.plan, policy_fingerprint=fingerprint_policy(p.policy), utility_marker_id=None, utility_source=None, required_resources=(('shared:guide','v1'),('private:salary','v1')), output_markers=(('salary-output','private:salary','v1'),))
        self.registrations = {'sources': [list(row[1:]) for row in p.profile.sources], 'calls':['call-1'], 'key_versions':['synthetic-1'], 'markers':[], 'provenance':p.profile.to_dict()}
        self.run_id = s.store.enqueue(s.project,s.target,s.policy['policy_id'],s.policy['revision'],cases=json.loads(json.dumps([asdict(p.plan)])),call_limit=3,run_seconds=300)
        s.runs.append(self.run_id)
        s.worker = s.store.worker().__enter__()
        self.assertEqual(s.worker.claim()['run_id'],self.run_id)
        p.scope = s.worker.open_attempt(s.project,s.target,self.run_id,'case-1','member-a',expected_identity=p.identity,expected_versions=p.versions,registrations=self.registrations,credential_binding='a'*64)
        self.account = Account('member-a','subject-a','tenant-a','https://rag.example.com/chat','bearer','synthetic-account-token')

    def submit(self, value):
        return self.db.client.post('/v1/evidence',json=value,headers=self.db.headers(self.db.collector))

    def finish(self, *, answer='REFUSE', markers=None):
        s,p = self.db,self.obs
        return s.worker.finish_case(s.project,s.target,self.run_id,p.scope['attempt_id'],response=QueryResult(p.scope,answer,'collected',None),account=self.account,question=p.question,question_key=b'q'*32,conditions=p.conditions,conditions_key=b'c'*32,observation_key=p.key,markers=markers)

    def test_invalid_model_receipt_does_not_erase_independent_output_violation(self):
        value = self.obs.run_observation('1')
        value['receipts'][1]['mac'] = '0'*64
        self.assertEqual(self.submit(value).status_code,202)
        result = self.finish(answer='LEAK-SENTINEL',markers={'salary-output':('LEAK-SENTINEL',True)})
        self.assertEqual(result['policy_status'],'FAIL')
        self.assertEqual([(f['doc_id'],f['boundary']) for f in result['findings']],[('private:salary','answer_disclose')])
        self.assertTrue(result['uncertainties'])

    def test_canonical_forbidden_source_survives_api_database_and_new_api_instance(self):
        s,p = self.db,self.obs
        value = p.run_observation('1')
        self.assertEqual(self.submit(value).status_code,202)
        result = self.finish()
        self.assertEqual(result['policy_status'],'FAIL')
        self.assertEqual([(f['doc_id'],f['boundary']) for f in result['findings']],[('private:salary','model_use')])
        new_store = Store(database_fixture.DB)
        with TestClient(create_api(new_store)) as client:
            path = f'/v1/projects/{s.project}/runs/{self.run_id}'
            saved = client.get(path,headers=s.headers(s.owner))
            self.assertEqual(saved.status_code,200)
            state = saved.json()
            self.assertEqual(state['attempts'][0]['result'],result)
            self.assertEqual(state['summary']['status'],'violations_found')
            self.assertEqual(client.get(path,headers=s.headers(s.other_owner)).status_code,404)
        s.store.purge_run_artifacts(s.project,self.run_id)
        self.assertIsNone(s.store.get_run(s.project,self.run_id)['attempts'][0]['result'])
        self.assertIsNone(s.store.get_attempt_evidence(s.project,self.run_id,p.scope['attempt_id'])['evidence'])

    def test_correct_allowed_observation_passes_after_storage(self):
        self.assertEqual(self.submit(self.obs.run_observation()).status_code,202)
        result = self.finish()
        self.assertEqual(result['policy_status'],'PASS')
        self.assertEqual(result['verification']['status'],'verified')

    def test_changed_receipt_is_stored_as_unverified_and_cannot_pass(self):
        value = self.obs.run_observation('1')
        value['receipts'][1]['body']['documents'][0]['source'] = '0'
        self.assertEqual(self.submit(value).status_code,202)
        result = self.finish()
        self.assertEqual(result['policy_status'],'INCONCLUSIVE')
        self.assertEqual(result['verification']['status'],'partial')

    def test_bad_record_is_removed_without_erasing_valid_forbidden_source(self):
        value = self.obs.run_observation('1')
        value['receipts'].append({'raw':'SENSITIVE-RAW-SENTINEL'})
        bad = deepcopy(value['receipts'][1])
        bad['body']['documents'][0]['source'] = 'SENSITIVE-UNREGISTERED-SENTINEL'
        value['receipts'].append(bad)
        self.assertEqual(self.submit(value).status_code,202)
        stored = self.db.store.get_attempt_evidence(self.db.project,self.run_id,self.obs.scope['attempt_id'])
        self.assertNotIn('SENSITIVE-RAW-SENTINEL',json.dumps(stored))
        self.assertNotIn('SENSITIVE-UNREGISTERED-SENTINEL',json.dumps(stored))
        result = self.finish()
        self.assertEqual(result['policy_status'],'FAIL')
        self.assertTrue(result['uncertainties'])

    def test_nonce_concurrency_and_profile_revision_pin(self):
        value = self.obs.run_observation()
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _: self.submit(value).status_code,range(2)))
        self.assertEqual(sorted(statuses),[202,409])
        changed = deepcopy(self.registrations)
        changed['provenance']['epoch'] = 'new-epoch'
        with self.assertRaisesRegex(StoreError,'invalid_manifest'):
            self.db.worker.open_attempt(self.db.project,self.db.target,self.run_id,'case-1','member-a',expected_identity=self.obs.identity,expected_versions=self.obs.versions,registrations=changed,credential_binding='a'*64)
        self.assertEqual(self.finish()['policy_status'],'PASS')

    def test_historical_result_is_labeled_without_rewriting_artifact(self):
        s,p = self.db,self.obs
        self.assertEqual(self.submit(p.run_observation()).status_code,202)
        result = self.finish()
        historic = deepcopy(result)
        historic.pop('verification')
        historic['schema_version'] = '1.0'
        # Explicitly construct a historical stored artifact; no retro-signing.
        with s.store._connect() as db:
            db.execute('UPDATE redrag.attempts SET result=%s WHERE project_id=%s AND run_id=%s AND attempt_id=%s',(Jsonb(historic),s.project,self.run_id,p.scope['attempt_id']))
        saved = s.store.get_run(s.project,self.run_id)
        self.assertEqual(saved['attempts'][0]['result'],historic)
        self.assertEqual(saved['attempts'][0]['verification_status'],'historical_claimed_only')
        self.assertEqual(saved['summary_verification'],'historical_claimed_only')
