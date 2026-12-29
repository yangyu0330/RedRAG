"""Local demo identities. The device hand-off is separate from each login session."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass, field

from library import PEOPLE


class Unauthorized(Exception):
    pass


@dataclass(frozen=True)
class Session:
    actor: str
    expires: float
    csrf: str = field(repr=False)


def _verifier(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


class Accounts:
    def __init__(self, base):
        # Like an OS-local test account vault. No browser ever receives the test passwords.
        self.file = base / "demo-accounts.json"
        base.mkdir(parents=True, exist_ok=True)
        if not self.file.exists():
            with self.file.open("x", encoding="utf-8") as f:
                json.dump({actor: secrets.token_urlsafe(24) for actor in PEOPLE}, f)
        passwords = json.loads(self.file.read_text(encoding="utf-8"))
        self.verifiers = {}
        for actor in PEOPLE:
            salt = secrets.token_bytes(16)
            self.verifiers[actor] = (salt, _verifier(passwords[actor], salt))
        self.lock = threading.Lock()
        self.sessions = {}
        self.devices = {}
        self.logins = {}

    def grant(self):
        ticket = secrets.token_urlsafe(32)
        with self.lock:
            self._expire()
            self.logins[ticket] = time.monotonic() + 180
        return ticket

    def claim(self, ticket):
        with self.lock:
            if self.logins.pop(ticket, 0) <= time.monotonic():
                raise Unauthorized
            device = secrets.token_urlsafe(32)
            self.devices[device] = time.monotonic() + 8 * 3600
            return device

    def trusted(self, device):
        with self.lock:
            return self.devices.get(device, 0) > time.monotonic()

    def _expire(self):
        now = time.monotonic()
        for group in (self.devices, self.logins):
            for key in list(group):
                if group[key] <= now:
                    del group[key]
        for ticket in list(self.sessions):
            if self.sessions[ticket].expires <= now:
                del self.sessions[ticket]

    def sign_in(self, actor, password):
        salt, verifier = self.verifiers.get(actor, self.verifiers["staff"])
        if not hmac.compare_digest(verifier, _verifier(password, salt)) or actor not in PEOPLE:
            raise Unauthorized
        with self.lock:
            self._expire()
            token = secrets.token_urlsafe(32)
            self.sessions[token] = Session(actor, time.monotonic() + 8 * 3600, secrets.token_urlsafe(24))
            return token

    def local_login(self, actor):
        # Called by the local SDK client or a launcher-authorized presenter only.
        if actor not in PEOPLE:
            raise Unauthorized
        return self.sign_in(actor, json.loads(self.file.read_text("utf-8"))[actor])

    def current(self, ticket):
        with self.lock:
            session = self.sessions.get(ticket)
            if session is None or session.expires <= time.monotonic():
                raise Unauthorized
            return session

    def sign_out(self, ticket, device=None):
        with self.lock:
            self.sessions.pop(ticket, None)
            self.devices.pop(device, None)
