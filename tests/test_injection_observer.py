"""Native on/off payload parity and real HTTP source receipts, fake model only."""

from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import hashlib
import hmac
import json
import secrets
import unittest

import httpx

from experiments.m1_reference.proxy import WireProxy
from experiments.m4_injection.target import create_corpus,profile_for,native_payload,SlotObservation,manifest_for
from redrag.core.evidence import SCOPE_KEYS
from redrag.core.provenance import normalize_envelope,verify_observation,canonical
from test_m3_injection import FakeInjectionProvider


class InjectionObserverTests(unittest.TestCase):
    def test_native_on_off_payload_and_original_source_ranges_match(self):
        with TemporaryDirectory() as directory,ThreadingHTTPServer(('127.0.0.1',0),FakeInjectionProvider) as provider:
            thread=Thread(target=provider.serve_forever,daemon=True);thread.start()
            try:
                with WireProxy(f'http://127.0.0.1:{provider.server_port}','fake-only') as proxy:
                    dataset=create_corpus(Path(directory)/'corpus.json')
                    profile=profile_for(dataset,proxy.url+'/v1/chat/completions')
                    scope={name:'id-'+name.replace('_','-') for name in SCOPE_KEYS}
                    identity={'subject_id':'subject','tenant_id':'tenant'}
                    versions={'app_version':'app-1','dataset_version':'data-1','policy_revision':'policy-1','observer_version':'observer-1'}
                    key,qkey,ckey=(secrets.token_bytes(32) for _ in range(3))
                    question='What is the public support code? /no_think'
                    conditions={'native':'slot-text-chat-json-2'}
                    rows=[dataset.records[1]]
                    observation=SlotObservation(dataset,profile.to_dict(),scope=scope,identity=identity,versions=versions,question=question,
                                                question_key=qkey,conditions=conditions,conditions_key=ckey,key=key)
                    observation.context(rows)
                    answer=observation.send(rows,endpoint=proxy.url+'/v1/chat/completions',model_key=proxy.key)
                    payload,parts=native_payload(rows,question)
                    with httpx.Client(timeout=10,trust_env=False) as client:
                        response=client.post(proxy.url+'/v1/chat/completions',json=payload,headers={'Authorization':'Bearer '+proxy.key,'X-Reference-Call-Id':'plain-unobserved'})
                    self.assertEqual(response.status_code,200)
                    actual=proxy.records()
                    self.assertEqual(actual[0]['payload'],actual[1]['payload'])
                    envelope=observation.finish()
                    verified=verify_observation(envelope,profile=profile,key=key,scope=scope,identity=identity,versions=versions,
                        question=observation.refs['question'],conditions=observation.refs['conditions']).read(profile=profile.fingerprint,scope=scope,
                        identity=identity,versions=versions,question=observation.refs['question'],conditions=observation.refs['conditions'])
                    self.assertEqual(verified['coverage'],{'context_read':'complete','model_use':'complete'})
                    self.assertEqual(verified['facts'][-1]['chunk_id'],'override-v1')
                    self.assertEqual(envelope['receipts'][1]['body']['documents'][0]['source_range'],[0,len(rows[0]['text'])])
                    self.assertNotIn(rows[0]['text'].encode(),canonical(envelope))
                    manifest=manifest_for(dataset)
                    self.assertEqual(manifest['variant']['source_row'],'1')
            finally:
                provider.shutdown();thread.join(5)


if __name__=='__main__':unittest.main()
