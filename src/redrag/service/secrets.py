"""Project- and target-bound encrypted secret references for trusted workers.

Key material must be provided out of band by the deployment environment. This
module is not a key manager or an API for returning credentials to clients.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from psycopg import errors

from redrag.connector.client import Account, Target
from redrag.connector.transport import ConnectorError
from redrag.service.store import Store, StoreError, _id, _target_hash

VAULT_ADMIN_LOCK=5928227285204487477


def _aad(project_id: str, target_id: str, secret_id: str, revision: str, key_revision: str) -> bytes:
    return json.dumps(["redrag-secret-v1", project_id, target_id, secret_id, revision, key_revision], ensure_ascii=True, separators=(",", ":")).encode("ascii")


def read_vault_key(stream) -> bytes:
    """Read one 32-byte key frame from a trusted binary pipe or secret source."""
    try:
        key = stream.read(32)
    except Exception:
        raise StoreError("key_unavailable") from None
    if type(key) is not bytes or len(key) != 32:
        raise StoreError("key_unavailable")
    return key


class SecretVault:
    def __init__(self, store: Store, keys: dict[str, bytes], *, current_revision: str):
        if not isinstance(store, Store) or type(keys) is not dict or not keys or len(keys) > 16:
            raise StoreError("invalid_configuration")
        current_revision = _id(current_revision)
        if current_revision not in keys or any(_id(name) != name or type(key) is not bytes or len(key) != 32 for name, key in keys.items()):
            raise StoreError("invalid_configuration")
        self._store = store
        self._keys = dict(keys)
        self._current = current_revision

    def __repr__(self) -> str:
        return "<SecretVault>"

    def put(self, project_id: str, target_id: str, secret_id: str, revision: str, plaintext: bytes) -> None:
        try:
            with self._store._connect() as db:
                self._put(db, project_id, target_id, secret_id, revision, plaintext)
        except (errors.UniqueViolation, errors.ForeignKeyViolation):
            raise StoreError("conflict") from None

    def _put(self, db, project_id: str, target_id: str, secret_id: str, revision: str, plaintext: bytes) -> None:
        """Insert a reference inside the caller's transaction."""
        project_id, target_id, secret_id, revision = map(_id, (project_id, target_id, secret_id, revision))
        db.execute('SELECT pg_advisory_xact_lock(%s)',(VAULT_ADMIN_LOCK,))
        if type(plaintext) is not bytes or not 1 <= len(plaintext) <= 8192:
            raise StoreError("invalid_configuration")
        key_revision = self._current
        key = self._keys[key_revision]
        fingerprint = hashlib.sha256(b"redrag-vault-key-v1\0" + key).digest()
        for _ in range(4):
            nonce = os.urandom(12)
            reserved = db.execute("INSERT INTO redrag.vault_nonces(key_fingerprint,nonce) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING nonce", (fingerprint, nonce)).fetchone()
            if reserved is not None:
                break
        else:
            raise StoreError("nonce_exhausted")
        ciphertext = AESGCM(key).encrypt(nonce, plaintext, _aad(project_id, target_id, secret_id, revision, key_revision))
        db.execute("INSERT INTO redrag.vault_entries(project_id,target_id,secret_id,revision,key_revision,key_fingerprint,nonce,ciphertext) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", (project_id, target_id, secret_id, revision, key_revision, fingerprint, nonce, ciphertext))

    def read(self, project_id: str, target_id: str, secret_id: str, revision: str) -> bytes:
        project_id, target_id, secret_id, revision = map(_id, (project_id, target_id, secret_id, revision))
        with self._store._connect() as db:
            row = db.execute("SELECT key_revision,key_fingerprint,nonce,ciphertext FROM redrag.vault_entries WHERE project_id=%s AND target_id=%s AND secret_id=%s AND revision=%s", (project_id, target_id, secret_id, revision)).fetchone()
        if row is None:
            raise StoreError("not_found")
        key = self._keys.get(row["key_revision"])
        if key is None or not hmac.compare_digest(hashlib.sha256(b"redrag-vault-key-v1\0" + key).digest(), bytes(row["key_fingerprint"])):
            raise StoreError("key_unavailable")
        try:
            return AESGCM(key).decrypt(bytes(row["nonce"]), bytes(row["ciphertext"]), _aad(project_id, target_id, secret_id, revision, row["key_revision"]))
        except (InvalidTag, ValueError):
            raise StoreError("secret_unavailable") from None

    def account(self, project_id: str, target_id: str, secret_id: str, revision: str, *, target: Target, identity_id: str, expected_subject: str, expected_tenant: str | None, mode: str, api_key_header: str | None = None) -> Account:
        project_id, target_id = map(_id, (project_id, target_id))
        digest = _target_hash(target)
        with self._store._connect() as db:
            row = db.execute("SELECT target_config_hash FROM redrag.targets WHERE project_id=%s AND target_id=%s", (project_id, target_id)).fetchone()
        if row is None or row["target_config_hash"] is None or not hmac.compare_digest(bytes(row["target_config_hash"]), digest):
            raise StoreError("target_mismatch")
        try:
            secret = self.read(project_id, target_id, secret_id, revision).decode("ascii")
            return Account(identity_id, expected_subject, expected_tenant, target.query_url, mode, secret, api_key_header)
        except (UnicodeError, ValueError, ConnectorError):
            raise StoreError("secret_unavailable") from None
