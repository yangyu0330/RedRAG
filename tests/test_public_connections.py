"""Target role/path/control confinement, independently of network simulations."""

from dataclasses import replace
import json
import os
import secrets
import unittest
from unittest.mock import patch
from fastapi.testclient import TestClient

from redrag.connector.transport import ConnectorError, Response
from redrag.service.public_connections import PublicProfile, PublicIdentityEndpoint, PublicStateEndpoint, PublicConnections
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, StoreError
from redrag.service.web_store import WebStore
from redrag.service.web import create_web
from redrag.service.ingress import WebIngress


MAPPING=json.dumps({'question':['question'],'answer':['answer'],'subject':['subject_id'],'tenant':['tenant_id'],'evidence':['evidence']})


class PublicRoleTests(unittest.TestCase):
    def setUp(self):self.profile=PublicProfile('https://rag.example.com/query','https://rag.example.com/whoami',
        'https://rag.example.com/normal','https://rag.example.com/state')

    def test_all_roles_require_one_public_canonical_origin_and_distinct_paths(self):
        for bad in ('http://rag.example.com/state','https://127.0.0.1/state','https://[::1]/state',
                    'https://169.254.169.254/state','https://elsewhere.example.com/state',
                    'https://rag.example.com:443/state','https://RAG.example.com/state',
                    'https://rag.example.com/a/../state','https://rag.example.com/%2fstate',
                    'https://rag.example.com/whoami','https://rag.example.com/.well-known/redrag-control'):
            with self.subTest(bad=bad),self.assertRaises((StoreError,ConnectorError)):
                replace(self.profile,state=bad)
        self.assertEqual(PublicProfile.from_dict(self.profile.to_dict()),self.profile)

    def test_proof_before_credentials_and_exact_method_path(self):
        events=[]
        def proof():events.append('proof')
        endpoint=PublicIdentityEndpoint(self.profile,proof)
        def request(method,url,**kwargs):
            self.assertEqual(events,['proof'])
            self.assertEqual((method,url),('GET',self.profile.identity))
            self.assertEqual(kwargs['headers']['Authorization'],'Bearer synthetic-token')
            return Response(200,b'{"subject_id":"s","tenant_id":null}')
        with patch('redrag.service.public_connections.PublicHTTPS.request',side_effect=request) as wire:
            status,body=endpoint._read_identity(__import__('time').monotonic()+5,credential='synthetic-token')
            self.assertEqual(status,200);self.assertIn(b'subject_id',body)
            for method,path in (('GET','/state'),('POST','/whoami'),('POST','/unregistered'),('POST','//query')):
                with self.assertRaises(ConnectorError):endpoint._request(method,path,100,credential='synthetic-token')
            self.assertEqual(wire.call_count,1)
        blocked=PublicIdentityEndpoint(self.profile,lambda:(_ for _ in ()).throw(StoreError('control_unverified')))
        with patch('redrag.service.public_connections.PublicHTTPS.request') as wire,self.assertRaises(ConnectorError):
            blocked._read_identity(__import__('time').monotonic()+5,credential='synthetic-token')
        wire.assert_not_called()

    def test_physical_state_lock_identity_survives_connection_changes(self):
        first=PublicStateEndpoint(PublicIdentityEndpoint(self.profile,lambda:None))
        other=replace(self.profile,query='https://rag.example.com/different-query',normal=None)
        self.assertNotEqual(self.profile.fingerprint,other.fingerprint)
        self.assertEqual(first.fingerprint,PublicStateEndpoint(PublicIdentityEndpoint(other,lambda:None)).fingerprint)


@unittest.skipUnless(os.environ.get('REDRAG_TEST_DATABASE_URL'),'disposable PostgreSQL is required')
class PublicEnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(os.environ['REDRAG_TEST_DATABASE_URL']);self.store.migrate()
        owner=WebStore(self.store)
        username='m5-'+secrets.token_hex(8)
        self.username,self.password=username,secrets.token_urlsafe(32)
        owner.provision_user(username,self.password)
        self.project=owner.create_project(username,'M5 synthetic')
        self.registry=PublicConnections(self.store,SecretVault(self.store,{'m5-1':secrets.token_bytes(32)},current_revision='m5-1'))
        self.profile=PublicProfile('https://rag.example.com/query','https://rag.example.com/whoami',state='https://rag.example.com/state')
        self.registry.register(self.project,'target',self.profile,MAPPING)

    def test_control_is_out_of_band_scoped_and_fingerprint_changes_fail_closed(self):
        row,_=self.registry.saved(self.project,'target')
        def request(method,url,**kwargs):
            self.assertEqual((method,url),('GET','https://rag.example.com/.well-known/redrag-control'))
            self.assertEqual(kwargs['headers'],{});self.assertIsNone(kwargs['body'])
            return Response(200,row['challenge'].encode())
        with patch('redrag.service.public_connections.PublicHTTPS.request',side_effect=request):
            self.registry.verify(self.project,'target')
        self.registry.require_proof(self.project,'target')
        with self.assertRaises(StoreError):self.registry.identity_for('other-project','target')
        with self.store._connect() as db:
            db.execute("UPDATE redrag.web_identity_targets SET settings=jsonb_set(settings,'{mapping,question}','[\"changed\"]') WHERE (project_id,target_id)=(%s,%s)",(self.project,'target'))
        with self.assertRaises(StoreError):self.registry.identity_for(self.project,'target')

    def test_public_session_owner_forms_and_scoped_objects(self):
        ingress=WebIngress('https://redrag.example.com')
        app=create_web(self.store,port=18789,ingress=ingress,public_connections=self.registry)
        with TestClient(app,base_url=ingress.origin,client=('127.0.0.1',40000),follow_redirects=False) as client:
            client.headers['X-Forwarded-Proto']='https'
            credentials={'username':self.username,'password':self.password}
            self.assertEqual(client.post('/login',data=credentials).status_code,403)
            client.headers['Origin']=ingress.origin
            login=client.post('/login',data=credentials)
            self.assertEqual(login.status_code,303)
            cookie=login.headers['set-cookie']
            for part in ('__Host-redrag_session=','Secure','HttpOnly','SameSite=strict','Path=/'):
                self.assertIn(part,cookie)
            self.assertNotIn('Domain=',cookie)
            root=f'/projects/{self.project}'
            self.assertEqual(client.get(root+'/connections').status_code,200)
            self.assertIn('target-control-challenge',client.get(root+'/connections/target').text)
            self.assertEqual(client.get('/projects/different-project/connections/target').status_code,404)
            self.assertEqual(client.post('/logout').status_code,303)
            self.assertEqual(client.get(root+'/connections').status_code,303)
        bound=self.registry.identity_for(self.project,'target')
        with patch.object(bound.vault,'read') as read,self.assertRaises(StoreError):
            bound.check_account(self.project,'another-target','any-account')
        read.assert_not_called()

    def test_expired_proof_waits_without_outbound_and_control_budget_is_durable(self):
        with patch('redrag.service.public_connections.PublicHTTPS.request') as wire:
            with self.assertRaises(StoreError):self.registry.require_proof(self.project,'target')
            wire.assert_not_called()
        with patch('redrag.service.public_connections.PublicHTTPS.request',return_value=Response(200,b'wrong-independent-value')) as wire:
            for _ in range(12):
                with self.assertRaises(StoreError):self.registry.verify(self.project,'target')
            with self.assertRaises(StoreError) as error:self.registry.verify(self.project,'target')
            self.assertEqual(error.exception.code,'budget_exceeded')
            self.assertEqual(wire.call_count,12)

    def test_short_remaining_control_window_waits_then_refreshes_same_target(self):
        row,_=self.registry.saved(self.project,'target')
        with self.store._connect() as db:
            db.execute("UPDATE redrag.web_public_connections SET verified_until=clock_timestamp()+interval '200 seconds' WHERE (project_id,target_id)=(%s,%s)",(self.project,'target'))
        self.assertFalse(self.registry.work_window(self.project,'target',180))
        with patch('redrag.service.public_connections.PublicHTTPS.request',return_value=Response(200,row['challenge'].encode())):
            self.registry.verify(self.project,'target')
        self.assertTrue(self.registry.work_window(self.project,'target',180))

    def test_shared_host_control_list_keeps_each_independent_target_proof(self):
        row,_=self.registry.saved(self.project,'target')
        other=secrets.token_urlsafe(32).encode()
        with patch('redrag.service.public_connections.PublicHTTPS.request',return_value=Response(200,other+b'\n'+row['challenge'].encode()+b'\n')):
            self.registry.verify(self.project,'target')
        self.registry.require_proof(self.project,'target')
        for body in (other+b'\n',b' '+row['challenge'].encode()+b' x',b'\n'.join([row['challenge'].encode()]*13)):
            with patch('redrag.service.public_connections.PublicHTTPS.request',return_value=Response(200,body)),self.assertRaises(StoreError):
                self.registry.verify(self.project,'target')

    def test_login_global_and_user_windows_are_bounded_and_durable(self):
        from redrag.service.login_limits import reserve_login
        with self.store._connect() as db:db.execute('DELETE FROM redrag.web_login_windows')
        for _ in range(5):self.assertTrue(reserve_login(self.store,'same-user'))
        self.assertFalse(reserve_login(self.store,'same-user'))
        # Reconstructing the caller cannot reset a PostgreSQL window.
        admitted=sum(reserve_login(Store(self.store._conninfo),'different-'+str(n)) for n in range(70))
        self.assertEqual(admitted,54)
        with self.store._connect() as db:
            self.assertLessEqual(db.execute('SELECT count(*) AS n FROM redrag.web_login_windows').fetchone()['n'],61)
            db.execute('DELETE FROM redrag.web_login_windows')
