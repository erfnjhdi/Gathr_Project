from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from app.api.errors import Problem
from app.api.schemas import WorkshopList, WorkshopOut
from app.core.security import create_access_token, hash_password
from app.data.models import User
from app.domain import ids
from app.domain.actor import Actor
from app.domain.enums import Role
from tests.helpers import PAID_UNTIL, make_enrolment, make_user, make_workshop

PASSWORD = "correct-horse-battery"


def future(days: int = 14) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def body(**overrides) -> dict:
    return {"title": "Pottery basics", "starts_at": future(), "seats_total": 10} | overrides


def make_account(session, role: Role) -> User:
    user = User(
        id=ids.new_id(ids.USER),
        email=f"{role.value}-{ids.new_id('x')}@example.com",
        name=role.value.title(),
        password_hash=hash_password(PASSWORD),
        role=role.value,
        subscription_active_until=PAID_UNTIL if role == Role.instructor else None,
    )
    session.add(user)
    session.commit()
    return user


def auth(user: User, settings, **kwargs) -> dict:
    token = create_access_token(
        Actor(user.id, Role(user.role)),
        secret=settings.jwt_secret,
        algorithm="HS256",
        ttl_seconds=900,
        **kwargs,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def instructor(session) -> User:
    return make_account(session, Role.instructor)


@pytest.fixture
def instructor_headers(instructor, settings) -> dict:
    return auth(instructor, settings)


def problem(response, status: int, problem_type: str) -> None:
    assert response.status_code == status, response.text
    parsed = Problem.model_validate(response.json())
    assert parsed.type.value == problem_type


# ---- create ----


def test_instructor_creates_a_workshop(client, instructor, instructor_headers):
    r = client.post("/workshops", json=body(), headers=instructor_headers)
    assert r.status_code == 201
    w = WorkshopOut.model_validate(r.json())
    assert w.id.startswith("wsp_")
    assert w.instructor_id == instructor.id  # ownership comes from the token
    assert (w.status.value, w.seats_total, w.seats_remaining) == ("published", 10, 10)
    assert (w.waitlist_capacity, w.waitlist_remaining) == (10, 10)  # default capacity


def test_waitlist_capacity_zero_disables_the_waitlist(client, instructor_headers):
    r = client.post("/workshops", json=body(waitlist_capacity=0), headers=instructor_headers)
    assert r.status_code == 201
    assert (r.json()["waitlist_capacity"], r.json()["waitlist_remaining"]) == (0, 0)


def test_owner_cannot_be_chosen_by_the_caller(client, instructor_headers):
    r = client.post("/workshops", json=body(instructor_id="usr_other"), headers=instructor_headers)
    assert r.status_code == 422


@pytest.mark.parametrize("role", [Role.student, Role.admin])
def test_only_instructors_may_create(client, session, settings, role):
    headers = auth(make_account(session, role), settings)
    problem(client.post("/workshops", json=body(), headers=headers), 403, "forbidden")


def test_create_requires_a_token(client):
    problem(client.post("/workshops", json=body()), 401, "unauthorized")


@pytest.mark.parametrize(
    "bad",
    [
        {"seats_total": 0},
        {"seats_total": 501},
        {"waitlist_capacity": -1},
        {"waitlist_capacity": 21},
        {"title": ""},
        {"title": "   "},
        {"title": "x" * 121},
        {"starts_at": "not a date"},
        {"seats_total": "ten"},
        {"unknown_field": 1},
    ],
)
def test_invalid_input_is_rejected(client, instructor_headers, bad):
    r = client.post("/workshops", json=body(**bad), headers=instructor_headers)
    assert r.status_code == 422


def test_start_time_must_be_future_and_timezone_aware(client, instructor_headers):
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    problem(
        client.post("/workshops", json=body(starts_at=past), headers=instructor_headers),
        422,
        "validation_error",
    )
    naive = (datetime.now() + timedelta(days=3)).replace(tzinfo=None).isoformat()
    problem(
        client.post("/workshops", json=body(starts_at=naive), headers=instructor_headers),
        422,
        "validation_error",
    )


def test_title_is_trimmed(client, instructor_headers):
    r = client.post("/workshops", json=body(title="  Pottery  "), headers=instructor_headers)
    assert r.json()["title"] == "Pottery"


def test_token_for_a_deleted_user_is_rejected(client, session, instructor, settings):
    headers = auth(instructor, settings)
    session.delete(instructor)
    session.commit()
    problem(client.post("/workshops", json=body(), headers=headers), 401, "unauthorized")


def test_token_with_a_stale_role_is_rejected(client, session, instructor, settings):
    headers = auth(instructor, settings)  # token says instructor
    instructor.role = Role.student.value  # but the account was demoted since
    session.commit()
    problem(client.post("/workshops", json=body(), headers=headers), 401, "unauthorized")


# ---- read ----


def test_get_workshop_is_public_and_reports_counts(client, session, instructor):
    w = make_workshop(session, instructor, seats=3, waitlist=2)
    students = [make_user(session) for _ in range(4)]
    make_enrolment(session, w, students[0], "confirmed")
    make_enrolment(session, w, students[1], "offered")  # an offered seat is still taken
    make_enrolment(session, w, students[2], "waitlisted", seq=1)
    make_enrolment(session, w, students[3], "cancelled")  # does not count
    session.commit()

    r = client.get(f"/workshops/{w.id}")
    assert r.status_code == 200
    out = WorkshopOut.model_validate(r.json())
    assert (out.seats_total, out.seats_remaining) == (3, 1)
    assert (out.waitlist_capacity, out.waitlist_remaining) == (2, 1)


def test_waitlist_remaining_never_negative_after_capacity_is_lowered(client, session, instructor):
    w = make_workshop(session, instructor, seats=1, waitlist=3)
    for seq, student in enumerate([make_user(session) for _ in range(3)], start=1):
        make_enrolment(session, w, student, "waitlisted", seq=seq)
    w.waitlist_capacity = 1
    session.commit()
    assert client.get(f"/workshops/{w.id}").json()["waitlist_remaining"] == 0


def test_responses_never_expose_student_identities(client, session, instructor):
    w = make_workshop(session, instructor, seats=2)
    student = make_user(session)
    make_enrolment(session, w, student, "confirmed")
    session.commit()
    detail = client.get(f"/workshops/{w.id}").text
    listing = client.get("/workshops").text
    assert student.id not in detail + listing and student.email not in detail + listing
    assert set(client.get(f"/workshops/{w.id}").json()) == set(WorkshopOut.model_fields)


def test_unknown_and_malformed_ids(client):
    problem(client.get("/workshops/wsp_deadbeef"), 404, "not_found")
    assert client.get("/workshops/not-an-id").status_code == 422


def test_cancelled_workshop_is_still_viewable_by_id(client, session, instructor):
    w = make_workshop(session, instructor)
    w.status = "cancelled"
    session.commit()
    assert client.get(f"/workshops/{w.id}").json()["status"] == "cancelled"


# ---- list ----


def test_list_shows_only_published_in_start_order_with_pagination(client, session, instructor):
    soon = make_workshop(session, instructor)
    soon.starts_at = datetime.now(timezone.utc) + timedelta(days=1)
    later = make_workshop(session, instructor)
    later.starts_at = datetime.now(timezone.utc) + timedelta(days=9)
    hidden = make_workshop(session, instructor)
    hidden.status = "cancelled"
    session.commit()

    page = WorkshopList.model_validate(client.get("/workshops").json())
    assert [w.id for w in page.items] == [soon.id, later.id]
    assert (page.total, page.limit, page.offset) == (2, 20, 0)

    second = WorkshopList.model_validate(client.get("/workshops?limit=1&offset=1").json())
    assert [w.id for w in second.items] == [later.id] and second.total == 2


def test_list_can_be_sorted_by_newest_created(client, session, instructor):
    from sqlalchemy import text

    first = make_workshop(session, instructor)  # starts soonest, created first
    first.starts_at = datetime.now(timezone.utc) + timedelta(days=1)
    last = make_workshop(session, instructor)  # starts latest, created last
    last.starts_at = datetime.now(timezone.utc) + timedelta(days=30)
    session.flush()
    session.execute(
        text("UPDATE workshops SET created_at = now() - interval '1 hour' WHERE id = :i"),
        {"i": first.id},
    )
    session.commit()

    by_start = client.get("/workshops").json()["items"]
    newest = client.get("/workshops?sort=newest").json()["items"]
    assert [w["id"] for w in by_start] == [first.id, last.id]
    assert [w["id"] for w in newest] == [last.id, first.id]


def test_unknown_sort_value_is_rejected(client):
    assert client.get("/workshops?sort=oldest").status_code == 422


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1", "limit=abc"])
def test_list_validates_paging(client, query):
    assert client.get(f"/workshops?{query}").status_code == 422


def test_list_uses_a_constant_number_of_queries(client, session, instructor, engine):
    for _ in range(8):
        w = make_workshop(session, instructor)
        make_enrolment(session, w, make_user(session), "confirmed")
    session.commit()

    statements: list[str] = []

    def count(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        assert len(client.get("/workshops").json()["items"]) == 8
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(statements) <= 4, statements  # not one query per workshop
