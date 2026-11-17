from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, text

from app.api.errors import Problem
from app.api.schemas import EnrolmentOut
from app.core.security import create_access_token, hash_password
from app.data.models import Enrolment, Outbox, User, Workshop
from app.data.repositories import OutboxRepository
from app.domain import ids
from app.domain.actor import Actor
from app.domain.enums import Role
from tests.helpers import make_enrolment

KEY = {"Idempotency-Key": "8c1f2e40-5b9a-4d2c-91ab-7e0d3f6a1b22"}


def make_account(session, role: Role) -> User:
    user = User(
        id=ids.new_id(ids.USER),
        email=f"{role.value}-{ids.new_id('x')}@example.com",
        name=role.value.title(),
        password_hash=hash_password("correct-horse-battery"),
        role=role.value,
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


@pytest.fixture
def make_workshop_api(client, session, settings):
    """Creates a workshop through the API as a fresh instructor."""
    instructor = make_account(session, Role.instructor)

    def _make(seats: int = 2, waitlist: int = 2) -> str:
        r = client.post(
            "/workshops",
            json={
                "title": "Pottery",
                "starts_at": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
                "seats_total": seats,
                "waitlist_capacity": waitlist,
            },
            headers=auth(instructor, settings),
        )
        assert r.status_code == 201, r.text
        return r.json()["id"]

    return _make


@pytest.fixture
def student_headers(session, settings):
    """A new student per call, so one test can use several."""

    def _make() -> dict:
        return auth(make_account(session, Role.student), settings)

    return _make


def enrol(client, workshop_id, headers, **body):
    return client.post(f"/workshops/{workshop_id}/enrolments", json=body, headers=headers)


def problem(response, status: int, problem_type: str) -> None:
    assert response.status_code == status, response.text
    assert Problem.model_validate(response.json()).type.value == problem_type


# ---- happy paths ----


def test_enrol_confirms_a_seat(client, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=2)
    r = enrol(client, wid, student_headers())
    assert r.status_code == 201
    e = EnrolmentOut.model_validate(r.json())
    assert (e.status.value, e.waitlist_position) == ("confirmed", None)
    assert (e.workshop_id, e.seats_remaining, e.waitlist_remaining) == (wid, 1, 2)
    assert client.get(f"/workshops/{wid}").json()["seats_remaining"] == 1


def test_full_workshop_rejects_without_waitlist_consent(client, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1)
    enrol(client, wid, student_headers())
    problem(enrol(client, wid, student_headers()), 409, "workshop_full")
    # a rejected request leaves the counts untouched
    w = client.get(f"/workshops/{wid}").json()
    assert (w["seats_remaining"], w["waitlist_remaining"]) == (0, 2)


def test_waitlist_positions_follow_arrival_order(client, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1, waitlist=3)
    enrol(client, wid, student_headers())
    first = enrol(client, wid, student_headers(), accept_waitlist=True)
    second = enrol(client, wid, student_headers(), accept_waitlist=True)
    assert first.status_code == second.status_code == 201
    assert (first.json()["status"], first.json()["waitlist_position"]) == ("waitlisted", 1)
    assert second.json()["waitlist_position"] == 2
    assert (second.json()["seats_remaining"], second.json()["waitlist_remaining"]) == (0, 1)


def test_full_waitlist_rejects(client, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1, waitlist=1)
    enrol(client, wid, student_headers())
    enrol(client, wid, student_headers(), accept_waitlist=True)
    problem(enrol(client, wid, student_headers(), accept_waitlist=True), 409, "waitlist_full")


def test_waitlist_capacity_zero_never_waitlists(client, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1, waitlist=0)
    enrol(client, wid, student_headers())
    problem(enrol(client, wid, student_headers(), accept_waitlist=True), 409, "waitlist_full")


def test_offered_seat_counts_as_taken(client, session, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1)
    workshop = session.get(Workshop, wid)
    make_enrolment(session, workshop, make_account(session, Role.student), "offered")
    session.commit()
    problem(enrol(client, wid, student_headers()), 409, "workshop_full")


def test_can_enrol_again_after_cancelling(client, session, make_workshop_api, settings):
    wid = make_workshop_api()
    student = make_account(session, Role.student)
    make_enrolment(session, session.get(Workshop, wid), student, "cancelled")
    session.commit()
    assert enrol(client, wid, auth(student, settings)).status_code == 201


# ---- duplicates ----


def test_cannot_enrol_twice(client, make_workshop_api, student_headers):
    wid = make_workshop_api()
    headers = student_headers()
    assert enrol(client, wid, headers).status_code == 201
    problem(enrol(client, wid, headers), 409, "already_enrolled")


def test_waitlisted_student_cannot_join_again(client, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1)
    enrol(client, wid, student_headers())
    headers = student_headers()
    enrol(client, wid, headers, accept_waitlist=True)
    problem(enrol(client, wid, headers, accept_waitlist=True), 409, "already_enrolled")


# ---- auth and identity ----


def test_enrol_requires_a_token(client, make_workshop_api):
    wid = make_workshop_api()
    problem(enrol(client, wid, KEY), 401, "unauthorized")


@pytest.mark.parametrize("role", [Role.instructor, Role.admin])
def test_only_students_may_enrol(client, session, settings, make_workshop_api, role):
    wid = make_workshop_api()
    headers = auth(make_account(session, role), settings)
    problem(enrol(client, wid, headers), 403, "forbidden")


def test_deleted_student_token_is_rejected(client, session, settings, make_workshop_api):
    wid = make_workshop_api()
    student = make_account(session, Role.student)
    headers = auth(student, settings)
    session.delete(student)
    session.commit()
    problem(enrol(client, wid, headers), 401, "unauthorized")


def test_student_id_in_the_body_is_rejected(client, make_workshop_api, student_headers):
    wid = make_workshop_api()
    assert enrol(client, wid, student_headers(), student_id="usr_other").status_code == 422


def test_idempotency_key_header_is_required(client, make_workshop_api, student_headers):
    wid = make_workshop_api()
    headers = {k: v for k, v in student_headers().items() if k != "Idempotency-Key"}
    assert enrol(client, wid, headers).status_code == 422


# ---- workshop state ----


def test_unknown_workshop_is_404(client, student_headers):
    problem(enrol(client, "wsp_0000abcd", student_headers()), 404, "not_found")


def test_malformed_workshop_id_is_422(client, student_headers):
    assert enrol(client, "nope", student_headers()).status_code == 422


def test_cancelled_workshop_is_closed(client, session, make_workshop_api, student_headers):
    wid = make_workshop_api()
    session.get(Workshop, wid).status = "cancelled"
    session.commit()
    problem(enrol(client, wid, student_headers()), 409, "workshop_closed")


def test_started_workshop_is_closed(client, session, make_workshop_api, student_headers):
    wid = make_workshop_api()
    session.get(Workshop, wid).starts_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    session.commit()
    problem(enrol(client, wid, student_headers()), 409, "workshop_closed")


# ---- outbox and transaction ----


def test_enrolment_queues_one_email_in_the_same_transaction(
    client, session, make_workshop_api, student_headers
):
    wid = make_workshop_api()
    r = enrol(client, wid, student_headers(), accept_waitlist=False)
    rows = session.scalars(select(Outbox)).all()
    assert len(rows) == 1
    assert (rows[0].kind, rows[0].enrolment_id) == ("enrolment_confirmation", r.json()["id"])
    assert rows[0].payload["workshop_id"] == wid
    assert rows[0].request_id == r.headers["X-Request-ID"]


def test_waitlist_join_queues_its_own_email(client, session, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1)
    enrol(client, wid, student_headers())
    enrol(client, wid, student_headers(), accept_waitlist=True)
    kinds = sorted(session.scalars(select(Outbox.kind)).all())
    assert kinds == ["enrolment_confirmation", "waitlist_joined"]


def test_rejections_queue_nothing(client, session, make_workshop_api, student_headers):
    wid = make_workshop_api(seats=1, waitlist=0)
    enrol(client, wid, student_headers())
    enrol(client, wid, student_headers(), accept_waitlist=True)
    assert session.scalar(select(func.count()).select_from(Outbox)) == 1


def test_failed_outbox_write_rolls_back_the_enrolment(
    client, session, make_workshop_api, student_headers, monkeypatch
):
    wid = make_workshop_api(seats=1)

    def boom(self, row):
        raise RuntimeError("outbox down")

    monkeypatch.setattr(OutboxRepository, "add", boom)
    with pytest.raises(RuntimeError):
        enrol(client, wid, student_headers())
    monkeypatch.undo()
    assert session.scalar(select(func.count()).select_from(Enrolment)) == 0
    assert client.get(f"/workshops/{wid}").json()["seats_remaining"] == 1  # seat not lost


def test_the_workshop_row_is_locked_during_enrolment(
    client, engine, make_workshop_api, student_headers, monkeypatch
):
    """While enrol() runs, another transaction cannot lock the same workshop."""
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.orm import Session

    wid = make_workshop_api()
    seen = {}
    original = OutboxRepository.add

    def probe(self, row):
        with Session(engine) as other:
            try:
                # NO KEY UPDATE: the insert's foreign key already holds a weaker KEY SHARE lock,
                # which would block a plain FOR UPDATE even without our explicit lock.
                other.execute(
                    text("SELECT 1 FROM workshops WHERE id = :i FOR NO KEY UPDATE NOWAIT"),
                    {"i": wid},
                )
                seen["locked"] = False
            except DBAPIError:
                seen["locked"] = True
        return original(self, row)

    monkeypatch.setattr(OutboxRepository, "add", probe)
    assert enrol(client, wid, student_headers()).status_code == 201
    assert seen["locked"] is True
