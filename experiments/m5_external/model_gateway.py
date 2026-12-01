"""Customer-side independent synthetic wire audit; never a service exporter."""

import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import threading
import time


LOCK=threading.Lock()
KEY=Path('/run/wire-key').read_text().strip()
UPSTREAM=Path('/run/upstream-key').read_text().strip()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass

    def send(self,status,body):
        self.send_response(status);self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)

    def do_GET(self):self.forward(False)
    def do_POST(self):self.forward(True)

    def forward(self,post):
        if self.path=='/health' and not post:
            self.send(200,b'{"status":true}');return
        if not hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+KEY):
            self.send(401,b'{}');return
        if self.path not in ('/v1/models','/v1/chat/completions') or post != (self.path.endswith('completions')):
            self.send(404,b'{}');return
        raw=None
        try:
            if post:
                n=int(self.headers.get('Content-Length','0'))
                if not 0<n<=65536:raise ValueError
                raw=self.rfile.read(n)
                if len(raw)!=n:raise ValueError
                payload=json.loads(raw)
                if payload.get('stream',False):raise ValueError
            with LOCK:
                connection=http.client.HTTPConnection('chat',8080,timeout=90)
                attempt=secrets.token_hex(16)
                def event(status,**fields):
                    if post:
                        with Path('/audit/model-attempts.jsonl').open('a',encoding='utf-8') as stream:
                            stream.write(json.dumps({'attempt':attempt,'request_id':self.headers.get('X-RedRAG-Request-Id'),
                                'time':time.time(),'status':status,**fields})+'\n');stream.flush()
                try:
                    event('send_started',wire_sha256=hashlib.sha256(raw).hexdigest() if raw else None)
                    connection.request('POST' if post else 'GET',self.path,body=raw,
                        headers={'Authorization':'Bearer '+UPSTREAM,'Content-Type':'application/json'})
                    response=connection.getresponse();body=response.read(1048577)
                    if len(body)>1048576:raise ValueError
                    if post:
                        audit={'request_id':self.headers.get('X-RedRAG-Request-Id'),
                            'time':time.time(),'payload':payload,'status':response.status,
                            'response':json.loads(body),'wire_sha256':hashlib.sha256(raw).hexdigest()}
                        with Path('/audit/wire.jsonl').open('a',encoding='utf-8') as stream:
                            stream.write(json.dumps(audit,ensure_ascii=False)+'\n')
                    event('response_received',http_status=response.status)
                    self.send(response.status,body)
                except Exception:
                    event('response_unconfirmed')
                    raise
                finally:connection.close()
        except Exception:self.send(502,b'{"error":"model_transport_unconfirmed"}')


if __name__=='__main__':ThreadingHTTPServer(('0.0.0.0',8080),Handler).serve_forever()
