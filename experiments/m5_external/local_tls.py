"""Loopback TLS relay to the real installed app, with native credentials intact.

This is local acceptance transport only, not the public HTTPS deployment.
No reference auth/retriever/model handler runs behind this relay.
"""

from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler
import time
import json
import threading

from experiments.m5_external.install import RUNTIME

from experiments.m2_workspace.identity_app import identity_app
from redrag.core.judge import _plan_fingerprint
from redrag.core.provenance import canonical
from redrag.service.store import decode_case_plan,StoreError
from redrag.service.web_identity import LocalIdentityEndpoint

AUDIT_LOCK=threading.Lock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):self.forward('GET')
    def do_POST(self):self.forward('POST')

    def forward(self,method):
        if not self.path.startswith('/m5/'):
            self.send_error(404);return
        headers={key:value for key,value in self.headers.items() if key.lower()=='authorization' or key.startswith('X-RedRAG-') or key.lower()=='content-type'}
        connection=http.client.HTTPConnection('127.0.0.1',18796,timeout=90)
        try:
            length=int(self.headers.get('Content-Length','0'))
            if not 0<=length<=65536:raise ValueError
            body=self.rfile.read(length) if length else None
            connection.request(method,self.path,body=body,headers=headers)
            response=connection.getresponse();raw=response.read(65537)
            if len(raw)>65536:raise ValueError
            if method=='POST':
                packet={'monotonic_ns':time.monotonic_ns(),'path':self.path,'status':response.status,
                    'request':json.loads(body) if body else None,'response':json.loads(raw)}
                # This customer's loopback TLS receiver captures the exact
                # packets before forwarding. Headers/credentials are excluded.
                with AUDIT_LOCK,(RUNTIME/'audit/relay-packets.jsonl').open('a',encoding='utf-8') as audit:
                    audit.write(json.dumps(packet,ensure_ascii=False)+'\n');audit.flush()
            self.send_response(response.status);self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        except (OSError,ValueError,http.client.HTTPException):
            self.send_error(502)
        finally:connection.close()


class LocalPlannedEndpoint(LocalIdentityEndpoint):
    def observe_planned(self,scope,credential,plan):
        payload=canonical({'format':'redrag-planned-observation-1','scope':scope,
                           'plan_fingerprint':_plan_fingerprint(decode_case_plan(plan))})
        status,body=self._request('POST',self._normal_path,time.monotonic()+60,credential=credential,payload=payload,limit=65536)
        if status!=200:raise StoreError('normal_observation_unconfirmed')
        return body.decode('utf-8')


@contextmanager
def relay():
    with identity_app(Handler) as value:yield value
