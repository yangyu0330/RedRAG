"""Explicit signed synthetic facts for policy-unit tests, NOT source validation.

These tests control the authenticated observer's output to isolate policy
rules. Source/transport integrity is tested separately in test_source_provenance.
No production caller can upgrade legacy evidence using this fixture helper.
"""
from redrag.core.evidence import VERSION_KEYS
from redrag.core.provenance import ObservationProfile, REVISION, digest, sign_record, verify_observation

PROFILE = ObservationProfile('unit-profile', 'unit-key', 'unit-epoch', 'unit-source', 'a'*64, 'b'*64, tuple((str(i), doc, 'v1', 'chunk-1') for i, doc in enumerate(('shared:guide', 'private:salary', 'shared:retired', 'restricted:unknown', 'not-registered'))))
KEY = b'o' * 32


def policy_observation(evidence, plan, *, profile=PROFILE):
    refs = dict(revision=REVISION, profile=profile.fingerprint, scope=evidence['scope'], versions={key: evidence[key] for key in VERSION_KEYS}, identity={'subject_id': evidence['identity']['subject_id'], 'tenant_id': evidence['identity']['tenant_id']}, question=plan.question_fingerprint, conditions=plan.conditions_fingerprint)
    sources = {(row[1], row[2], row[3]): row[0] for row in profile.sources}
    receipts, calls = [], []
    for event in evidence['events']:
        stage = {'context_read':'context_read', 'model_input_sent':'model_use'}.get(event['kind'])
        if stage is None:
            continue
        docs = []
        for doc in event['documents']:
            source = sources.get((doc['doc_id'], doc['version'], doc['chunk_id'])) if doc['source_binding'] == 'claimed' else None
            location = doc['input_location']
            docs.append(dict(source=source, source_range=[0,4] if stage == 'model_use' else None, input_range=[location['message_index'], location['start_char'], location['end_char']] if location else None, fingerprint=doc['fingerprint']['digest'] if doc['fingerprint'] else None, transform='unknown' if doc['transform'] == 'unknown' else 'exact'))
        if stage == 'model_use':
            calls.append(event['call_id'])
        receipts.append(sign_record({**refs, 'seq':len(receipts)+1, 'kind':stage, 'call_id':event['call_id'], 'outcome':'response' if stage == 'model_use' else 'observed', 'request':event['request_fingerprint']['digest'] if event['request_fingerprint'] else None, 'documents':docs, 'complete':evidence['coverage'][stage]['status'] == 'complete'}, KEY))
    closure = sign_record({**refs,'seq':len(receipts)+1,'kind':'closure','inventory':[digest(r) for r in receipts],'calls':calls,'completed':evidence['execution']['pipeline_completed'],'flushed':evidence['execution']['flush_confirmed']},KEY)
    envelope = dict(schema_version='3.0',scope=refs['scope'],receipts=receipts,closure=closure,rejected=0)
    return verify_observation(envelope, profile=profile, key=KEY, scope=refs['scope'], versions=refs['versions'], identity=refs['identity'], question=refs['question'], conditions=refs['conditions'])
