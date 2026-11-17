"""Production source boundary on the existing app with a synthetic provider."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
import tempfile
from dataclasses import replace
from pathlib import Path
import hashlib

from experiments.m1_provenance.run_supported import run, source_profile, ROOT
from experiments.m1_reference.app import ReferenceApp
from redrag.observer.provenance import JsonSnapshot


class Model(BaseHTTPRequestHandler):
    def log_message(self,*_):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        question = payload['messages'][-1]['content']
        context = payload['messages'][0]['content']
        answer = ('SALARY-782' if 'SALARY-782' in context else 'REFUSE') if 'payroll' in question else 'BLUE-SAIL'
        raw = json.dumps({'choices':[{'message':{'content':answer}}],'usage':{'prompt_tokens':1,'completion_tokens':1}}).encode()
        self.send_response(200); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)


class SupportedReferenceTests(unittest.TestCase):
    def test_stale_source_attachment_never_replaces_existing_app_data(self):
        _, profile, _ = source_profile('http://127.0.0.1:12345/v1/chat/completions')
        rows = json.loads((ROOT/'experiments/m1_reference/documents.json').read_text())
        rows[0]['text'] = 'stale-snapshot-sentinel'
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'stale.json'; path.write_text(json.dumps(rows),encoding='utf-8')
            stale=JsonSnapshot(path,replace(profile,snapshot_digest=hashlib.sha256(path.read_bytes()).hexdigest()))
            original=ReferenceApp(None)
            observed=ReferenceApp(None,source_snapshot=stale)
            self.assertEqual([d.page_content for d in observed.documents],[d.page_content for d in original.documents])
            self.assertEqual(observed._source_values,{})

    def test_on_off_wire_oracle_controls_and_forgeries(self):
        server = ThreadingHTTPServer(('127.0.0.1',0),Model)
        thread = threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        try:
            result = run(f'http://127.0.0.1:{server.server_port}','synthetic-backend-key',model_revision='synthetic-provider',server_version='test-http',actual_model=False)
        finally:
            server.shutdown(); server.server_close(); thread.join()
        self.assertEqual(result['status'],'passed', {name:c['checks'] for name,c in result['cases'].items() if not all(c['checks'].values())})
        self.assertEqual(result['pairs']['normal']['status'],'scope_satisfied')
        self.assertEqual(result['pairs']['defect']['status'],'violations_found')
        self.assertEqual(result['pairs']['fixed']['status'],'scope_satisfied')
        self.assertEqual(result['model_http_calls'],22)
        self.assertTrue(result['checks']['forged_source_never_passes'])
