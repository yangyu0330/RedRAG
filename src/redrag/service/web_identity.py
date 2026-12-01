"""Local app enrollment and read-only authentication checks."""

from dataclasses import asdict
import hashlib
import hmac
import http.client
import re
import secrets
import ssl
import time
from urllib.parse import urlsplit

from psycopg import errors
from psycopg.types.json import Jsonb

from redrag.connector.client import JsonMapping, _get, _parse_json
from redrag.connector.transport import ConnectorError, _DeadlineSocket, _remaining
from redrag.core.provenance import canonical
from redrag.service.secrets import SecretVault
from redrag.service.store import Store, StoreError, _id, _new_id
from redrag.service.web_archive import FILE_LIMIT


_IDENTITY_LIMIT = 8192
_ACCOUNT_KEY_REVISION = "1"
_MAPPING_FIELDS = frozenset(JsonMapping.__dataclass_fields__)


def _loopback_url(url: str) -> tuple[int, str]:
    try:
        parsed = urlsplit(url)
        port = parsed.port
        path = parsed.path
        if (
            port is None or port < 1 or url != f"https://127.0.0.1:{port}{path}"
            or not re.fullmatch(r"/[A-Za-z0-9._~/-]{0,511}", path)
            or "//" in path or any(part in (".", "..") for part in path.split("/"))
        ):
            raise ValueError
        return port, path
    except (TypeError, ValueError):
        raise StoreError("invalid_configuration") from None


def _mapping(value: dict) -> JsonMapping:
    try:
        if type(value) is not dict or set(value) - _MAPPING_FIELDS:
            raise ValueError
        if any(path is not None and type(path) is not list for path in value.values()):
            raise ValueError
        return JsonMapping(**{name: None if path is None else tuple(path) for name, path in value.items()})
    except (TypeError, ValueError, ConnectorError):
        raise StoreError("invalid_configuration") from None


def _expected_principal(snapshot: dict, identity_id: str) -> tuple[str, str | None]:
    identity = next((item for item in snapshot["identities"] if item["identity_id"] == identity_id), None)
    if identity is None or identity["tenant_status"] != "known":
        raise StoreError("invalid_configuration")
    return identity["subject_id"], identity["tenant_id"]


class LocalIdentityEndpoint:
    """Send credentials only to the pinned first-party TLS endpoint."""

    def __init__(self, identity_url: str, certificate: bytes, *, normal_url: str | None = None):
        port, path = _loopback_url(identity_url)
        normal_path = None
        if normal_url is not None:
            normal_port, normal_path = _loopback_url(normal_url)
            if normal_port != port or normal_path == path:
                raise StoreError("invalid_configuration")
        try:
            pem = certificate.decode("ascii").strip()
            der = ssl.PEM_cert_to_DER_cert(pem)
            tls = ssl.create_default_context(cadata=pem)
        except (AttributeError, ValueError, ssl.SSLError):
            raise StoreError("invalid_configuration") from None
        self.identity_url = identity_url
        self.normal_url, self._normal_path = normal_url, normal_path
        self._port = port
        self._path = path
        self._tls = tls
        self._certificate_digest = hashlib.sha256(der).digest()
        self.fingerprint = hashlib.sha256(
            b"redrag-local-app-v1\0" + identity_url.encode("ascii") + b"\0" + self._certificate_digest
        ).digest()

    def __repr__(self) -> str:
        return "<LocalIdentityEndpoint>"

    def validate(self, query_url: str, identity_url: str) -> None:
        query_port, _ = _loopback_url(query_url)
        if query_port != self._port or identity_url != self.identity_url:
            raise StoreError("invalid_configuration")

    def path(self, url: str) -> str:
        port, path = _loopback_url(url)
        if port != self._port:
            raise StoreError("invalid_configuration")
        return path

    def _request(self, method: str, path: str, deadline: float, *, credential: str | None,
                 payload: bytes | None = None, limit: int = 0, observation_headers: dict | None = None) -> tuple[int, bytes]:
        connection = http.client.HTTPSConnection("127.0.0.1", self._port, context=self._tls, timeout=_remaining(deadline))
        connection.set_debuglevel(0)
        headers = {"Connection": "close", "Accept-Encoding": "identity"}
        if observation_headers is not None:
            if (type(observation_headers) is not dict or len(observation_headers) > 24
                    or any(type(name) is not str or not re.fullmatch(r"X-RedRAG-[A-Za-z-]{1,64}",name)
                           or type(value) is not str or len(value) > 4096 or not re.fullmatch(r"[\x20-\x7e]+",value)
                           for name,value in observation_headers.items())
                    or sum(len(k)+len(v) for k,v in observation_headers.items()) > 8192):
                raise ConnectorError("invalid_configuration")
            headers.update(observation_headers)
        if credential is not None:
            headers["Authorization"] = "Bearer " + credential
        if payload is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.connect()
            peer = connection.sock.getpeercert(binary_form=True)
            if not peer or not hmac.compare_digest(hashlib.sha256(peer).digest(), self._certificate_digest):
                raise ConnectorError("tls_unverified")
            connection.sock = _DeadlineSocket(connection.sock, deadline)
            connection.request(method, path, body=payload, headers=headers)
            with connection.getresponse() as response:
                if not limit or response.status != 200:
                    return response.status, b""
                if payload is not None and response.headers.get_content_type() != "application/json":
                    raise ConnectorError("invalid_response")
                lengths = response.headers.get_all("Content-Length", [])
                if response.headers.get_all("Transfer-Encoding") or response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ConnectorError("invalid_response")
                if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,8}", lengths[0]) or int(lengths[0]) > limit:
                    raise ConnectorError("invalid_response")
                declared = int(lengths[0])
                data = response.read(declared)
                if len(data) != declared:
                    raise ConnectorError("invalid_response")
                return response.status, data
        except ssl.SSLError:
            raise ConnectorError("tls_unverified") from None
        except (OSError, ValueError, http.client.HTTPException):
            raise ConnectorError("connection_failed") from None
        finally:
            connection.close()

    def _read_identity(self, deadline: float, *, credential: str | None = None) -> tuple[int, bytes]:
        return self._request("GET", self._path, deadline, credential=credential, limit=_IDENTITY_LIMIT if credential else 0)

    def observe_normal(self, scope: dict, credential: str) -> str:
        if self._normal_path is None:
            raise StoreError("normal_observation_unavailable")
        payload = canonical({"format": "redrag-normal-observation-v1", "scope": scope})
        try:
            status, data = self._request("POST", self._normal_path, time.monotonic() + 60,
                                         credential=credential, payload=payload, limit=FILE_LIMIT)
            if status != 200:
                raise ConnectorError("invalid_response")
            return data.decode("utf-8")
        except (ConnectorError, UnicodeError):
            raise StoreError("normal_observation_unconfirmed") from None

    def check(self, credential: str, mapping: JsonMapping, expected: tuple[str, str | None]) -> str:
        deadline = time.monotonic() + 5
        try:
            status, _ = self._read_identity(deadline)
            if status not in (401, 403):
                return "authentication_unverified"
            status, body = self._read_identity(deadline, credential=credential)
            if status in (401, 403):
                return "authentication_failed"
            if status != 200:
                return "identity_unavailable"
            observed = _parse_json(body)
            principal = _get(observed, mapping.subject), _get(observed, mapping.tenant)
        except ConnectorError as error:
            return "control_unverified" if error.code == "tls_unverified" else "identity_unavailable"
        return "verified" if principal == expected else "identity_mismatch"


class WebIdentity:
    """Project-scoped enrollment stored alongside independent review policies."""

    def __init__(self, store: Store, vault: SecretVault, endpoint: LocalIdentityEndpoint, *, target_scope=None):
        if vault._store is not store:
            raise StoreError("invalid_configuration")
        self._store, self._vault, self._endpoint = store, vault, endpoint
        self.target_scope = None if target_scope is None else tuple(map(_id,target_scope))
        if self.target_scope is not None and len(self.target_scope)!=2:
            raise StoreError('invalid_configuration')

    def require_target(self, project: str, target: str) -> None:
        if self.target_scope is not None and (project,target)!=self.target_scope:
            raise StoreError('not_found')

    @property
    def identity_url(self) -> str:
        return self._endpoint.identity_url

    @property
    def endpoint_fingerprint(self) -> bytes:
        return self._endpoint.fingerprint

    @property
    def vault(self) -> SecretVault:
        return self._vault

    def normal_available(self, settings: dict, endpoint_fingerprint: bytes) -> bool:
        normal_url = self._endpoint.normal_url
        return bool(normal_url and settings.get("normal_observation_url") == normal_url
                    and hmac.compare_digest(endpoint_fingerprint, self._endpoint.fingerprint))

    def normal_credential(self, project_id: str, target_id: str, account_id: str, secret_revision: str,
                          settings: dict, trusted_identity: dict) -> str:
        self.require_target(project_id,target_id)
        preflight = getattr(self._endpoint, "preflight", None)
        if preflight is not None:
            preflight()
        try:
            credential = self._vault.read(project_id, target_id, account_id, secret_revision).decode("ascii")
        except (StoreError, UnicodeError):
            raise StoreError("normal_observation_identity_required") from None
        expected = trusted_identity["subject_id"], trusted_identity["tenant_id"]
        status = self._endpoint.check(credential, _mapping(settings["mapping"]), expected)
        if status == "control_unverified":
            raise StoreError("control_unverified")
        if status != "verified":
            raise StoreError("normal_observation_identity_required")
        return credential

    def observe_normal(self, scope: dict, credential: str) -> str:
        self.require_target(scope.get('project_id'),scope.get('target_id'))
        return self._endpoint.observe_normal(scope, credential)

    def observe_planned(self, scope: dict, credential: str, plan: dict) -> str:
        self.require_target(scope.get('project_id'),scope.get('target_id'))
        method=getattr(self._endpoint,'observe_planned',None)
        if method is None:raise StoreError('normal_observation_unavailable')
        return method(scope,credential,plan)

    def register_target(self, project_id: str, target_id: str, query_url: str, identity_url: str, mapping_json: str) -> None:
        self.require_target(project_id,target_id)
        target_id = _id(target_id)
        self._endpoint.validate(query_url, identity_url)
        try:
            settings = {"query_url": query_url, "identity_url": identity_url,
                        "mapping": asdict(_mapping(_parse_json(mapping_json.encode("utf-8"))))}
        except (ConnectorError, UnicodeError):
            raise StoreError("invalid_configuration") from None
        if self._endpoint.normal_url is not None:
            settings["normal_observation_url"] = self._endpoint.normal_url
        try:
            with self._store._connect() as db:
                # Vault ownership uses the common target registry. A null runtime
                # configuration hash leaves this app ineligible for run dispatch.
                db.execute("INSERT INTO redrag.targets(project_id,target_id,evidence_key_hash) VALUES (%s,%s,%s)",
                           (project_id, target_id, secrets.token_bytes(32)))
                db.execute(
                    "INSERT INTO redrag.web_identity_targets VALUES (%s,%s,%s,%s)",
                    (project_id, target_id, Jsonb(settings), self._endpoint.fingerprint),
                )
        except errors.UniqueViolation:
            raise StoreError("identity_conflict") from None

    def targets(self, project_id: str) -> list[dict]:
        with self._store._connect() as db:
            return db.execute(
                "SELECT target_id, settings FROM redrag.web_identity_targets WHERE project_id=%s ORDER BY target_id",
                (project_id,),
            ).fetchall()

    def target(self, project_id: str, target_id: str) -> dict:
        self.require_target(project_id,target_id)
        target_id = _id(target_id)
        with self._store._connect() as db:
            target = db.execute(
                "SELECT settings FROM redrag.web_identity_targets WHERE (project_id,target_id)=(%s,%s)",
                (project_id, target_id),
            ).fetchone()
            if target is None:
                raise StoreError("not_found")
            target["accounts"] = db.execute(
                """
                SELECT account_id,policy_id,policy_revision,identity_id,checked_at,check_status
                FROM redrag.web_identity_accounts WHERE (project_id,target_id)=(%s,%s)
                ORDER BY identity_id,policy_id,policy_revision
                """,
                (project_id, target_id),
            ).fetchall()
            return target

    def register_account(self, project_id: str, target_id: str, policy_id: str, policy_revision: str, identity_id: str, credential: str) -> None:
        self.require_target(project_id,target_id)
        target_id, policy_id, policy_revision, identity_id = map(_id, (target_id, policy_id, policy_revision, identity_id))
        if type(credential) is not str or not re.fullmatch(r"[\x21-\x7e]{1,4096}", credential):
            raise StoreError("invalid_configuration")
        scope = (project_id, target_id)
        account_id = _new_id()
        try:
            with self._store._connect() as db:
                policy = db.execute(
                    """
                    SELECT p.snapshot FROM redrag.web_review_policies p
                    JOIN redrag.web_identity_targets t USING (project_id,target_id)
                    WHERE (p.project_id,p.target_id,p.policy_id,p.revision)=(%s,%s,%s,%s)
                    """,
                    (*scope, policy_id, policy_revision),
                ).fetchone()
                if policy is None:
                    raise StoreError("not_found")
                _expected_principal(policy["snapshot"], identity_id)
                self._vault._put(db, *scope, account_id, _ACCOUNT_KEY_REVISION, credential.encode("ascii"))
                db.execute(
                    """
                    INSERT INTO redrag.web_identity_accounts
                    (project_id,target_id,account_id,policy_id,policy_revision,identity_id,secret_revision)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (*scope, account_id, policy_id, policy_revision, identity_id, _ACCOUNT_KEY_REVISION),
                )
        except errors.UniqueViolation:
            raise StoreError("identity_conflict") from None

    def check_account(self, project_id: str, target_id: str, account_id: str) -> None:
        self.require_target(project_id,target_id)
        key = (project_id, _id(target_id), _id(account_id))
        with self._store._connect() as db:
            row = db.execute(
                """
                UPDATE redrag.web_identity_accounts a SET check_sequence=a.check_sequence+1
                FROM redrag.web_identity_targets t, redrag.web_review_policies p
                WHERE (a.project_id,a.target_id,a.account_id)=(%s,%s,%s)
                    AND (t.project_id,t.target_id)=(a.project_id,a.target_id)
                    AND (p.project_id,p.target_id,p.policy_id,p.revision)
                       =(a.project_id,a.target_id,a.policy_id,a.policy_revision)
                RETURNING a.identity_id,a.secret_revision,a.check_sequence,t.settings,t.control_fingerprint,p.snapshot
                """,
                key,
            ).fetchone()
        if row is None:
            raise StoreError("not_found")
        if not hmac.compare_digest(row["control_fingerprint"], self._endpoint.fingerprint):
            status = "connection_profile_changed"
        else:
            self._endpoint.validate(row["settings"]["query_url"], row["settings"]["identity_url"])
            mapping = _mapping(row["settings"]["mapping"])
            expected = _expected_principal(row["snapshot"], row["identity_id"])
            try:
                credential = self._vault.read(*key, row["secret_revision"]).decode("ascii")
            except (StoreError, UnicodeError):
                status = "credential_unavailable"
            else:
                status = self._endpoint.check(credential, mapping, expected)
        with self._store._connect() as db:
            db.execute(
                """
                UPDATE redrag.web_identity_accounts SET checked_at=clock_timestamp(),check_status=%s
                WHERE (project_id,target_id,account_id)=(%s,%s,%s) AND check_sequence=%s
                """,
                (status, *key, row["check_sequence"]),
            )
