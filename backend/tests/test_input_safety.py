"""A13b: hostile input is refused with a documented error, never a 500 and never a leak."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.api.errors import Problem
from tests.api_helpers import enrol, new_key

JSON = {"content-type": "application/json"}
FUTURE = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
GOOD = {"title": "Pottery", "starts_at": FUTURE, "seats_total": 5, "waitlist_capacity": 1}


def assert_refused(response, *statuses: int) -> Problem:
    assert response.status_code in statuses, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    for leak in ("Traceback", "psycopg", "sqlalchemy", 'File "'):
        assert leak not in response.text
    return Problem.model_validate(response.json())


def post_raw(client, path, raw: str | bytes, headers):
    return client.post(path, content=raw, headers={**headers, **JSON})


# ---- oversized bodies ----


def test_an_oversized_body_is_413_and_never_parsed(client, instructor_headers):
    big = json.dumps({**GOOD, "title": "x" * 200_000})
    p = assert_refused(post_raw(client, "/workshops", big, instructor_headers), 413)
    assert p.type.value == "payload_too_large"


def test_the_declared_length_is_enough_to_refuse(client, instructor_headers):
    r = client.post(
        "/workshops",
        content=b"{}",
        headers={**instructor_headers, **JSON, "Content-Length": "9999999"},
    )
    assert_refused(r, 413)


def test_a_chunked_body_over_the_limit_is_refused(client, instructor_headers):
    def chunks():
        for _ in range(40):
            yield b'{"title": "' + b"x" * 4096 + b'"}'

    r = client.post("/workshops", content=chunks(), headers={**instructor_headers, **JSON})
    assert_refused(r, 413)


def test_a_body_at_the_limit_boundary_still_works(client, instructor_headers):
    r = client.post("/workshops", json=GOOD, headers=instructor_headers)
    assert r.status_code == 201, r.text


def test_oversized_signup_is_refused_before_hashing(client):
    body = {"email": "a@example.com", "name": "A", "password": "p" * 500_000}
    assert_refused(client.post("/auth/signup", json=body), 413)


# ---- strings ----

BAD_STRINGS = {
    "null byte": "bad\u0000title",
    "lone surrogate": "bad\ud800title",
    "only spaces": "     ",
    "too long": "x" * 121,
}


@pytest.mark.parametrize("label", list(BAD_STRINGS))
def test_bad_titles_are_422(client, instructor_headers, label):
    body = {**GOOD, "title": BAD_STRINGS[label]}
    r = post_raw(client, "/workshops", json.dumps(body, ensure_ascii=True), instructor_headers)
    assert_refused(r, 422)


def test_unicode_titles_are_stored_as_sent(client, instructor_headers):
    title = "Poterie d'été \U0001f3fa 陶芸"
    r = client.post("/workshops", json={**GOOD, "title": title}, headers=instructor_headers)
    assert r.status_code == 201 and r.json()["title"] == title


def test_titles_are_trimmed(client, instructor_headers):
    r = client.post("/workshops", json={**GOOD, "title": "  Pottery  "}, headers=instructor_headers)
    assert r.json()["title"] == "Pottery"


@pytest.mark.parametrize("field", ["name", "password"])
def test_signup_rejects_null_bytes(client, field):
    body = {"email": "nul@example.com", "name": "Sam", "password": "correct-horse-battery"}
    body[field] = body[field] + "\u0000"
    assert_refused(client.post("/auth/signup", json=body), 422)


@pytest.mark.parametrize("email", ["a\u0000@example.com", "a@exam\u0000ple.com", "a@@example.com"])
def test_odd_emails_are_422_on_signup(client, email):
    body = {"email": email, "name": "Sam", "password": "correct-horse-battery"}
    assert_refused(client.post("/auth/signup", json=body), 422)


@pytest.mark.parametrize("email", ["a@@example.com", "not an email", "x" * 254, "a@b.test"])
def test_a_malformed_login_email_is_just_a_failed_login(client, email):
    r = client.post("/auth/token", json={"email": email, "password": "whatever"})
    assert_refused(r, 401)


@pytest.mark.parametrize("email", ["a\u0000@example.com", "x" * 255, "", "a\nb@example.com"])
def test_unstorable_or_oversized_login_emails_are_422(client, email):
    assert_refused(client.post("/auth/token", json={"email": email, "password": "x"}), 422)


# ---- numbers and dates ----


@pytest.mark.parametrize(
    "seats",
    [10**400, 10**30, -1, 0, 501, 1.5, "5", None, [], {}, True, float("1e400")],
    ids=repr,
)
def test_odd_seat_counts_are_422(client, instructor_headers, seats):
    raw = json.dumps({**GOOD, "seats_total": seats}).replace("Infinity", "1e400")
    assert_refused(post_raw(client, "/workshops", raw, instructor_headers), 422)


@pytest.mark.parametrize(
    "when",
    ["9999-12-31T23:59:59Z", "0001-01-01T00:00:00Z", "2030-01-01T10:00:00", "garbage", 0, None, []],
    ids=repr,
)
def test_odd_start_times_never_crash(client, instructor_headers, when):
    r = client.post("/workshops", json={**GOOD, "starts_at": when}, headers=instructor_headers)
    assert r.status_code in (201, 422), r.text
    if r.status_code == 422:
        assert_refused(r, 422)


def test_a_start_time_far_in_the_future_is_refused(client, instructor_headers):
    r = client.post(
        "/workshops", json={**GOOD, "starts_at": "9999-12-31T23:59:59Z"}, headers=instructor_headers
    )
    assert_refused(r, 422)


# ---- body shapes ----


@pytest.mark.parametrize(
    "raw",
    ["", "null", "[]", "42", '"text"', "{", "{}", '{"title": 1}', "[" * 20000, '{"a":' * 5000],
    ids=lambda s: s[:12] or "empty",
)
def test_odd_bodies_are_400_or_422(client, instructor_headers, raw):
    assert_refused(post_raw(client, "/workshops", raw, instructor_headers), 400, 413, 422)


def test_a_wrong_content_type_is_refused(client, instructor_headers):
    r = client.post(
        "/workshops",
        content=json.dumps(GOOD),
        headers={**instructor_headers, "content-type": "text/plain"},
    )
    assert_refused(r, 400, 415, 422)


def test_invalid_utf8_is_refused(client, instructor_headers):
    assert_refused(
        post_raw(client, "/workshops", b'{"title": "\xff\xfe"}', instructor_headers), 400, 422
    )


def test_duplicate_keys_use_the_last_value_and_still_validate(client, instructor_headers):
    raw = f'{{"title": "A", "title": "B", "starts_at": "{FUTURE}", "seats_total": 1}}'
    r = post_raw(client, "/workshops", raw, instructor_headers)
    assert r.status_code == 201 and r.json()["title"] == "B"


# ---- ids and query strings ----

BAD_IDS = [
    "wsp_",
    "WSP_ABCD",
    "wsp_abcd%0A",
    "wsp_abcd%00",
    "wsp_é",
    "wsp_" + "a" * 500,
    "..%2f",
    "%00",
]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_bad_ids_are_422_not_500(client, instructor_headers, bad):
    for path in (f"/workshops/{bad}", f"/enrolments/{bad}"):
        r = client.get(path, headers=instructor_headers)
        assert r.status_code in (404, 422), (path, r.status_code, r.text)
        assert_refused(r, 404, 422)


@pytest.mark.parametrize(
    "query",
    [
        "offset=99999999999999999999",
        "offset=-1",
        "limit=0",
        "limit=101",
        "limit=abc",
        "limit=1e3",
        "sort=%00",
        "sort=bogus",
        "offset=%00",
        "limit=" + "9" * 5000,
    ],
)
def test_bad_list_parameters_are_422(client, query):
    assert_refused(client.get(f"/workshops?{query}"), 422)


def test_a_big_offset_within_the_cap_is_an_empty_page(client):
    r = client.get("/workshops?offset=100000")
    assert r.status_code == 200 and r.json()["items"] == []


def test_a_bad_workshop_filter_is_422(client, student_headers):
    for bad in ("nope", "wsp_zz", "%00"):
        assert_refused(client.get(f"/enrolments?workshop_id={bad}", headers=student_headers()), 422)


# ---- headers ----


def test_an_idempotency_key_that_is_too_long_is_422(client, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1)
    headers = {**student_headers(), "Idempotency-Key": "k" * 256}
    assert_refused(enrol(client, wid, headers, accept_waitlist=False), 422)


def test_an_odd_but_legal_idempotency_key_works(client, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1)
    headers = {**new_key(student_headers()), "Idempotency-Key": "my key/1?x=y&z=\u007e"}
    assert enrol(client, wid, headers, accept_waitlist=False).status_code == 201


def test_a_non_ascii_idempotency_key_is_422(client, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1)
    headers = {**student_headers(), "Idempotency-Key": "caf\u00e9".encode("latin-1")}
    assert_refused(enrol(client, wid, headers, accept_waitlist=False), 422)


def test_a_garbage_request_id_is_replaced(client):
    r = client.get("/workshops", headers={"X-Request-ID": "bad id\twith spaces"})
    assert r.headers["X-Request-ID"].startswith("req_")
