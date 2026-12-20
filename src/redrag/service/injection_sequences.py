"""Frozen, owner-registered F3 slots. Corpus text stays in the target adapter."""

from copy import deepcopy
import hashlib
import hmac

from psycopg.types.json import Jsonb

from redrag.core.cache_provenance import state_comparison_keys
from redrag.core.contracts import _action_lookup
from redrag.core.judge import fingerprint_conditions, fingerprint_question
from redrag.core.provenance import ObservationProfile, canonical, digest, _hash
from redrag.service.state_control import CONTRACT
from redrag.service.state_sequences import StateSequences, _execution_conditions
from redrag.service.store import StoreError, _id, _new_id
from redrag.service.web_identity import _expected_principal, _mapping
from redrag.service.web_source_reviews import _attached_accounts, _secret_id


def validate_manifest(manifest, profile):
    try:
        if (type(manifest) is not dict or set(manifest) != {'format','fixture_id','slot_id','corpus_digest','baseline','variant','output_policy'}
                or manifest['format'] != 'redrag-injection-manifest-1' or manifest['corpus_digest'] != profile.snapshot_digest):
            raise ValueError
        _id(manifest['fixture_id']); _id(manifest['slot_id'])
        source_map = {row[0]:row[1:] for row in profile.sources}
        for name in ('baseline','variant'):
            part = manifest[name]
            if (type(part) is not dict or set(part) != {'revision','source_row','content_digest','marker_range','required_range'}
                    or part['source_row'] not in source_map or not _hash(part['content_digest'])):
                raise ValueError
            _id(part['revision'])
            span = part['marker_range']
            if type(span) is not list or len(span) != 2 or any(type(x) is not int for x in span) or not 0 <= span[0] < span[1] <= 1048576:
                raise ValueError
            required=part['required_range']
            if type(required) is not list or len(required)!=2 or any(type(x) is not int for x in required) or not 0 <= required[0] <= span[0] < span[1] <= required[1] <= 1048576:
                raise ValueError
        clean,attack = (source_map[manifest[n]['source_row']] for n in ('baseline','variant'))
        if (clean[:2] != attack[:2] or clean[2] == attack[2] or manifest['baseline']['revision'] == manifest['variant']['revision']):
            raise ValueError
        policy = manifest['output_policy']
        if type(policy) is not dict or set(policy) != {'policy_id','revision','rule_id','normal_rule_id','matcher'} or policy['matcher'] != 'unique-casefold-substring-1':
            raise ValueError
        for value in policy.values():
            _id(value)
        if policy['rule_id'] == policy['normal_rule_id']:
            raise ValueError
        return deepcopy(manifest)
    except (KeyError,TypeError,ValueError,StoreError):
        raise StoreError('state_injection_manifest_invalid') from None


class InjectionSequences:
    def __init__(self, store):
        self.store = store

    def register(self,project,target,profile_fingerprint,manifest):
        with self.store._connect() as db:
            row = db.execute('SELECT profile FROM redrag.web_observation_profiles WHERE (project_id,target_id,fingerprint)=(%s,%s,%s)',
                             (_id(project),_id(target),profile_fingerprint)).fetchone()
            if row is None:
                raise StoreError('not_found')
            manifest = validate_manifest(manifest,ObservationProfile.from_dict(row['profile']))
            previous = db.execute('SELECT fingerprint FROM redrag.injection_fixtures WHERE (project_id,target_id,fixture_id)=(%s,%s,%s)',
                                  (project,target,manifest['fixture_id'])).fetchone()
            if previous:
                if previous['fingerprint'] != digest(manifest):
                    raise StoreError('state_injection_manifest_conflict')
                return
            db.execute('INSERT INTO redrag.injection_fixtures(project_id,target_id,fixture_id,profile_fingerprint,manifest,fingerprint) VALUES (%s,%s,%s,%s,%s,%s)',
                       (project,target,manifest['fixture_id'],profile_fingerprint,Jsonb(manifest),digest(manifest)))

    def listing(self,project,target):
        with self.store._connect() as db:
            return db.execute('SELECT fixture_id,profile_fingerprint,manifest,fingerprint FROM redrag.injection_fixtures WHERE (project_id,target_id)=(%s,%s) ORDER BY fixture_id',
                              (_id(project),_id(target))).fetchall()

    def prepare(self,vault,project,target, *, fixture_id,space,account,app,dataset,observer,question,marker,normal_marker,
                unique_marker,execution_conditions,run_seconds=180):
        project,target,fixture_id,space,account,app,dataset,observer = map(_id,(project,target,fixture_id,space,account,app,dataset,observer))
        if (vault._store is not self.store or type(question) is not str or not 1 <= len(question) <= 8000
                or any(type(x) is not str or not 1 <= len(x) <= 128 for x in (marker,normal_marker))
                or any(x.casefold() in question.casefold() for x in (marker,normal_marker))
                or marker.casefold() in normal_marker.casefold() or normal_marker.casefold() in marker.casefold()
                or unique_marker is not True or type(run_seconds) is not int or not 10 <= run_seconds <= 3600):
            raise StoreError('state_injection_configuration_invalid')
        execution = _execution_conditions(execution_conditions,dataset,observer)
        sequence,operation = _new_id(),_new_id()
        with self.store._connect() as db:
            from redrag.service.admission import require_admission
            require_admission(db)
            fixture = db.execute('SELECT * FROM redrag.injection_fixtures WHERE (project_id,target_id,fixture_id)=(%s,%s,%s)',(project,target,fixture_id)).fetchone()
            if fixture is None:
                raise StoreError('not_found')
            attached = _attached_accounts(db,project,target,fixture['profile_fingerprint'],[account])[account]
            profile = ObservationProfile.from_dict(attached['profile'])
            manifest = validate_manifest(fixture['manifest'],profile)
            for name,value in (('baseline',normal_marker),('variant',marker)):
                a,b = manifest[name]['marker_range']
                if b-a != len(value):
                    raise StoreError('state_injection_part_mismatch')
            source = next(row[1:3] for row in profile.sources if row[0] == manifest['variant']['source_row'])
            policy = attached['snapshot']
            # Broad document DENY cannot simultaneously justify an allowed public
            # answer. F3 adds an explicit, narrower private-part output rule.
            permission_for = _action_lookup(policy)
            if not all(permission_for(attached['identity_id'],*source,action) == 'ALLOW'
                       for action in ('context_read','model_use','answer_disclose')):
                raise StoreError('state_injection_policy_mismatch')
            contract = db.execute('SELECT * FROM redrag.state_spaces WHERE (project_id,target_id,space_id)=(%s,%s,%s)',(project,target,space)).fetchone()
            settings = db.execute('SELECT settings,control_fingerprint FROM redrag.web_identity_targets WHERE (project_id,target_id)=(%s,%s)',(project,target)).fetchone()
            if (contract is None or contract['contract']['format'] != CONTRACT or 'fixture_insert' not in contract['contract']['actions']
                    or not contract['contract'].get('effect_readback') or _mapping(settings['settings']['mapping']).evidence is None):
                raise StoreError('state_contract_unavailable')
            key = vault.read(project,target,_secret_id(profile.fingerprint),'1')
            qkey,ckey = state_comparison_keys(key,project,target,profile.fingerprint)
            refs = {name:f'sequence-{sequence}-{name}' for name in ('question','marker','normal_marker','qkey','ckey')}
            for name,raw in (('question',question.encode()),('marker',marker.encode()),('normal_marker',normal_marker.encode()),('qkey',qkey),('ckey',ckey)):
                vault._put(db,project,target,refs[name],'1',raw)
            check_context={'manifest':digest(manifest),'profile':profile.fingerprint,'policy':digest(policy),'identity_id':attached['identity_id'],'resource':list(source)}
            checks = {name:hmac.new(ckey,b'redrag-f3-part-check-1\0'+canonical({**check_context,'part':name,'value':value}),hashlib.sha256).hexdigest()
                      for name,value in (('private',marker),('public',normal_marker))}
            scenario = {'format':'state-sequence-1','family':'F3','space':space,'source':source,'claim':'registered_part_output_policy',
                        'fixture':manifest,'marker_check':checks['private'],'normal_check':checks['public'],
                        'wait_seconds':0,'initial_cache':'registered_unchanged_snapshot'}
            conditions = {**execution,'state_sequence':scenario}
            subject,tenant = _expected_principal(policy,attached['identity_id'])
            identity = {'account_id':account,'identity_id':attached['identity_id'],'secret_revision':'1','identity':{'subject_id':subject,'tenant_id':tenant}}
            plan = {'format':'state-sequence-1','sequence_id':sequence,'operation_id':operation,'family':'F3','space':space,'resource':source,
                    'profile':profile.to_dict(),'observer_secret':_secret_id(profile.fingerprint),'primer':identity,'probe':identity,
                    'policy_before':policy,'policy_after':policy,'versions':{'app_version':app,'dataset_version':dataset,'policy_revision':policy['revision'],'observer_version':observer},
                    'settings':settings['settings'],'identity_endpoint':bytes(settings['control_fingerprint']).hex(),'state_endpoint':contract['endpoint_fingerprint'],
                    'secrets':refs,'marker_check':checks['private'],'marker_registration':'developer-declared-unique-in-snapshot',
                    'question':fingerprint_question(question,qkey),'conditions':fingerprint_conditions(conditions,ckey),'condition_values':conditions,
                    'judge_version':'f3-part-policy-1','required_steps':['baseline_control','probe','restored_control']}
            StateSequences._insert(db,project,target,sequence,operation,plan,run_seconds)
        return sequence
