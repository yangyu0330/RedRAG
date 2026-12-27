"""Local browser accounts and ownership using the existing project registry."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import re
import secrets
import unicodedata

from psycopg import errors

from redrag.service.store import Store, StoreError, _id, _new_id, _token_hash


SESSION_SECONDS = 12 * 60 * 60
_USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z", re.ASCII)


def _username(value: str) -> str:
    if type(value) is not str or _USERNAME.fullmatch(value) is None:
        raise StoreError("invalid_username")
    return value.lower()


def _password(value: str) -> bytes:
    try:
        encoded = value.encode("utf-8") if type(value) is str else b""
    except UnicodeError:
        encoded = b""
    if not 12 <= len(encoded) <= 1024:
        raise StoreError("invalid_password")
    return encoded


def _password_hash(password: bytes, salt: bytes) -> bytes:
    return hashlib.scrypt(password, salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024 * 1024, dklen=32)


def _project_name(name: str) -> str:
    if type(name) is not str or not 1 <= len(name.strip()) <= 100 or any(unicodedata.category(char) in {"Cc", "Cs"} for char in name):
        raise StoreError("invalid_project_name")
    return name.strip()


class WebStore:
    def __init__(self, store: Store):
        self._store = store

    def provision_user(self, username: str, password: str) -> None:
        username = _username(username)
        salt = secrets.token_bytes(16)
        digest = _password_hash(_password(password), salt)
        try:
            with self._store._connect() as db:
                db.execute("INSERT INTO redrag.web_users(username,password_salt,password_hash) VALUES (%s,%s,%s)", (username, salt, digest))
        except errors.UniqueViolation:
            raise StoreError("user_exists") from None

    def reset_password(self, username: str, password: str) -> None:
        username=_username(username);salt=secrets.token_bytes(16)
        encoded=_password_hash(_password(password),salt)
        with self._store._connect() as db:
            row=db.execute('UPDATE redrag.web_users SET password_salt=%s,password_hash=%s WHERE username=%s RETURNING 1',
                (salt,encoded,username)).fetchone()
            if row is None:raise StoreError('not_found')
            db.execute('DELETE FROM redrag.web_sessions WHERE username=%s',(username,))
            db.execute('DELETE FROM redrag.web_user_recovery WHERE username=%s',(username,))
            self._revoke_devices(db, username)

    @staticmethod
    def _revoke_devices(db, username):
        from redrag.service.suite_team import revoke_access
        revoke_access(db, username)
        db.execute("""
            UPDATE redrag.guided_devices SET state='revoked', token_hash=NULL
            WHERE project_id IN (SELECT project_id FROM redrag.web_projects WHERE username=%s)
        """, (username,))
        db.execute("""
            UPDATE redrag.guided_runs SET status='cancelled', updated_at=clock_timestamp()
            WHERE status='waiting'
            AND project_id IN (SELECT project_id FROM redrag.web_projects WHERE username=%s)
        """, (username,))

    def enroll(self, username: str, password: str, *, recovery: str | None = None) -> str:
        """Create or recover a workspace user. Return a new single-use recovery value once."""
        with self._enrollment(username, password, recovery) as (_, _, code):
            return code

    def enroll_session(self, username: str, password: str, *, recovery: str | None = None,
                       previous: str | None = None) -> tuple[str, str]:
        """Commit enrollment, revocation and a fresh browser session together."""
        with self._enrollment(username, password, recovery) as (db, user, code):
            return code, self._new_session(db, user, previous)

    @contextmanager
    def _enrollment(self, username, password, recovery):
        username = _username(username)
        salt = secrets.token_bytes(16)
        encoded = _password_hash(_password(password), salt)
        code = secrets.token_urlsafe(32)
        try:
            with self._store._connect() as db:
                if recovery is None:
                    db.execute("INSERT INTO redrag.web_users VALUES (%s,%s,%s)", (username, salt, encoded))
                    db.execute("INSERT INTO redrag.web_user_recovery VALUES (%s,%s)", (username, _token_hash(code)))
                else:
                    # Take the account lock before the recovery row, in the
                    # same order as an administrative password reset.
                    db.execute("SELECT 1 FROM redrag.web_users WHERE username=%s FOR UPDATE", (username,))
                    row = db.execute("""
                        UPDATE redrag.web_user_recovery SET recovery_hash=%s
                        WHERE username=%s AND recovery_hash=%s RETURNING 1
                    """, (_token_hash(code), username, _token_hash(recovery))).fetchone()
                    if not row:
                        raise StoreError("invalid_recovery")
                    db.execute("UPDATE redrag.web_users SET password_salt=%s,password_hash=%s WHERE username=%s",
                               (salt, encoded, username))
                    db.execute("DELETE FROM redrag.web_sessions WHERE username=%s", (username,))
                    self._revoke_devices(db, username)
                yield db, username, code
        except errors.UniqueViolation:
            raise StoreError("user_exists") from None

    @staticmethod
    def _new_session(db, username, previous=None):
        try:
            old = _token_hash(previous) if previous is not None else None
        except StoreError:
            old = None
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM redrag.web_sessions WHERE expires_at<=clock_timestamp() OR token_hash=%s", (old,))
        db.execute(
            "INSERT INTO redrag.web_sessions(token_hash,username,expires_at) VALUES (%s,%s,clock_timestamp()+(%s*interval '1 second'))",
            (_token_hash(token), username, SESSION_SECONDS),
        )
        return token

    def login(self, username: str, password: str, previous: str | None = None) -> str | None:
        try:
            username = _username(username)
            encoded = _password(password)
        except StoreError:
            return None
        with self._store._connect() as db:
            row = db.execute("SELECT password_salt,password_hash FROM redrag.web_users WHERE username=%s", (username,)).fetchone()
        salt, expected = (row["password_salt"], row["password_hash"]) if row else (bytes(16), bytes(32))
        if not hmac.compare_digest(_password_hash(encoded, salt), expected) or row is None:
            return None
        with self._store._connect() as db:
            # Password computation stays outside the lock. If recovery changed
            # the credentials meanwhile, the old check cannot open a session.
            current = db.execute("""
                SELECT password_salt,password_hash FROM redrag.web_users WHERE username=%s FOR SHARE
            """, (username,)).fetchone()
            if (current is None or current["password_salt"] != salt
                    or not hmac.compare_digest(current["password_hash"], expected)):
                return None
            return self._new_session(db, username, previous)

    def session_user(self, token: str | None) -> str | None:
        try:
            digest = _token_hash(token)
        except StoreError:
            return None
        with self._store.web_transaction() as db:
            row = db.execute("SELECT username FROM redrag.web_sessions WHERE token_hash=%s AND expires_at>clock_timestamp()", (digest,)).fetchone()
        return row["username"] if row is not None else None

    def logout(self, token: str | None) -> None:
        try:
            digest = _token_hash(token)
        except StoreError:
            return
        with self._store._connect() as db:
            db.execute("DELETE FROM redrag.web_sessions WHERE token_hash=%s", (digest,))

    def create_project(self, username: str, name: str) -> str:
        name = _project_name(name)
        project_id = _new_id()
        with self._store._connect() as db:
            db.execute("INSERT INTO redrag.projects(project_id,owner_key_hash) VALUES (%s,%s)", (project_id, _token_hash(secrets.token_urlsafe(32))))
            db.execute("INSERT INTO redrag.web_projects(project_id,username,display_name) VALUES (%s,%s,%s)", (project_id, username, name))
        return project_id

    def attach_project(self, username: str, name: str, owner_token: str) -> str:
        name = _project_name(name)
        try:
            digest = _token_hash(owner_token)
        except StoreError:
            raise StoreError("not_found") from None
        with self._store._connect() as db:
            row = db.execute(
                """
                INSERT INTO redrag.web_projects(project_id,username,display_name)
                SELECT project_id,%s,%s FROM redrag.projects WHERE owner_key_hash=%s
                ON CONFLICT (project_id) DO NOTHING RETURNING project_id
                """,
                (username, name, digest),
            ).fetchone()
        if row is None:
            raise StoreError("not_found")
        return row["project_id"]

    def projects(self, username: str) -> list[dict]:
        with self._store._connect() as db:
            return db.execute("SELECT project_id,display_name FROM redrag.web_projects WHERE username=%s ORDER BY display_name,project_id", (username,)).fetchall()

    def project(self, username: str, project_id: str) -> dict:
        try:
            project_id = _id(project_id)
        except StoreError:
            raise StoreError("not_found") from None
        with self._store._connect() as db:
            row = db.execute("SELECT project_id,display_name FROM redrag.web_projects WHERE username=%s AND project_id=%s", (username, project_id)).fetchone()
        if row is None:
            raise StoreError("not_found")
        return row

    def runs(self, username: str, project_id: str, page: int) -> list[dict]:
        self.project(username, project_id)
        with self._store._connect() as db:
            return db.execute(
                """
                SELECT run_id,target_id,status,summary->>'status' AS policy_status,created_at
                FROM redrag.runs WHERE project_id=%s
                ORDER BY created_at DESC,run_id DESC OFFSET %s LIMIT 26
                """,
                (project_id, page * 25),
            ).fetchall()
