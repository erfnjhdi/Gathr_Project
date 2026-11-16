from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.domain.actor import Actor
from app.domain.enums import Role
from app.domain.errors import Unauthorized

SECRET = "s" * 64
ACTOR = Actor("usr_abc123", Role.instructor)


def make_token(**overrides) -> str:
    kwargs = {"secret": SECRET, "algorithm": "HS256", "ttl_seconds": 900} | overrides
    return create_access_token(ACTOR, **kwargs)


def decode(token: str) -> Actor:
    return decode_access_token(token, secret=SECRET, algorithm="HS256")


def test_password_hash_is_argon2_and_salted():
    h1, h2 = hash_password("correct horse"), hash_password("correct horse")
    assert h1.startswith("$argon2") and h1 != h2
    assert verify_password("correct horse", h1)
    assert not verify_password("wrong", h1)
    assert not verify_password("anything", "not-a-hash")


def test_token_round_trip_carries_sub_and_role():
    assert decode(make_token()) == ACTOR


def test_token_has_required_claims():
    claims = jwt.decode(make_token(), SECRET, algorithms=["HS256"])
    assert set(claims) == {"sub", "role", "iat", "exp"}
    assert claims["exp"] - claims["iat"] == 900


def test_expired_token_rejected():
    past = datetime.now(timezone.utc) - timedelta(hours=1)
    with pytest.raises(Unauthorized):
        decode(make_token(now=past))


def test_wrong_signature_rejected():
    with pytest.raises(Unauthorized):
        decode(make_token(secret="x" * 64))


def test_alg_none_rejected():
    now = datetime.now(timezone.utc)
    unsigned = jwt.encode(
        {"sub": "usr_abc123", "role": "admin", "iat": now, "exp": now + timedelta(hours=1)},
        None,
        algorithm="none",
    )
    with pytest.raises(Unauthorized):
        decode(unsigned)


def test_other_algorithm_rejected_even_with_the_right_secret():
    with pytest.raises(Unauthorized):
        decode(make_token(algorithm="HS512"))


def test_tampered_payload_rejected():
    header, _, signature = make_token().split(".")
    now = datetime.now(timezone.utc)
    forged_claims = jwt.encode(
        {"sub": "usr_abc123", "role": "admin", "iat": now, "exp": now + timedelta(hours=1)},
        "attacker-key-" + "k" * 40,
        algorithm="HS256",
    ).split(".")[1]
    with pytest.raises(Unauthorized):
        decode(f"{header}.{forged_claims}.{signature}")


@pytest.mark.parametrize("bad", ["", "abc", "a.b.c", "Bearer x"])
def test_garbage_rejected(bad):
    with pytest.raises(Unauthorized):
        decode(bad)


@pytest.mark.parametrize("missing", ["exp", "iat", "sub", "role"])
def test_token_missing_a_required_claim_rejected(missing):
    now = datetime.now(timezone.utc)
    claims = {"sub": "usr_abc123", "role": "student", "iat": now, "exp": now + timedelta(hours=1)}
    del claims[missing]
    with pytest.raises(Unauthorized):
        decode(jwt.encode(claims, SECRET, algorithm="HS256"))


def test_unknown_role_claim_rejected():
    now = datetime.now(timezone.utc)
    claims = {"sub": "usr_abc123", "role": "root", "iat": now, "exp": now + timedelta(hours=1)}
    with pytest.raises(Unauthorized):
        decode(jwt.encode(claims, SECRET, algorithm="HS256"))
