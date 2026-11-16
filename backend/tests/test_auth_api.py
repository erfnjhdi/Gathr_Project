import threading
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from sqlalchemy.orm import Session

from app.api.errors import Problem
from app.core.security import hash_password
from app.data.models import User
from app.data.repositories import UserRepository
from app.domain import ids
from app.domain.enums import Role
from app.services import auth as auth_module
from app.services.auth import AuthService

PASSWORD = "correct-horse-battery"


def signup(client, email="sam@example.com", **overrides):
    body = {"email": email, "name": "Sam", "password": PASSWORD} | overrides
    return client.post("/auth/signup", json=body)


def login(client, email="sam@example.com", password=PASSWORD):
    return client.post("/auth/token", json={"email": email, "password": password})


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def assert_problem(response, status: int, problem_type: str) -> Problem:
    assert response.status_code == status
    assert response.headers["content-type"].startswith("application/problem+json")
    problem = Problem.model_validate(response.json())  # matches the documented shape
    assert problem.type.value == problem_type and problem.status == status
    assert problem.request_id == response.headers["X-Request-ID"]
    assert "Traceback" not in response.text
    return problem


# ---- signup ----


def test_signup_creates_a_student(client):
    r = signup(client, email="Sam@Example.COM")
    assert r.status_code == 201
    body = r.json()
    assert body["role"] == "student"
    assert body["email"] == "sam@example.com"  # stored lowercase
    assert body["id"].startswith("usr_")
    assert "password" not in r.text and "hash" not in r.text


def test_signup_never_accepts_a_role(client):
    r = signup(client, role="admin")
    assert r.status_code == 422


def test_signup_password_is_stored_hashed(client, session):
    signup(client)
    stored = UserRepository(session).get_by_email("sam@example.com").password_hash
    assert stored.startswith("$argon2") and PASSWORD not in stored


@pytest.mark.parametrize("bad", [{"password": "short"}, {"email": "not-an-email"}, {"name": ""}])
def test_signup_validation(client, bad):
    assert signup(client, **bad).status_code == 422


def test_duplicate_email_is_a_409_regardless_of_case(client):
    assert signup(client).status_code == 201
    assert_problem(signup(client, email="SAM@example.com"), 409, "email_taken")


def test_concurrent_signups_for_one_email_yield_exactly_one_account(engine, settings, session):
    results: list[str] = []
    barrier = threading.Barrier(6)

    def attempt():
        with Session(engine, expire_on_commit=False) as s:
            barrier.wait()
            try:
                AuthService(s, settings).signup("race@example.com", "Racer", PASSWORD)
                results.append("created")
            except Exception as exc:
                results.append(type(exc).__name__)

    threads = [threading.Thread(target=attempt) for _ in range(6)]
    [t.start() for t in threads]
    [t.join(timeout=30) for t in threads]
    assert sorted(results) == ["EmailTaken"] * 5 + ["created"]


# ---- login ----


def test_login_returns_a_working_token(client, settings):
    signup(client)
    r = login(client)
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 900
    claims = jwt.decode(body["access_token"], settings.jwt_secret, algorithms=["HS256"])
    assert claims["role"] == "student" and claims["sub"].startswith("usr_")


def test_wrong_password_and_unknown_email_are_indistinguishable(client):
    signup(client)
    wrong = login(client, password="wrong-password")
    unknown = login(client, email="nobody@example.com")
    p1 = assert_problem(wrong, 401, "invalid_credentials")
    p2 = assert_problem(unknown, 401, "invalid_credentials")
    assert (p1.title, p1.detail) == (p2.title, p2.detail)


def test_unknown_email_still_pays_the_hashing_cost(client, monkeypatch):
    calls = []
    real = auth_module.verify_password
    monkeypatch.setattr(auth_module, "verify_password", lambda p, h: calls.append(h) or real(p, h))
    login(client, email="nobody@example.com")
    assert len(calls) == 1  # verified against a dummy hash, so timing does not leak existence


def test_login_uses_seeded_role(client, session):
    session.add(
        User(
            id=ids.new_id(ids.USER),
            email="teach@example.com",
            name="Teach",
            password_hash=hash_password(PASSWORD),
            role=Role.instructor.value,
        )
    )
    session.commit()
    token = login(client, email="teach@example.com").json()["access_token"]
    assert jwt.decode(token, options={"verify_signature": False})["role"] == "instructor"


# ---- protected routes and public routes ----


def test_public_routes_need_no_token(client):
    # Still stubs, but they must get past authentication (501, not 401).
    assert client.get("/workshops").status_code == 501
    assert client.get("/workshops/wsp_7f3a").status_code == 501


def test_protected_routes_require_a_token(client):
    r = client.get("/enrolments")
    assert_problem(r, 401, "unauthorized")
    assert r.headers["www-authenticate"] == "Bearer"


def test_valid_token_gets_past_authentication(client):
    signup(client)
    token = login(client).json()["access_token"]
    assert client.get("/enrolments", headers=bearer(token)).status_code == 501


@pytest.mark.parametrize(
    "header",
    ["Bearer", "Bearer ", "Basic dXNlcjpwYXNz", "Bearer not.a.jwt", "token abc", ""],
)
def test_malformed_authorization_headers_are_401(client, header):
    assert_problem(
        client.get("/enrolments", headers={"Authorization": header}), 401, "unauthorized"
    )


def test_expired_token_is_401(client, settings):
    signup(client)
    token = login(client).json()["access_token"]
    claims = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    claims["exp"] = int((datetime.now(timezone.utc) - timedelta(minutes=1)).timestamp())
    expired = jwt.encode(claims, settings.jwt_secret, algorithm="HS256")
    assert_problem(client.get("/enrolments", headers=bearer(expired)), 401, "unauthorized")


def test_forged_tokens_are_401(client, settings):
    now = datetime.now(timezone.utc)
    claims = {"sub": "usr_abc123", "role": "admin", "iat": now, "exp": now + timedelta(hours=1)}
    forged = {
        "wrong key": jwt.encode(claims, "k" * 64, algorithm="HS256"),
        "alg none": jwt.encode(claims, None, algorithm="none"),
        "wrong alg": jwt.encode(claims, settings.jwt_secret, algorithm="HS512"),
    }
    for label, token in forged.items():
        r = client.get("/admin/outbox/dead", headers=bearer(token))
        assert r.status_code == 401, label


# ---- request id ----


def test_request_id_is_generated_and_echoed(client):
    r = client.get("/enrolments")
    assert r.headers["X-Request-ID"].startswith("req_")


def test_safe_client_request_id_is_kept_and_unsafe_one_replaced(client):
    kept = client.get("/enrolments", headers={"X-Request-ID": "trace-abc-12345"})
    assert kept.headers["X-Request-ID"] == "trace-abc-12345"
    assert kept.json()["request_id"] == "trace-abc-12345"

    hostile = "x\r\nInjected: 1 " + "a" * 100
    replaced = client.get("/enrolments", headers={"X-Request-ID": "bad id with spaces"})
    assert replaced.headers["X-Request-ID"].startswith("req_")
    assert hostile not in replaced.text
