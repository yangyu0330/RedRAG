"""Independent environment state, explicit local ingress and scoped shutdown."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch,Mock,MagicMock
from types import SimpleNamespace

from deploy import environments as env
from redrag.service.deployment import load_runtime
from redrag.service.store import StoreError


class EnvironmentProfileTests(unittest.TestCase):
    def test_local_and_cloud_profiles_do_not_copy_credentials_or_data(self):
        with TemporaryDirectory() as folder,patch.object(env,'STATE',Path(folder)):
            env.prepare_local()
            runtime=load_runtime(env.config_path())
            self.assertIsNone(runtime.ingress)
            self.assertEqual(runtime.web_port,env.WEB_PORT)
            original=(env.STATE/'local/runtime/owner-password').read_bytes()
            env.save(env.STATE/'aws/profile.json',{'url':'https://redrag.example.com'})
            env.prepare_local()
            self.assertEqual((env.STATE/'local/runtime/owner-password').read_bytes(),original)
            self.assertEqual(set(env.read(env.STATE/'aws/profile.json')),{'url'})
            compose=env.read(env.STATE/'local/compose.json')
            self.assertEqual(compose['services']['db']['ports'],[f'127.0.0.1:{env.DB_PORT}:5432'])
            self.assertNotIn(original.decode(),json.dumps(compose))

    def test_local_format_cannot_silently_downgrade_public_config(self):
        with TemporaryDirectory() as folder,patch.object(env,'STATE',Path(folder)):
            env.prepare_local();path=env.config_path();config=env.read(path)
            config['public_origin']='https://redrag.example.com';env.save(path,config)
            with self.assertRaises(StoreError):load_runtime(path)
            config['format']='redrag-deployment-1';config['public_origin']='http://127.0.0.1:18789';env.save(path,config)
            with self.assertRaises(ValueError):load_runtime(path)

    def test_cloud_profile_rejects_private_or_credential_bearing_origin(self):
        for url in ('http://example.com','https://localhost','https://127.0.0.1','https://user:secret@example.com','https://example.com/path','https://example.com?token=secret'):
            with self.subTest(url=url),self.assertRaises(env.EnvironmentError):env.cloud_url(url)

    def test_unavailable_cloud_is_never_selected_or_opened(self):
        with TemporaryDirectory() as folder,patch.object(env,'STATE',Path(folder)),patch.object(env.webbrowser,'open') as opened:
            with self.assertRaises(env.EnvironmentError):env.select('aws')
            self.assertFalse((env.STATE/'selected.json').exists());opened.assert_not_called()

    def test_reused_pid_is_not_terminated(self):
        saved={'pid':1234,'created':100,'command':'managed service'}
        with patch.object(env,'process',return_value=dict(saved,created=101)),patch.object(env.os,'kill') as kill:
            with self.assertRaises(env.EnvironmentError):env.terminate_owned(saved)
            kill.assert_not_called()

    def test_cloud_probe_uses_bounded_existing_public_tls_transport(self):
        from redrag.connector.transport import Response
        with TemporaryDirectory() as folder,patch.object(env,'STATE',Path(folder)):
            env.save(env.STATE/'aws/profile.json',{'url':'https://redrag.example.com'})
            with patch('redrag.connector.transport.PublicHTTPS.request',return_value=Response(200,b'{"status":"ready"}')) as request:
                self.assertEqual(env.cloud_status(probe=True)['status'],'running')
                kwargs=request.call_args.kwargs
                self.assertEqual(kwargs['bound_origin'],('redrag.example.com',443))
                self.assertEqual(kwargs['budget'].limits.max_calls,1)
                self.assertEqual(kwargs['headers'],{})

    def test_live_pids_with_failed_database_health_are_not_selected(self):
        with TemporaryDirectory() as folder,patch.object(env,'STATE',Path(folder)):
            env.save(env.STATE/'local/processes.json',{name:{'pid':1} for name in ('serve-web','serve-ci','worker')})
            with patch.object(env,'owned',return_value=True),patch.object(env,'database_state',return_value={'running':True}),patch.object(env,'health_local',return_value=False):
                self.assertEqual(env.local_status()['status'],'partial')

    def test_clean_shutdown_preserves_new_registration_and_rejects_loss_or_rebinding(self):
        row={'project_id':'project','target_id':'target','space_id':'space','endpoint_fingerprint':'1'*64,'contract_fingerprint':'2'*64}
        with TemporaryDirectory() as folder,patch.object(env,'STATE',Path(folder)):
            env.prepare_local();runtime=SimpleNamespace(store=object(),quarantine_file=Path(folder)/'quarantine',drain_file=Path(folder)/'drain')
            with patch('redrag.service.state_inventory.enrollment',return_value=[row]):env.snapshot_enrollment(runtime)
            saved=env.enrollment_path().read_bytes()
            for current in ([],[dict(row,endpoint_fingerprint='3'*64)]):
                with patch('redrag.service.state_inventory.enrollment',return_value=current),self.assertRaises(env.EnvironmentError):env.snapshot_enrollment(runtime)
                self.assertEqual(env.enrollment_path().read_bytes(),saved)

    def test_restored_baseline_cannot_extend_independent_enrollment(self):
        row={'project_id':'project','target_id':'target','space_id':'space','endpoint_fingerprint':'1'*64,'contract_fingerprint':'2'*64}
        with TemporaryDirectory() as folder,patch.object(env,'STATE',Path(folder)):
            env.prepare_local();env.save(env.enrollment_path(),{'format':'redrag-state-enrollment-inventory-1','spaces':[row]})
            runtime=SimpleNamespace(store=object(),quarantine_file=Path(folder)/'quarantine',drain_file=Path(folder)/'drain')
            runtime.drain_file.with_name('restore-baselines.json').write_text('{}',encoding='utf-8')
            original=env.enrollment_path().read_bytes()
            with patch('redrag.service.state_inventory.enrollment',return_value=[row,dict(row,space_id='unverified-space')]),self.assertRaises(env.EnvironmentError):
                env.snapshot_enrollment(runtime)
            self.assertEqual(env.enrollment_path().read_bytes(),original)

    def test_quarantined_database_cannot_rewrite_independent_enrollment(self):
        row={'project_id':'project','target_id':'target','space_id':'space','endpoint_fingerprint':'1'*64,'contract_fingerprint':'2'*64}
        with TemporaryDirectory() as folder,patch.object(env,'STATE',Path(folder)):
            env.prepare_local();original=env.enrollment_path().read_bytes()
            runtime=SimpleNamespace(store=object(),quarantine_file=Path(folder)/'quarantine',drain_file=Path(folder)/'drain')
            runtime.quarantine_file.touch()
            with patch('redrag.service.state_inventory.enrollment',return_value=[row]),self.assertRaises(env.EnvironmentError):
                env.snapshot_enrollment(runtime)
            self.assertEqual(env.enrollment_path().read_bytes(),original)

    def test_partial_start_without_pid_file_still_drains_and_stops_owned_database(self):
        runtime=Mock();commands=[]
        with TemporaryDirectory() as folder,patch.object(env,'STATE',Path(folder)),patch.object(env,'database_state',return_value={'running':True}),patch.object(env,'compose',side_effect=lambda *args:commands.append(args)),patch.object(env,'run') as run,patch.object(env,'snapshot_enrollment') as snapshot,patch('redrag.service.deployment.load_runtime',return_value=runtime),patch.object(env,'local_status',return_value={'status':'stopped'}):
            self.assertEqual(env.down_local()['status'],'stopped')
            self.assertIn(('stop','-t','20','db'),commands)
            run.assert_called_once();self.assertEqual(run.call_args.args[1],'drain');snapshot.assert_called_once_with(runtime)

    def test_own_database_alone_can_resume_after_interrupted_start(self):
        runtime=MagicMock();runtime.store._connect.return_value.__enter__.return_value.execute.return_value.fetchone.return_value={'present':1}
        statuses=[{'status':'partial','services':{},'database_running':True},{'status':'running'}]
        with TemporaryDirectory() as folder,patch.object(env,'STATE',Path(folder)):
            env.save(env.enrollment_path(),{'format':'redrag-state-enrollment-inventory-1','spaces':[]})
            with patch.object(env,'prepare_local'),patch.object(env,'local_status',side_effect=statuses),patch.object(env,'compose'),patch.object(env,'run') as run,patch('redrag.service.deployment.load_runtime',return_value=runtime),patch.object(env,'spawn',return_value={'pid':1234,'created':1,'command':'service'}),patch.object(env,'health_local',return_value=True),patch.object(env,'local_request',return_value=(200,b'')),patch.object(env.socket,'socket'):
                self.assertEqual(env.up_local()['status'],'running')
                resume=next(v.args[0] for v in run.call_args_list if v.args[1]=='resume')
                self.assertIn('--inventory-file',resume);self.assertEqual(resume[-1],env.enrollment_path())
