"""Credentials, request authentication and server-side authorization."""

import re
from dataclasses import dataclass
from hashlib import sha256
from secrets import token_urlsafe
from threading import Lock
from time import monotonic
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .database import request_session
from .models import Credential, Principal

passwords = PasswordHasher()
bearer = HTTPBearer(auto_error=False)
TOKEN_KINDS = {"hs_": "SESSION", "bm_": "MACHINE"}
TOKEN_FORMAT = re.compile(r"(?:hs_|bm_)[A-Za-z0-9_-]{43}", re.ASCII)

Database = Annotated[Session, Depends(request_session)]


def password_matches(encoded: str, password: str) -> bool:
    try:
        return passwords.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False


def token_hash(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def new_token(kind: str) -> str:
    return ("hs_" if kind == "SESSION" else "bm_") + token_urlsafe(32)


def unauthorized() -> HTTPException:
    return HTTPException(401, "INVALID_CREDENTIALS", headers={"WWW-Authenticate": "Bearer"})


class LoginLimiter:
    """One bounded, expiring counter per source IP and normalized account."""

    def __init__(self, *, clock=monotonic):
        self.clock = clock
        self.lock = Lock()
        self.buckets: dict[tuple[str, str], tuple[float, int]] = {}

    def check(self, ip: str, username: str) -> None:
        keys = ((("ip", ip), 20), (("account", username), 5))
        with self.lock:
            now = self.clock()
            self.buckets = {key: row for key, row in self.buckets.items() if row[0] > now}
            missing = sum(key not in self.buckets for key, _ in keys)
            if len(self.buckets) + missing > 4096:
                raise HTTPException(429, "LOGIN_THROTTLED", headers={"Retry-After": "60"})
            for key, limit in keys:
                expires, attempts = self.buckets.get(key, (now + 60, 0))
                if attempts >= limit:
                    raise HTTPException(429, "LOGIN_THROTTLED",
                                        headers={"Retry-After": str(max(1, int(expires - now + 1)))})
            for key, _ in keys:
                expires, attempts = self.buckets.get(key, (now + 60, 0))
                self.buckets[key] = expires, attempts + 1


@dataclass(frozen=True)
class Identity:
    principal: Principal
    credential: Credential


def authenticate(
    db: Database, supplied: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Identity:
    if supplied is None or not TOKEN_FORMAT.fullmatch(supplied.credentials):
        raise unauthorized()
    token = supplied.credentials
    kind = TOKEN_KINDS[token[:3]]
    roles = ("BRAIN",) if kind == "MACHINE" else ("ADMIN", "OPERATOR")
    match = db.execute(
        select(Principal, Credential).join(Credential, Credential.principal_id == Principal.id)
        .where(Credential.credential_hash == token_hash(token), Credential.kind == kind,
               Credential.revoked_at.is_(None),
               or_(Credential.expires_at.is_(None), Credential.expires_at > func.now()),
               Principal.enabled.is_(True), Principal.role.in_(roles))
    ).one_or_none()
    if match is None:
        raise unauthorized()
    return Identity(*match)


def allow(*roles: str):
    def authorized(identity: Annotated[Identity, Depends(authenticate)]) -> Identity:
        if identity.principal.role not in roles:
            raise HTTPException(403, "FORBIDDEN")
        return identity
    return authorized


Admin = Annotated[Identity, Depends(allow("ADMIN"))]
Human = Annotated[Identity, Depends(allow("ADMIN", "OPERATOR"))]


def check_login_limit(request: Request, username: str) -> None:
    ip = request.client.host if request.client else "unknown"
    request.app.state.login_limiter.check(ip, username)
