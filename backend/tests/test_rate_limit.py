"""A14: the limiter itself, then 429 behaviour on login, signup and enrol."""

import pytest

from app.api.errors import Problem
from app.core.ratelimit import RateLimited, RateLimiter
from tests.api_helpers import enrol, new_key


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def limited(limiter, key="k") -> int | None:
    try:
        limiter.check(key)
    except RateLimited as err:
        return err.retry_after
    return None


# ---- the limiter ----


def test_requests_up_to_the_limit_pass_and_the_next_is_refused():
    limiter = RateLimiter(3, 60, Clock())
    assert [limited(limiter) for _ in range(3)] == [None, None, None]
    assert limited(limiter) == 60


def test_retry_after_counts_down_and_the_window_slides():
    clock = Clock()
    limiter = RateLimiter(2, 60, clock)
    limiter.check("k")
    clock.now += 20
    limiter.check("k")
    clock.now += 10
    assert limited(limiter) == 30  # the first hit leaves the window in 30 s
    clock.now += 30
    assert limited(limiter) is None


def test_refused_requests_do_not_extend_the_block():
    clock = Clock()
    limiter = RateLimiter(1, 60, clock)
    limiter.check("k")
    for _ in range(50):
        clock.now += 1
        assert limited(limiter) is not None
    clock.now += 10  # 60 s after the one real hit, however hard the client pushed
    assert limited(limiter) is None


def test_keys_are_independent():
    limiter = RateLimiter(1, 60, Clock())
    limiter.check("a")
    assert limited(limiter, "a") is not None
    assert limited(limiter, "b") is None


def test_quiet_keys_are_purged():
    clock = Clock()
    limiter = RateLimiter(5000, 60, clock)
    for i in range(10):
        limiter.check(f"k{i}")
    clock.now += 120
    for _ in range(1000):  # a sweep runs every 1000 calls
        limiter.check("busy")
        clock.now += 0.001
    assert set(limiter._hits) == {"busy"}


def test_retry_after_is_never_below_one_second():
    clock = Clock()
    limiter = RateLimiter(1, 60, clock)
    limiter.check("k")
    clock.now += 59.9999
    assert limited(limiter) == 1


# ---- over HTTP ----


def too_many(response) -> Problem:
    assert response.status_code == 429, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    assert int(response.headers["Retry-After"]) >= 1
    problem = Problem.model_validate(response.json())
    assert problem.type.value == "rate_limited"
    assert problem.request_id == response.headers["X-Request-ID"]
    return problem


def test_login_is_limited_per_client(client, settings):
    settings.rate_limit_login_per_minute = 3
    body = {"email": "nobody@example.com", "password": "wrong-password"}
    assert [client.post("/auth/token", json=body).status_code for _ in range(3)] == [401] * 3
    too_many(client.post("/auth/token", json=body))


def test_a_correct_password_is_refused_while_blocked(client, settings):
    """The block applies to the client, not to a wrong password, or it would not stop guessing."""
    settings.rate_limit_login_per_minute = 2
    client.post(
        "/auth/signup",
        json={"email": "sam@example.com", "name": "Sam", "password": "correct-horse-battery"},
    )
    good = {"email": "sam@example.com", "password": "correct-horse-battery"}
    assert client.post("/auth/token", json=good).status_code == 200
    assert client.post("/auth/token", json=good).status_code == 200
    too_many(client.post("/auth/token", json=good))


def test_signup_is_limited_per_client(client, settings):
    settings.rate_limit_signup_per_minute = 2
    for i in range(2):
        body = {"email": f"s{i}@example.com", "name": "S", "password": "correct-horse-battery"}
        assert client.post("/auth/signup", json=body).status_code == 201
    body = {"email": "s9@example.com", "name": "S", "password": "correct-horse-battery"}
    too_many(client.post("/auth/signup", json=body))
    assert (
        client.post("/auth/token", json={"email": "s0@example.com", "password": "x"}).status_code
        != 429
    )


def test_the_login_and_signup_budgets_are_separate(client, settings):
    settings.rate_limit_login_per_minute = 1
    settings.rate_limit_signup_per_minute = 1
    client.post("/auth/token", json={"email": "a@example.com", "password": "x"})
    body = {"email": "b@example.com", "name": "B", "password": "correct-horse-battery"}
    assert client.post("/auth/signup", json=body).status_code == 201


def test_enrol_is_limited_per_user_not_per_address(
    client, settings, make_workshop_api, student_headers
):
    settings.rate_limit_enrol_per_minute = 2
    wid = make_workshop_api(seats=10)
    busy, calm = student_headers(), student_headers()
    for _ in range(2):
        enrol(client, wid, new_key(busy), accept_waitlist=False)
    too_many(enrol(client, wid, new_key(busy), accept_waitlist=False))
    assert enrol(client, wid, new_key(calm), accept_waitlist=False).status_code == 201


def test_an_idempotent_retry_also_spends_budget(
    client, settings, make_workshop_api, student_headers
):
    settings.rate_limit_enrol_per_minute = 2
    wid = make_workshop_api(seats=3)
    headers = student_headers()
    assert enrol(client, wid, headers, accept_waitlist=False).status_code == 201
    assert enrol(client, wid, headers, accept_waitlist=False).status_code == 200  # replay
    too_many(enrol(client, wid, headers, accept_waitlist=False))


def test_unauthenticated_enrol_is_401_and_spends_nobody_s_budget(
    client, settings, make_workshop_api
):
    settings.rate_limit_enrol_per_minute = 1
    wid = make_workshop_api(seats=3)
    for _ in range(3):
        assert (
            enrol(client, wid, {"Idempotency-Key": "k-1"}, accept_waitlist=False).status_code == 401
        )


def test_limits_can_be_switched_off(client, settings):
    settings.rate_limit_enabled = False
    settings.rate_limit_login_per_minute = 1
    body = {"email": "nobody@example.com", "password": "wrong-password"}
    assert {client.post("/auth/token", json=body).status_code for _ in range(5)} == {401}


@pytest.mark.parametrize("path", ["/workshops", "/workshops/wsp_0000abcd"])
def test_public_reads_are_not_limited(client, settings, path):
    settings.rate_limit_login_per_minute = settings.rate_limit_enrol_per_minute = 1
    assert {client.get(path).status_code for _ in range(5)} <= {200, 404}
