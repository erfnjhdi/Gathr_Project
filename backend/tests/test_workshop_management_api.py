"""A6b: edit a workshop, cancel a workshop, and the instructor roster."""

import pytest
from sqlalchemy import func, select

from app.api.schemas import Roster, WorkshopOut
from app.data.models import Enrolment, Outbox, Workshop
from app.domain.enums import Role
from tests.api_helpers import auth, enrol, make_account, problem


def patch(client, wid, headers, **body):
    return client.patch(f"/workshops/{wid}", json=body, headers=headers)


# ---- PATCH ----


def test_owner_can_change_title_and_waitlist_capacity(
    client, make_workshop_api, instructor_headers
):
    wid = make_workshop_api(seats=2, waitlist=2)
    r = patch(client, wid, instructor_headers, title="  Advanced Pottery ", waitlist_capacity=5)
    assert r.status_code == 200, r.text
    w = WorkshopOut.model_validate(r.json())
    assert (w.title, w.waitlist_capacity, w.waitlist_remaining) == ("Advanced Pottery", 5, 5)
    assert client.get(f"/workshops/{wid}").json()["title"] == "Advanced Pottery"


def test_one_field_alone_is_enough(client, make_workshop_api, instructor_headers):
    wid = make_workshop_api(waitlist=2)
    r = patch(client, wid, instructor_headers, title="Renamed")
    assert (r.json()["title"], r.json()["waitlist_capacity"]) == ("Renamed", 2)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"title": None},
        {"waitlist_capacity": None},
        {"title": "   "},
        {"title": ""},
        {"waitlist_capacity": 21},
        {"waitlist_capacity": -1},
        {"seats_total": 50},  # not editable
        {"instructor_id": "usr_abcd"},
        {"status": "cancelled"},
    ],
)
def test_invalid_updates_are_422(client, make_workshop_api, instructor_headers, body):
    wid = make_workshop_api()
    assert patch(client, wid, instructor_headers, **body).status_code == 422


def test_lowering_waitlist_capacity_never_evicts(
    client, session, make_workshop_api, instructor_headers, student_headers
):
    wid = make_workshop_api(seats=1, waitlist=3)
    enrol(client, wid, student_headers())
    for _ in range(2):
        enrol(client, wid, student_headers(), accept_waitlist=True)

    r = patch(client, wid, instructor_headers, waitlist_capacity=0)
    assert r.status_code == 200
    assert r.json()["waitlist_remaining"] == 0  # clamped, never negative
    waiting = session.scalar(
        select(func.count()).select_from(Enrolment).where(Enrolment.status == "waitlisted")
    )
    assert waiting == 2  # nobody was removed
    problem(enrol(client, wid, student_headers(), accept_waitlist=True), 409, "waitlist_full")


def test_other_instructor_gets_404(client, session, settings, make_workshop_api):
    wid = make_workshop_api()
    other = auth(make_account(session, Role.instructor), settings)
    problem(patch(client, wid, other, title="Hijack"), 404, "not_found")
    assert client.get(f"/workshops/{wid}").json()["title"] == "Pottery"


def test_students_and_admins_get_403(client, session, settings, make_workshop_api, student_headers):
    wid = make_workshop_api()
    problem(patch(client, wid, student_headers(), title="x"), 403, "forbidden")
    admin = auth(make_account(session, Role.admin), settings)
    problem(patch(client, wid, admin, title="x"), 403, "forbidden")


def test_update_requires_a_token(client, make_workshop_api):
    wid = make_workshop_api()
    assert patch(client, wid, {}, title="x").status_code == 401


def test_unknown_workshop_is_404(client, instructor_headers):
    problem(patch(client, "wsp_0000abcd", instructor_headers, title="x"), 404, "not_found")


def test_cancelled_workshop_cannot_be_edited(client, make_workshop_api, instructor_headers):
    wid = make_workshop_api()
    client.delete(f"/workshops/{wid}", headers=instructor_headers)
    problem(patch(client, wid, instructor_headers, title="x"), 409, "workshop_closed")


# ---- DELETE (cancel workshop) ----


def test_cancelling_a_workshop_cancels_every_active_enrolment_and_queues_emails(
    client, session, make_workshop_api, instructor_headers, student_headers
):
    wid = make_workshop_api(seats=1, waitlist=2)
    enrol(client, wid, student_headers())
    enrol(client, wid, student_headers(), accept_waitlist=True)
    enrol(client, wid, student_headers(), accept_waitlist=True)
    session.query(Outbox).delete()  # only look at what the cancellation queues
    session.commit()

    r = client.delete(f"/workshops/{wid}", headers=instructor_headers)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "cancelled"
    assert r.json()["seats_remaining"] == 1

    session.expire_all()
    assert session.scalars(select(Enrolment.status)).all() == ["cancelled"] * 3
    assert session.scalars(select(Outbox.kind)).all() == ["workshop_cancelled"] * 3


def test_cancelling_a_workshop_cancels_an_offered_seat_too(
    client, session, make_workshop_api, instructor_headers, student_headers
):
    wid = make_workshop_api(seats=1, waitlist=1)
    first = student_headers()
    r1 = enrol(client, wid, first)
    enrol(client, wid, student_headers(), accept_waitlist=True)
    client.delete(f"/enrolments/{r1.json()['id']}", headers=first)  # promotes the waiting student
    session.expire_all()
    assert "offered" in session.scalars(select(Enrolment.status)).all()

    client.delete(f"/workshops/{wid}", headers=instructor_headers)
    session.expire_all()
    assert set(session.scalars(select(Enrolment.status)).all()) == {"cancelled"}


def test_cancelled_workshop_leaves_the_public_list_and_closes_enrolment(
    client, make_workshop_api, instructor_headers, student_headers
):
    wid = make_workshop_api()
    client.delete(f"/workshops/{wid}", headers=instructor_headers)
    assert wid not in [w["id"] for w in client.get("/workshops").json()["items"]]
    assert client.get(f"/workshops/{wid}").json()["status"] == "cancelled"
    problem(enrol(client, wid, student_headers()), 409, "workshop_closed")


def test_cancelling_twice_changes_nothing(
    client, session, make_workshop_api, instructor_headers, student_headers
):
    wid = make_workshop_api()
    enrol(client, wid, student_headers())
    client.delete(f"/workshops/{wid}", headers=instructor_headers)
    emails = session.scalar(select(func.count()).select_from(Outbox))
    again = client.delete(f"/workshops/{wid}", headers=instructor_headers)
    assert again.status_code == 200 and again.json()["status"] == "cancelled"
    session.expire_all()
    assert session.scalar(select(func.count()).select_from(Outbox)) == emails


def test_only_the_owner_may_cancel_a_workshop(
    client, session, settings, make_workshop_api, student_headers
):
    wid = make_workshop_api()
    other = auth(make_account(session, Role.instructor), settings)
    problem(client.delete(f"/workshops/{wid}", headers=other), 404, "not_found")
    problem(client.delete(f"/workshops/{wid}", headers=student_headers()), 403, "forbidden")
    assert client.delete(f"/workshops/{wid}").status_code == 401
    session.expire_all()
    assert session.get(Workshop, wid).status == "published"


def test_cancelling_an_unknown_workshop_is_404(client, instructor_headers):
    problem(client.delete("/workshops/wsp_0000abcd", headers=instructor_headers), 404, "not_found")


# ---- roster ----


def test_roster_lists_holders_then_the_waitlist_in_order(
    client, make_workshop_api, instructor_headers, student_headers
):
    wid = make_workshop_api(seats=2, waitlist=3)
    for _ in range(2):
        enrol(client, wid, student_headers())
    waiting = [enrol(client, wid, student_headers(), accept_waitlist=True) for _ in range(2)]

    r = client.get(f"/workshops/{wid}/enrolments", headers=instructor_headers)
    assert r.status_code == 200, r.text
    roster = Roster.model_validate(r.json())
    assert roster.workshop_id == wid
    assert [(e.status.value, e.waitlist_position) for e in roster.items] == [
        ("confirmed", None),
        ("confirmed", None),
        ("waitlisted", 1),
        ("waitlisted", 2),
    ]
    assert [e.enrolment_id for e in roster.items[2:]] == [w.json()["id"] for w in waiting]
    assert all(e.student_name for e in roster.items)


def test_roster_leaves_out_cancelled_enrolments(
    client, make_workshop_api, instructor_headers, student_headers
):
    wid = make_workshop_api()
    headers = student_headers()
    r = enrol(client, wid, headers)
    client.delete(f"/enrolments/{r.json()['id']}", headers=headers)
    r = client.get(f"/workshops/{wid}/enrolments", headers=instructor_headers)
    assert r.json()["items"] == []


def test_roster_is_owner_only(client, session, settings, make_workshop_api, student_headers):
    wid = make_workshop_api()
    other = auth(make_account(session, Role.instructor), settings)
    problem(client.get(f"/workshops/{wid}/enrolments", headers=other), 404, "not_found")
    problem(client.get(f"/workshops/{wid}/enrolments", headers=student_headers()), 403, "forbidden")
    admin = auth(make_account(session, Role.admin), settings)
    problem(client.get(f"/workshops/{wid}/enrolments", headers=admin), 403, "forbidden")
    assert client.get(f"/workshops/{wid}/enrolments").status_code == 401


def test_roster_of_unknown_workshop_is_404(client, instructor_headers):
    r = client.get("/workshops/wsp_0000abcd/enrolments", headers=instructor_headers)
    problem(r, 404, "not_found")
