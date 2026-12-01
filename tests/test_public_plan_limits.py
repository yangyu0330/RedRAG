"""Public control expiry must not become an identity error or reserve work."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from experiments.m2_workspace.identity_app import MAPPING
from redrag.service.state_sequences import StateSequences
from redrag.service.store import StoreError
from redrag.service.web_identity import WebIdentity
from redrag.service.web_injection_views import injection_setup_view
from redrag.service.web_sequence_views import sequence_detail, sequence_list


class PublicPlanBoundaryTests(unittest.TestCase):
    def identity(self):
        store = object()
        vault = SimpleNamespace(_store=store, read=Mock(return_value=b'synthetic-token'))
        endpoint = SimpleNamespace(preflight=Mock(), check=Mock(return_value='verified'))
        return WebIdentity(store,vault,endpoint,target_scope=('project','target')), vault, endpoint

    def credential(self, identity):
        return identity.normal_credential('project','target','account','1',{'mapping':MAPPING},
            {'subject_id':'subject','tenant_id':None})

    def test_expired_proof_precedes_vault_and_identity_then_same_request_can_start(self):
        identity,vault,endpoint = self.identity()
        endpoint.preflight.side_effect = StoreError('control_unverified')
        with self.assertRaisesRegex(StoreError,'control_unverified'):
            self.credential(identity)
        vault.read.assert_not_called()
        endpoint.check.assert_not_called()
        endpoint.preflight.side_effect = None
        self.assertEqual(self.credential(identity),'synthetic-token')
        vault.read.assert_called_once()
        endpoint.check.assert_called_once()

    def test_expiry_after_preflight_stays_control_error_and_auth_failure_stays_identity_error(self):
        identity,_,endpoint = self.identity()
        for status,code in (('control_unverified','control_unverified'),
                            ('authentication_failed','normal_observation_identity_required')):
            endpoint.check.return_value = status
            with self.subTest(status=status),self.assertRaisesRegex(StoreError,code):
                self.credential(identity)

    def test_new_public_plans_all_families_and_rechecks_share_feasible_limit(self):
        for family in ('F3','F5','F6'):
            plan={'settings':{'public_profile':{}},'space':'isolated','family':family}
            for prior in (None,'prior-sequence'):
                db=Mock()
                with self.subTest(family=family,prior=prior),patch('redrag.service.admission.require_admission') as admission:
                    with self.assertRaisesRegex(StoreError,'state_sequence_configuration_invalid'):
                        StateSequences._insert(db,'project','target','new','operation',plan,181,prior)
                    admission.assert_not_called();db.execute.assert_not_called()
                    StateSequences._insert(db,'project','target','new','operation',plan,180,prior)
                    self.assertEqual(db.execute.call_count,1)
        with patch('redrag.service.admission.require_admission'):
            StateSequences._insert(Mock(),'project','target','new','operation',dict(plan,settings={}),3600)

    def test_view_distinguishes_public_range_fresh_model_and_conditional_waiting(self):
        public=sequence_list('/sequences',[],[],[],[],[],0,public=True)
        local=sequence_list('/sequences',[],[],[],[],[],0)
        self.assertIn('min="10" max="180"',public)
        self.assertIn('min="10" max="3600"',local)
        self.assertIn('답변 캐시가 없는 것으로 등록한 경로',public)
        self.assertIn('max="180"',injection_setup_view('/app',[],[],[],public=True))
        self.assertIn('max="3600"',injection_setup_view('/app',[],[],[]))
        row={'project_id':'project','operation_id':'op','sequence_id':'seq','family':'F6',
             'status':'queued','step':'queued','result':None,'reason':None,'queries_used':0,
             'query_limit':6,'identity_checks_reserved':0,'deadline_at':None,'requests':[],'events':[],
             'plan':{key:None for key in ('family','resource','versions','condition_values','question','conditions','marker_registration')}}
        self.assertIn('복구 여유 60초',sequence_detail('/sequences',row,public=True))
        self.assertNotIn('복구 여유 60초',sequence_detail('/sequences',row))
        self.assertNotIn('복구 여유 60초',sequence_detail('/sequences',dict(row,status='completed'),public=True))
