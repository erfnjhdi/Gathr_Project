"""A12: who may read or touch what, checked route by route."""

from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.api.schemas import EnrolmentList, EnrolmentOut
from app.data.models import User
from app.domain.enums import Role
from tests.api_helpers import auth, enrol, make_account, new_key, problem

# Every protected route: (method, path template, a role that may call it).
PROTECTED = [
    ("POST", "/workshops", "instructor"),
    ("PATCH", "/workshops/{w}", "instructor"),
    ("DELETE", "/workshops/{w}", "instructor"),
    ("GET", "/workshops/{w}/enrolments", "instructor"),
    ("POST", "/workshops/{w}/enrolments", "student"),
    ("GET", "/enrolments", "student"),
    ("GET", "/enrolments/{e}", "student"),
    ("DELETE", "/enrolments/{e}", "student"),
    ("POST", "/enrolments/{e}/confirmation", "student"),
    ("GET", "/admin/outbox/dead", "admin"),
]
ROUTES = [(m, t) for m, t, _ in PROTECTED]

BODIES = {
    "POST /workshops": {
        "title": "Pottery",
        "starts_at": (datetime.now(timezone.utc) + timedelta(days=30)).isoformat(),
        "seats_total": 5,
        "waitlist_capacity": 1,
    },
    "PATCH /workshops/{w}": {"title": "Renamed"},
    "POST /workshops/{w}/enrolments": {"accept_waitlist": False},
}


def call(client, method, template, headers=None):
    """A well-formed request, so only authentication and authorization can reject it."""
    path = template.format(w="wsp_0000abcd", e="enr_0000abcd")
    headers = {"Idempotency-Key": "k-1", **(headers or {})}
    return client.request(method, path, headers=headers, json=BODIES.get(f"{method} {template}"))


@pytest.fixture
def enrolled(client, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=2, waitlist=2)
    headers = student_headers()
    r = enrol(client, wid, headers, accept_waitlist=False)
    assert r.status_code == 201, r.text
    return wid, headers, r.json()["id"]


# ---- reading your own enrolments ----


def test_a_student_reads_their_own_enrolment(client, enrolled):
    _, headers, eid = enrolled
    r = client.get(f"/enrolments/{eid}", headers=headers)
    assert r.status_code == 200, r.text
    out = EnrolmentOut.model_validate(r.json())
    assert (out.id, out.status.value) == (eid, "confirmed")


def test_a_waitlisted_enrolment_shows_its_position(client, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1, waitlist=2)
    enrol(client, wid, student_headers(), accept_waitlist=False)
    second = student_headers()
    eid = enrol(client, wid, second, accept_waitlist=True).json()["id"]
    assert client.get(f"/enrolments/{eid}", headers=second).json()["waitlist_position"] == 1


def test_another_student_gets_404_for_it(client, enrolled, student_headers):
    _, _, eid = enrolled
    problem(client.get(f"/enrolments/{eid}", headers=student_headers()), 404, "not_found")


def test_a_foreign_id_and_an_unknown_id_look_identical(client, enrolled, student_headers):
    _, _, eid = enrolled
    other = student_headers()
    foreign = client.get(f"/enrolments/{eid}", headers=other)
    unknown = client.get("/enrolments/enr_0000abcd", headers=other)
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json()["title"] == unknown.json()["title"]
    assert foreign.json()["detail"] == unknown.json()["detail"]


def test_instructors_and_admins_cannot_use_the_student_reads(client, enrolled, session, settings):
    _, _, eid = enrolled
    for role in (Role.instructor, Role.admin):
        headers = auth(make_account(session, role), settings)
        problem(client.get(f"/enrolments/{eid}", headers=headers), 403, "forbidden")
        problem(client.get("/enrolments", headers=headers), 403, "forbidden")


def test_the_list_holds_only_the_callers_enrolments(client, make_workshop_api, student_headers):
    first, second = make_workshop_api(seats=3), make_workshop_api(seats=3)
    mine, theirs = student_headers(), student_headers()
    mine_ids = {
        enrol(client, w, new_key(mine), accept_waitlist=False).json()["id"] for w in (first, second)
    }
    enrol(client, first, theirs, accept_waitlist=False)

    items = EnrolmentList.model_validate(client.get("/enrolments", headers=mine).json()).items
    assert {i.id for i in items} == mine_ids
    only = client.get("/enrolments", params={"workshop_id": first}, headers=mine).json()["items"]
    assert [i["workshop_id"] for i in only] == [first]


def test_the_list_is_empty_for_a_new_student(client, student_headers):
    assert client.get("/enrolments", headers=student_headers()).json() == {"items": []}


def test_reads_show_a_cancelled_enrolment_as_cancelled(client, enrolled):
    _, headers, eid = enrolled
    client.delete(f"/enrolments/{eid}", headers=headers)
    assert client.get(f"/enrolments/{eid}", headers=headers).json()["status"] == "cancelled"


# ---- the roster and workshop management ----


def test_a_student_cannot_read_a_roster(client, enrolled):
    wid, headers, _ = enrolled
    problem(client.get(f"/workshops/{wid}/enrolments", headers=headers), 403, "forbidden")


def test_a_student_never_sees_other_students_identities(client, enrolled, student_headers):
    wid, _, eid = enrolled
    other = student_headers()
    enrol(client, wid, other, accept_waitlist=False)
    mine = client.get("/enrolments", headers=other).text
    assert "student_name" not in mine and "student_id" not in mine
    assert eid not in mine


def test_another_instructor_cannot_touch_the_workshop(client, enrolled, session, settings):
    wid, _, _ = enrolled
    other = auth(make_account(session, Role.instructor), settings)
    problem(client.get(f"/workshops/{wid}/enrolments", headers=other), 404, "not_found")
    problem(
        client.patch(f"/workshops/{wid}", json={"title": "Mine now"}, headers=other),
        404,
        "not_found",
    )
    problem(client.delete(f"/workshops/{wid}", headers=other), 404, "not_found")
    assert client.get(f"/workshops/{wid}").json()["status"] == "published"


def test_an_instructor_may_cancel_only_enrolments_in_their_own_workshop(
    client, enrolled, session, settings
):
    _, _, eid = enrolled
    other = auth(make_account(session, Role.instructor), settings)
    problem(client.delete(f"/enrolments/{eid}", headers=other), 404, "not_found")


# ---- every protected route ----


@pytest.mark.parametrize(("method", "template"), ROUTES)
def test_no_token_is_401_on_every_protected_route(client, method, template):
    r = call(client, method, template)
    problem(r, 401, "unauthorized")
    assert r.headers["www-authenticate"] == "Bearer"


def forged(settings, kind, role="admin", sub="usr_abc123"):
    now = datetime.now(timezone.utc)
    claims = {"sub": sub, "role": role, "iat": now, "exp": now + timedelta(hours=1)}
    if kind == "expired":
        claims["exp"] = now - timedelta(minutes=1)
    if kind == "wrong key":
        return jwt.encode(claims, "k" * 64, algorithm="HS256")
    if kind == "alg none":
        return jwt.encode(claims, None, algorithm="none")
    if kind == "wrong alg":
        return jwt.encode(claims, settings.jwt_secret, algorithm="HS512")
    return jwt.encode(claims, settings.jwt_secret, algorithm="HS256")


@pytest.mark.parametrize(("method", "template"), ROUTES)
@pytest.mark.parametrize("kind", ["wrong key", "alg none", "wrong alg", "expired"])
def test_forged_and_expired_tokens_are_401_on_every_protected_route(
    client, settings, method, template, kind
):
    headers = {"Authorization": f"Bearer {forged(settings, kind)}"}
    problem(call(client, method, template, headers), 401, "unauthorized")


@pytest.mark.parametrize(("method", "template", "role"), PROTECTED)
def test_a_signed_token_for_a_user_that_does_not_exist_is_401(
    client, settings, method, template, role
):
    token = forged(settings, "valid", role=role)
    problem(
        call(client, method, template, {"Authorization": f"Bearer {token}"}), 401, "unauthorized"
    )


# ---- stale identity ----


def test_a_changed_role_invalidates_old_tokens(client, session, settings):
    """A token minted as instructor stops working once the account is no longer one."""
    user = make_account(session, Role.instructor)
    headers = auth(user, settings)
    session.get(User, user.id).role = Role.student.value
    session.commit()
    problem(call(client, "POST", "/workshops", headers), 401, "unauthorized")


def test_a_role_claim_the_account_does_not_hold_is_rejected(client, session, settings):
    """A validly signed token that claims admin for a student account gets nowhere."""
    student = make_account(session, Role.student)
    token = forged(settings, "valid", role="admin", sub=student.id)
    headers = {"Authorization": f"Bearer {token}"}
    problem(client.get("/admin/outbox/dead", headers=headers), 401, "unauthorized")


def test_a_deleted_student_token_cannot_read(client, session, settings):
    student = make_account(session, Role.student)
    headers = auth(student, settings)
    session.delete(student)
    session.commit()
    problem(client.get("/enrolments", headers=headers), 401, "unauthorized")
    problem(client.get("/enrolments/enr_0000abcd", headers=headers), 401, "unauthorized")
