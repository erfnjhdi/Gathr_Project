"""Shared helpers for API tests: accounts, auth headers, and common request shortcuts."""

from datetime import datetime, timezone

from app.api.errors import Problem
from app.core.security import create_access_token, hash_password
from app.data.models import User
from app.domain import ids
from app.domain.actor import Actor
from app.domain.enums import Role

PAID_UNTIL = datetime(2099, 1, 1, tzinfo=timezone.utc)  # test instructors are always subscribed
KEY = {"Idempotency-Key": "8c1f2e40-5b9a-4d2c-91ab-7e0d3f6a1b22"}


def make_account(session, role: Role) -> User:
    user = User(
        id=ids.new_id(ids.USER),
        email=f"{role.value}-{ids.new_id('x')}@example.com",
        name=role.value.title(),
        password_hash=hash_password("correct-horse-battery"),
        role=role.value,
        subscription_active_until=PAID_UNTIL if role == Role.instructor else None,
    )
    session.add(user)
    session.commit()
    return user


def auth(user: User, settings) -> dict:
    token = create_access_token(
        Actor(user.id, Role(user.role)),
        secret=settings.jwt_secret,
        algorithm="HS256",
        ttl_seconds=900,
    )
    return {"Authorization": f"Bearer {token}", **KEY}


def new_key(headers: dict) -> dict:
    """Same caller, a different Idempotency-Key: a genuinely new attempt, not a retry."""
    return {**headers, "Idempotency-Key": f"key-{ids.new_id('k')}"}


def enrol(client, workshop_id, headers, **body):
    return client.post(f"/workshops/{workshop_id}/enrolments", json=body, headers=headers)


def problem(response, status: int, problem_type: str) -> None:
    assert response.status_code == status, response.text
    assert Problem.model_validate(response.json()).type.value == problem_type
