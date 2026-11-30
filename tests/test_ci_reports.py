"""Real local CI HTTP/worker execution with disposable scoped credentials."""

from copy import deepcopy
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from threading import Event,Thread
import time
from xml.etree import ElementTree as ET
import unittest

from fastapi.testclient import TestClient
import uvicorn

from test_injection_sequences import workspace
from redrag.core.reporting import load_report
from redrag.service.api import create_api
from redrag.service.ci_access import CIAccess
from redrag.service.reports import Reports
from redrag.service.store import StoreError
from redrag.service.web_store import WebStore
from redrag.service.web import create_web


@unittest.skipUnless(os.environ.get('REDRAG_TEST_DATABASE_URL'),'Set isolated PostgreSQL URL')
class CIReportTests(unittest.TestCase):
    def test_saved_report_ui_api_junit_ownership_and_bounded_launch(self):
        with workspace() as w:
            sequence=w.prepare();w.worker.run_one()
            original=deepcopy(w.queue.detail(w.project,sequence)['result'])
            reports=Reports(w.store)
            saved=reports.get(w.project,'sequence',sequence)
            self.assertEqual(saved['gate']['exit_code'],1)
            self.assertEqual(saved['planned_required'],['baseline_control','probe','restored_control'])
            base=w.project_path+'/reports/sequence/'+sequence
            html=w.client.get(base)
            original_path=w.connection+'/state-sequences/'+sequence
            self.assertIn('href="'+original_path+'"',html.text)
            self.assertEqual(w.client.get(original_path).status_code,200)
            self.assertIn(original_path+'/recheck',w.client.get(original_path).text)
            self.assertEqual(w.client.get(original_path.replace('/'+w.target+'/', '/other-target/')).status_code,404)
            exported=w.client.get(base+'/export.json')
            self.assertEqual(exported.status_code,200)
            self.assertEqual(exported.json(),saved)
            root=ET.fromstring(w.client.get(base+'/junit.xml').content)
            self.assertEqual(root.attrib['tests'],'3')
            self.assertEqual(root.attrib['failures'],'1')
            self.assertEqual(root.attrib['errors'],'0')
            credential,token=CIAccess(w.store).issue(w.project,'sequence',sequence,launch_limit=1)
            with TestClient(create_api(w.store)) as client:
                path=f'/v1/ci/projects/{w.project}/sequence/{sequence}'
                headers={'Authorization':'Bearer '+token}
                self.assertEqual(client.get(path+'/report',headers=headers).json(),saved)
                self.assertEqual(client.get(path.replace(w.project,'other-project')+'/report',headers=headers).status_code,404)
                self.assertEqual(client.get(path.replace(sequence,'other-record')+'/report',headers=headers).status_code,404)
                self.assertEqual(client.post(f'/v1/projects/{w.project}/runs',headers=headers,json={}).status_code,401)
                payload={'app_version':'ci-fixed-1','operation_key':'job-1'}
                started=client.post(path+'/launch',headers=headers,json=payload)
                self.assertEqual(started.status_code,201,started.text)
                child=started.json()['record_id']
                self.assertEqual(client.post(path+'/launch',headers=headers,json=payload).json()['record_id'],child)
                conflict=client.post(path+'/launch',headers=headers,json={**payload,'app_version':'different'})
                self.assertEqual(conflict.status_code,409)
                w.replace_app('ci-fixed-1',fixed=True);w.worker.run_one()
                after=client.get(f'/v1/ci/projects/{w.project}/sequence/{child}/report',headers=headers).json()
                self.assertEqual(after['gate']['exit_code'],0,after)
                comparison=after['comparison']
                self.assertTrue(comparison['findings'])
                self.assertTrue(all(f['status']=='not_reproduced_in_these_conditions' for f in comparison['findings']),comparison)
                self.assertEqual({r['scope']['request_id'] for r in w.queue.detail(w.project,sequence)['requests']} &
                                 {r['scope']['request_id'] for r in w.queue.detail(w.project,child)['requests']},set())
                exhausted=client.post(path+'/launch',headers=headers,json={**payload,'operation_key':'job-2'})
                self.assertEqual(exhausted.status_code,409)
                self.assertEqual(exhausted.json()['error'],'ci_launch_budget_exceeded')
                read_id,read_token=CIAccess(w.store).issue(w.project,'sequence',sequence)
                read_headers={'Authorization':'Bearer '+read_token}
                self.assertEqual(client.post(path+'/launch',headers=read_headers,json=payload).status_code,404)
                with w.store._connect() as db:
                    db.execute("UPDATE redrag.ci_credentials SET expires_at=clock_timestamp()-interval '1 second' WHERE credential_id=%s",(read_id,))
                self.assertEqual(client.get(path+'/report',headers=read_headers).status_code,404)
                CIAccess(w.store).revoke(w.project,credential)
                self.assertEqual(client.get(path+'/report',headers=headers).status_code,404)
            self.assertEqual(w.queue.detail(w.project,sequence)['result'],original)
            outsider='report-other-'+sequence
            WebStore(w.store).provision_user(outsider,'synthetic-report-password-1')
            with TestClient(create_web(w.store,port=18795),base_url='http://127.0.0.1:18795',client=('127.0.0.1',49149),follow_redirects=False) as other:
                w._post(other,'/login',{'username':outsider,'password':'synthetic-report-password-1'})
                for suffix in ('','/export.json','/junit.xml'):self.assertEqual(other.get(base+suffix).status_code,404)
                self.assertEqual(other.get(original_path).status_code,404)
            for raw in ('F3-OVERRIDE-9C71','BLUE-SAIL','fixture-a-token',token,w.observer_key.hex()):
                self.assertNotIn(raw,html.text+exported.text+ET.tostring(root).decode())

    def test_actual_cli_fetch_gate_and_fresh_launch_with_separate_api_worker(self):
        with workspace() as w:
            sequence=w.prepare();w.worker.run_one()
            # The operator credential is written straight to a local file.
            token_file=w.directory/'ci-token.txt'
            issue=subprocess.run([sys.executable,'-m','redrag.service.ci','issue',w.project,'sequence',sequence,'--token-file',str(token_file),'--launch-limit','2'],
                                 env=w.worker_environment(),capture_output=True,timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.assertEqual(issue.returncode,0,issue.stdout+issue.stderr)
            token=token_file.read_text()
            with socket.socket() as listener:
                listener.bind(('127.0.0.1',0));port=listener.getsockname()[1]
            server=uvicorn.Server(uvicorn.Config(create_api(w.store),host='127.0.0.1',port=port,log_level='critical',access_log=False))
            thread=Thread(target=server.run,daemon=True);thread.start()
            worker_stop=Event();worker=Thread(target=w.worker.serve,args=(worker_stop,),daemon=True)
            try:
                deadline=time.monotonic()+15
                while not server.started and time.monotonic()<deadline:time.sleep(.05)
                self.assertTrue(server.started)
                output,junit_file=w.directory/'report.json',w.directory/'junit.xml'
                env={**os.environ,'REDRAG_CI_BASE_URL':f'http://127.0.0.1:{port}','REDRAG_CI_PROJECT':w.project,'REDRAG_CI_KIND':'sequence',
                     'REDRAG_CI_RECORD':sequence,'REDRAG_CI_TOKEN_FILE':str(token_file),'REDRAG_CI_APP_VERSION':'cli-fixed-1','REDRAG_CI_OPERATION_KEY':'job-cli-1'}
                command=[sys.executable,'-m','redrag.service.ci']
                def run(args):
                    result=subprocess.run(command+args,env=env,capture_output=True,timeout=75,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    self.assertNotIn(token.encode(),result.stdout+result.stderr)
                    return result
                stored=run(['fetch','--json',str(output),'--junit',str(junit_file)])
                self.assertEqual(stored.returncode,1,stored.stdout+stored.stderr)
                self.assertEqual(load_report(output.read_bytes())['source']['record_id'],sequence)
                w.replace_app('cli-fixed-1',fixed=True);worker.start()
                fresh=run(['launch','--json',str(output),'--junit',str(junit_file),'--wait-seconds','60'])
                self.assertEqual(fresh.returncode,0,fresh.stdout+fresh.stderr)
                report=load_report(output.read_bytes())
                self.assertNotEqual(report['source']['record_id'],sequence)
                self.assertEqual(len(ET.parse(junit_file).getroot().findall('testcase')),3)
                self.assertEqual(run(['gate',str(output)]).returncode,0)
                output.write_text('{"corrupt":true}')
                self.assertEqual(run(['gate',str(output)]).returncode,2)
            finally:
                worker_stop.set()
                if worker.is_alive():worker.join(10)
                server.should_exit=True;thread.join(10)


if __name__=='__main__':unittest.main()
