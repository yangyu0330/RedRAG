"""Immutable, target-scoped public HTTPS profiles and out-of-band control proof.

Only public CA/443 egress is supported. No setting admits a private target.
The deployment's internal proxy/DB policy does not enter this module.
"""

from dataclasses import asdict, dataclass
import hashlib
import hmac
import re
import secrets
import time
from urllib.parse import urlsplit

from psycopg import errors
from psycopg.types.json import Jsonb

from redrag.connector.client import _parse_json
from redrag.connector.transport import PublicHTTPS, Budget, Limits, ConnectorError, _origin
from redrag.core.provenance import canonical
from redrag.service.store import StoreError, _id
from redrag.service.web_identity import WebIdentity, LocalIdentityEndpoint, _mapping
from redrag.service.state_control import StateControl, StateWorker, CONTRACT, fingerprint


FORMAT = 'redrag-public-connection-1'
ROLES = {'query':'POST','identity':'GET','normal':'POST','state':'POST'}


def public_path(url):
    host, _ = _origin(url)
    path=urlsplit(url).path
    authority='['+host+']' if ':' in host else host
    if (not re.fullmatch(r'/[A-Za-z0-9._~/-]{0,511}',path) or '//' in path
            or any(part in ('.','..') for part in path.split('/')) or url!='https://'+authority+path):
        raise StoreError('invalid_configuration')
    return path


@dataclass(frozen=True)
class PublicProfile:
    query: str
    identity: str
    normal: str | None = None
    state: str | None = None

    def __post_init__(self):
        try:
            origin=_origin(self.query)
            paths=[]
            for url in asdict(self).values():
                if url is not None:
                    if _origin(url)!=origin:raise ValueError
                    paths.append(public_path(url))
            if len(set(paths))!=len(paths) or '/.well-known/redrag-control' in paths:raise ValueError
        except (TypeError,ValueError,ConnectorError):
            raise StoreError('invalid_configuration') from None

    def to_dict(self):return {'format':FORMAT,**asdict(self)}

    @property
    def fingerprint(self):return hashlib.sha256(canonical(self.to_dict())).digest()

    @classmethod
    def from_dict(cls,value):
        if type(value) is not dict or set(value)!={'format',*ROLES} or value['format']!=FORMAT:
            raise StoreError('invalid_configuration')
        return cls(**{k:value[k] for k in ROLES})


class PublicIdentityEndpoint(LocalIdentityEndpoint):
    """Same identity/normal interface; no inherited loopback request transport."""

    def __init__(self,profile,proof,*,connection_fingerprint=None):
        self.profile,self.proof=profile,proof
        self.identity_url,self.normal_url=profile.identity,profile.normal
        self._path=public_path(profile.identity)
        self._normal_path=public_path(profile.normal) if profile.normal else None
        self.fingerprint=connection_fingerprint or profile.fingerprint
        self._roles={(method,public_path(url)):url for role,method in ROLES.items()
                     if (url:=getattr(profile,role)) is not None}

    def __repr__(self):return '<PublicIdentityEndpoint>'

    def preflight(self):self.proof()

    def observe_planned(self,scope,credential,plan):
        if self._normal_path is None:raise StoreError('normal_observation_unavailable')
        from redrag.core.judge import _plan_fingerprint
        from redrag.service.store import decode_case_plan
        payload=canonical({'format':'redrag-planned-observation-1','scope':scope,
            'plan_fingerprint':_plan_fingerprint(decode_case_plan(plan))})
        try:
            status,body=self._request('POST',self._normal_path,time.monotonic()+60,credential=credential,payload=payload,limit=65536)
            if status!=200:raise ConnectorError('invalid_response')
            return body.decode('utf-8')
        except (ConnectorError,UnicodeError):raise StoreError('normal_observation_unconfirmed') from None

    def path(self,url):
        if url not in (self.profile.query,self.profile.identity,self.profile.normal,self.profile.state):
            raise StoreError('invalid_configuration')
        return public_path(url)

    def validate(self,query_url,identity_url):
        if (query_url,identity_url)!=(self.profile.query,self.profile.identity):
            raise StoreError('invalid_configuration')

    def _request(self,method,path,deadline,*,credential,payload=None,limit=0,observation_headers=None):
        url=self._roles.get((method,path))
        if url is None:raise ConnectorError('target_mismatch')
        try:self.proof()
        except StoreError:raise ConnectorError('tls_unverified') from None
        headers={'Content-Type':'application/json'} if payload is not None else {}
        if credential is not None:
            if type(credential) is not str or not re.fullmatch(r'[\x21-\x7e]{1,4096}',credential):
                raise ConnectorError('invalid_headers')
            headers['Authorization']='Bearer '+credential
        if observation_headers is not None:
            if (type(observation_headers) is not dict or len(observation_headers)>24
                    or sum(len(k)+len(v) for k,v in observation_headers.items())>8192
                    or any(type(k) is not str or not re.fullmatch(r'X-RedRAG-[A-Za-z-]{1,64}',k)
                           or type(v) is not str or not re.fullmatch(r'[\x20-\x7e]{1,4096}',v)
                           for k,v in observation_headers.items())):
                raise ConnectorError('invalid_headers')
            headers.update(observation_headers)
        remaining=deadline-time.monotonic()
        if remaining<=0:raise ConnectorError('timeout')
        response=PublicHTTPS().request(method,url,bound_origin=_origin(url),headers=headers,body=payload,
            budget=Budget(Limits(max_calls=1,request_seconds=min(60,remaining),run_seconds=min(3600,remaining),
                                 response_bytes=limit or 8192)))
        return response.status,response.body if limit and response.status==200 else b''


class PublicStateEndpoint:
    def __init__(self,identity):
        if not identity.profile.state:raise StoreError('state_contract_unavailable')
        self._endpoint=identity
        self._path=identity.path(identity.profile.state)
        # Physical lock identity deliberately excludes project, target, query,
        # mapping, credentials, certificate leaf and connection fingerprint.
        self.fingerprint=fingerprint({'url':identity.profile.state,'contract':CONTRACT})

    def preflight(self):self._endpoint.preflight()

    def exchange(self,request,credential):
        try:
            status,body=self._endpoint._request('POST',self._path,time.monotonic()+10,
                credential=credential.hex(),payload=canonical(request),limit=8192)
            if status!=200:raise StoreError('state_transport_unknown')
            return _parse_json(body)
        except (ConnectorError,ValueError,OSError):
            raise StoreError('state_transport_unknown') from None


class PublicConnections:
    """Resolve an enrolled target, never a URL returned by a target response."""

    def __init__(self,store,vault):
        if vault._store is not store:raise StoreError('invalid_configuration')
        self.store,self.vault=store,vault

    def register(self,project,target,profile,mapping_json):
        project,target=_id(project),_id(target)
        if type(profile) is not PublicProfile:raise StoreError('invalid_configuration')
        try:mapping=asdict(_mapping(_parse_json(mapping_json.encode('utf-8'))))
        except (UnicodeError,ConnectorError):raise StoreError('invalid_configuration') from None
        settings={'query_url':profile.query,'identity_url':profile.identity,'mapping':mapping,
                  'public_profile':profile.to_dict()}
        if profile.normal:settings['normal_observation_url']=profile.normal
        config={'endpoints':profile.to_dict(),'mapping':mapping}
        connection_fingerprint=hashlib.sha256(canonical(config)).digest()
        try:
            with self.store._connect() as db:
                db.execute('INSERT INTO redrag.targets(project_id,target_id,evidence_key_hash) VALUES (%s,%s,%s)',
                    (project,target,secrets.token_bytes(32)))
                db.execute('INSERT INTO redrag.web_identity_targets(project_id,target_id,settings,control_fingerprint) VALUES (%s,%s,%s,%s)',
                    (project,target,Jsonb(settings),connection_fingerprint))
                db.execute('INSERT INTO redrag.web_public_connections(project_id,target_id,profile,fingerprint,challenge) VALUES (%s,%s,%s,%s,%s)',
                    (project,target,Jsonb(config),connection_fingerprint,secrets.token_urlsafe(32)))
        except errors.UniqueViolation:raise StoreError('identity_conflict') from None

    def saved(self,project,target):
        with self.store._connect() as db:
            row=db.execute('SELECT p.*,t.settings,t.control_fingerprint FROM redrag.web_public_connections p JOIN redrag.web_identity_targets t USING(project_id,target_id) WHERE (p.project_id,p.target_id)=(%s,%s)',
                (_id(project),_id(target))).fetchone()
        if row is None:raise StoreError('not_found')
        if row['revoked']:raise StoreError('control_unverified')
        config=row['profile']
        if type(config) is not dict or set(config)!={'endpoints','mapping'}:raise StoreError('control_unverified')
        profile=PublicProfile.from_dict(config['endpoints'])
        expected=hashlib.sha256(canonical(config)).digest()
        settings=row['settings']
        if (not hmac.compare_digest(bytes(row['fingerprint']),expected)
                or not hmac.compare_digest(bytes(row['control_fingerprint']),expected)
                or settings.get('public_profile')!=profile.to_dict() or settings.get('mapping')!=config['mapping']
                or settings.get('query_url')!=profile.query or settings.get('identity_url')!=profile.identity
                or settings.get('normal_observation_url')!=profile.normal):raise StoreError('control_unverified')
        return row,profile

    def verify(self,project,target):
        row,profile=self.saved(project,target)
        # An explicit verification action has its own durable, bounded control
        # budget. Query/identity/state never start an unaccounted proof refresh.
        with self.store._connect() as db:
            reserved=db.execute("""UPDATE redrag.web_public_connections SET
                control_calls=CASE WHEN control_window_end>clock_timestamp() THEN control_calls+1 ELSE 1 END,
                control_window_end=CASE WHEN control_window_end>clock_timestamp() THEN control_window_end ELSE clock_timestamp()+interval '5 minutes' END
                WHERE (project_id,target_id)=(%s,%s) AND NOT revoked
                AND (control_window_end IS NULL OR control_window_end<=clock_timestamp() OR control_calls<12) RETURNING 1""",
                (project,target)).fetchone()
            if reserved is None:raise StoreError('budget_exceeded')
        origin=_origin(profile.query)
        # The expected challenge is not sent as a header, query, or body. The
        # operator must install it independently at this well-known path.
        url='https://'+urlsplit(profile.query).netloc+'/.well-known/redrag-control'
        try:
            response=PublicHTTPS().request('GET',url,bound_origin=origin,headers={},body=None,
                budget=Budget(Limits(max_calls=1,request_seconds=5,run_seconds=5,response_bytes=1024)))
            # Several independently enrolled paths may share one controlled
            # host. A bounded token list avoids replacing another target's
            # out-of-band proof. No expected token is sent in this request.
            tokens=response.body.strip().splitlines()
            if (response.status!=200 or not 1<=len(tokens)<=12
                    or any(re.fullmatch(rb'[A-Za-z0-9_-]{43}',token) is None for token in tokens)
                    or not any(hmac.compare_digest(token,row['challenge'].encode('ascii')) for token in tokens)):
                raise StoreError('control_unverified')
        except ConnectorError:raise StoreError('control_unverified') from None
        with self.store._connect() as db:
            confirmed=db.execute("UPDATE redrag.web_public_connections SET verified_until=clock_timestamp()+interval '5 minutes' WHERE (project_id,target_id)=(%s,%s) AND fingerprint=%s AND challenge=%s AND NOT revoked RETURNING 1",
                (project,target,bytes(row['fingerprint']),row['challenge'])).fetchone()
            if confirmed is None:raise StoreError('control_unverified')

    def require_proof(self,project,target):
        with self.store._connect() as db:
            row=db.execute('SELECT verified_until>clock_timestamp() AS active,revoked FROM redrag.web_public_connections WHERE (project_id,target_id)=(%s,%s)',
                (project,target)).fetchone()
        if row is None or row['revoked']:raise StoreError('control_unverified')
        if row['active'] is not True:raise StoreError('control_unverified')

    def identity_for(self,project,target):
        row,profile=self.saved(project,target)
        endpoint=PublicIdentityEndpoint(profile,lambda:self.require_proof(project,target),connection_fingerprint=bytes(row['fingerprint']))
        return WebIdentity(self.store,self.vault,endpoint,target_scope=(project,target))

    def state_for(self,project,target):
        identity=self.identity_for(project,target)
        return StateWorker(StateControl(self.store),self.vault,PublicStateEndpoint(identity._endpoint),target_scope=(project,target))

    def enrolled(self):
        with self.store._connect() as db:
            return db.execute('SELECT project_id,target_id FROM redrag.web_public_connections WHERE NOT revoked ORDER BY project_id,target_id').fetchall()

    def is_public(self,project,target):
        with self.store._connect() as db:
            return db.execute('SELECT 1 FROM redrag.web_public_connections WHERE (project_id,target_id)=(%s,%s)',
                (_id(project),_id(target))).fetchone() is not None

    def targets(self,project):
        with self.store._connect() as db:
            return db.execute('SELECT target_id,settings FROM redrag.web_identity_targets WHERE project_id=%s ORDER BY target_id',
                (_id(project),)).fetchall()

    def work_window(self,project,target,seconds):
        if type(seconds) is not int or not 0<=seconds<=240:raise StoreError('invalid_configuration')
        with self.store._connect() as db:
            row=db.execute("SELECT verified_until>clock_timestamp()+(%s*interval '1 second') AS ready FROM redrag.web_public_connections WHERE (project_id,target_id)=(%s,%s) AND NOT revoked",
                (seconds+60,project,target)).fetchone()
        return row is not None and row['ready'] is True
