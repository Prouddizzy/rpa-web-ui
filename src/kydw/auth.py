from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .config import Settings


@dataclass(slots=True)
class SessionIdentity:
    username: str
    role: str
    expires_at: datetime


class AuthService:
    def __init__(self, settings: Settings) -> None:
        self._users = {
            settings.admin_username: (self._hash(settings.admin_password), "admin"),
            settings.operator_username: (self._hash(settings.operator_password), "operator"),
        }
        self._tokens: dict[str, SessionIdentity] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _hash(value: str) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", value.encode("utf-8"), b"kydw-local-console", 200_000)

    def login(self, username: str, password: str) -> tuple[str, SessionIdentity] | None:
        record = self._users.get(username)
        if not record or not hmac.compare_digest(record[0], self._hash(password)):
            return None
        identity = SessionIdentity(username, record[1], datetime.now(timezone.utc) + timedelta(hours=12))
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens[token] = identity
        return token, identity

    def verify(self, token: str) -> SessionIdentity | None:
        with self._lock:
            identity = self._tokens.get(token)
            if not identity:
                return None
            if identity.expires_at < datetime.now(timezone.utc):
                self._tokens.pop(token, None)
                return None
            return identity

