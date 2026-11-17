from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from app.domain.actor import Actor
from app.domain.enums import Role
from app.domain.errors import Unauthorized

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def create_access_token(
    actor: Actor,
    *,
    secret: str,
    algorithm: str,
    ttl_seconds: int,
    now: datetime | None = None,
) -> str:
    issued = now or datetime.now(timezone.utc)
    claims = {
        "sub": actor.id,
        "role": actor.role.value,
        "iat": issued,
        "exp": issued + timedelta(seconds=ttl_seconds),
    }
    return jwt.encode(claims, secret, algorithm=algorithm)


def decode_access_token(token: str, *, secret: str, algorithm: str) -> Actor:
    """Verify signature and expiry, then build the Actor. Any failure is Unauthorized.

    The allowed algorithm list is explicit, so `alg: none` and algorithm switching are rejected.
    """
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[algorithm],
            options={"require": ["exp", "iat", "sub", "role"], "verify_signature": True},
        )
        sub = claims["sub"]
        if not isinstance(sub, str):
            raise ValueError("sub must be a string")
        return Actor(id=sub, role=Role(claims["role"]))
    except (jwt.PyJWTError, KeyError, ValueError):
        raise Unauthorized("Invalid or expired token.") from None
