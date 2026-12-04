"""A9: cancel an enrolment, promote the waitlist head, confirm an offer."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.api.schemas import EnrolmentOut
from app.data.models import Enrolment, Outbox, Workshop
from app.domain.enums import Role
from tests.api_helpers import auth, enrol, make_account, new_key, problem


def cancel(client, enrolment_id, headers):
    return client.delete(f"/enrolments/{enrolment_id}", headers=headers)


def confirm(client, enrolment_id, headers):
    """A fresh key each time: the fixture's key was already used to enrol."""
    return client.post(f"/enrolments/{enrolment_id}/confirmation", headers=new_key(headers))


def outbox_kinds(session) -> list[str]:
    session.expire_all()
    return sorted(session.scalars(select(Outbox.kind)).all())


def status_of(session, enrolment_id) -> str:
    session.expire_all()
    return session.get(Enrolment, enrolment_id).status


@pytest.fixture
def full_workshop(client, make_workshop_api, student_headers):
    """One seat taken by `holder`; `second` and `third` are waitlisted, in that order."""
    wid = make_workshop_api(seats=1, waitlist=3)
    people = {}
    for name, accept in (("holder", False), ("second", True), ("third", True)):
        headers = student_headers()
        r = enrol(client, wid, headers, accept_waitlist=accept)
        assert r.status_code == 201, r.text
        people[name] = (headers, r.json()["id"])
    return wid, people


# ---- cancel and promote ----


def test_cancelling_a_confirmed_seat_offers_it_to_the_waitlist_head(client, session, full_workshop):
    wid, p = full_workshop
    r = cancel(client, p["holder"][1], p["holder"][0])
    assert r.status_code == 200, r.text
    assert EnrolmentOut.model_validate(r.json()).status.value == "cancelled"

    assert status_of(session, p["second"][1]) == "offered"
    assert status_of(session, p["third"][1]) == "waitlisted"
    # the offered seat still counts as taken
    assert r.json()["seats_remaining"] == 0
    assert client.get(f"/workshops/{wid}").json()["seats_remaining"] == 0


def test_the_offer_has_a_deadline_and_two_emails_are_queued(client, session, full_workshop):
    _, p = full_workshop
    before = datetime.now(timezone.utc)
    cancel(client, p["holder"][1], p["holder"][0])
    session.expire_all()
    offer = session.get(Enrolment, p["second"][1])
    assert offer.promoted_at is not None
    left = offer.promotion_deadline - before  # the workshop's default window, 12 hours
    assert timedelta(hours=11) < left <= timedelta(hours=12, minutes=1)
    kinds = outbox_kinds(session)
    assert kinds.count("promotion_offer") == 1
    assert kinds.count("cancellation_receipt") == 1


def test_the_next_waiting_student_moves_up_after_a_promotion(
    client, instructor_headers, full_workshop
):
    wid, p = full_workshop
    cancel(client, p["holder"][1], p["holder"][0])
    roster = client.get(f"/workshops/{wid}/enrolments", headers=instructor_headers).json()["items"]
    third = next(e for e in roster if e["enrolment_id"] == p["third"][1])
    assert third["waitlist_position"] == 1


def test_cancelling_a_waitlisted_enrolment_promotes_nobody(client, session, full_workshop):
    wid, p = full_workshop
    cancel(client, p["second"][1], p["second"][0])
    assert status_of(session, p["holder"][1]) == "confirmed"
    assert status_of(session, p["third"][1]) == "waitlisted"
    assert "promotion_offer" not in outbox_kinds(session)
    assert client.get(f"/workshops/{wid}").json()["seats_remaining"] == 0


def test_with_an_empty_waitlist_the_seat_returns_to_the_pool(
    client, make_workshop_api, student_headers
):
    wid = make_workshop_api(seats=1)
    headers = student_headers()
    r = enrol(client, wid, headers)
    out = cancel(client, r.json()["id"], headers)
    assert out.json()["seats_remaining"] == 1
    assert enrol(client, wid, student_headers()).status_code == 201


def test_cancelling_an_offered_seat_offers_it_to_the_next_student(client, session, full_workshop):
    _, p = full_workshop
    cancel(client, p["holder"][1], p["holder"][0])  # second is now offered
    cancel(client, p["second"][1], p["second"][0])  # declines the offer
    assert status_of(session, p["third"][1]) == "offered"


def test_cancelling_twice_is_harmless(client, session, full_workshop):
    _, p = full_workshop
    cancel(client, p["holder"][1], p["holder"][0])
    emails = len(outbox_kinds(session))
    again = cancel(client, p["holder"][1], p["holder"][0])
    assert again.status_code == 200 and again.json()["status"] == "cancelled"
    assert len(outbox_kinds(session)) == emails
    offered = session.scalar(
        select(func.count()).select_from(Enrolment).where(Enrolment.status == "offered")
    )
    assert offered == 1  # still exactly one offer


def test_a_cancelled_student_can_enrol_again(client, make_workshop_api, student_headers):
    wid = make_workshop_api()
    headers = student_headers()
    r = enrol(client, wid, headers)
    cancel(client, r.json()["id"], headers)
    assert enrol(client, wid, new_key(headers)).status_code == 201


def test_the_instructor_who_owns_the_workshop_can_cancel_a_student(
    client, session, instructor_headers, full_workshop
):
    _, p = full_workshop
    r = cancel(client, p["holder"][1], instructor_headers)
    assert r.status_code == 200
    assert status_of(session, p["second"][1]) == "offered"


def test_cancelling_after_the_workshop_started_is_409(client, session, full_workshop):
    wid, p = full_workshop
    session.get(Workshop, wid).starts_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    session.commit()
    problem(cancel(client, p["holder"][1], p["holder"][0]), 409, "workshop_closed")


# ---- who may cancel (IDOR) ----


def test_a_foreign_student_gets_404_and_nothing_changes(
    client, session, student_headers, full_workshop
):
    _, p = full_workshop
    problem(cancel(client, p["holder"][1], student_headers()), 404, "not_found")
    assert status_of(session, p["holder"][1]) == "confirmed"


def test_another_instructor_gets_404(client, session, settings, full_workshop):
    _, p = full_workshop
    other = auth(make_account(session, Role.instructor), settings)
    problem(cancel(client, p["holder"][1], other), 404, "not_found")


def test_admin_gets_403_and_anonymous_gets_401(client, session, settings, full_workshop):
    _, p = full_workshop
    admin = auth(make_account(session, Role.admin), settings)
    problem(cancel(client, p["holder"][1], admin), 403, "forbidden")
    assert client.delete(f"/enrolments/{p['holder'][1]}").status_code == 401


def test_unknown_and_malformed_enrolment_ids(client, student_headers):
    headers = student_headers()
    problem(cancel(client, "enr_0000abcd", headers), 404, "not_found")
    assert cancel(client, "nope", headers).status_code == 422


# ---- the deadline rule ----


def test_the_deadline_is_capped_by_the_time_left_before_the_workshop(
    client, session, full_workshop
):
    wid, p = full_workshop
    session.get(Workshop, wid).starts_at = datetime.now(timezone.utc) + timedelta(hours=5)
    session.commit()
    cancel(client, p["holder"][1], p["holder"][0])
    session.expire_all()
    left = session.get(Enrolment, p["second"][1]).promotion_deadline - datetime.now(timezone.utc)
    assert timedelta(hours=4, minutes=55) < left <= timedelta(hours=5)


def test_too_close_to_the_start_no_offer_is_made_and_the_instructor_is_told(
    client, session, full_workshop
):
    wid, p = full_workshop
    session.get(Workshop, wid).starts_at = datetime.now(timezone.utc) + timedelta(hours=1)
    session.commit()
    r = cancel(client, p["holder"][1], p["holder"][0])
    assert status_of(session, p["second"][1]) == "waitlisted"
    assert r.json()["seats_remaining"] == 1  # the seat stays free
    assert "seat_unfilled" in outbox_kinds(session)
    assert "promotion_offer" not in outbox_kinds(session)


# ---- confirm ----


@pytest.fixture
def offered(full_workshop, client):
    """`second` holds an offer."""
    wid, p = full_workshop
    cancel(client, p["holder"][1], p["holder"][0])
    return wid, p


def test_confirming_an_offer_makes_it_a_confirmed_seat(client, session, offered):
    wid, p = offered
    headers, eid = p["second"]
    r = confirm(client, eid, headers)
    assert r.status_code == 201, r.text
    e = EnrolmentOut.model_validate(r.json())
    assert (e.status.value, e.waitlist_position) == ("confirmed", None)
    assert status_of(session, eid) == "confirmed"
    assert client.get(f"/workshops/{wid}").json()["seats_remaining"] == 0
    assert outbox_kinds(session).count("enrolment_confirmation") == 2  # holder, then second


def test_confirming_without_an_offer_is_409(client, full_workshop):
    _, p = full_workshop
    problem(confirm(client, p["holder"][1], p["holder"][0]), 409, "offer_not_available")  # seat
    problem(confirm(client, p["second"][1], p["second"][0]), 409, "offer_not_available")  # waiting


def test_confirming_after_the_deadline_is_409(client, session, offered):
    _, p = offered
    headers, eid = p["second"]
    session.expire_all()
    session.get(Enrolment, eid).promotion_deadline = datetime.now(timezone.utc) - timedelta(
        minutes=1
    )
    session.commit()
    problem(confirm(client, eid, headers), 409, "offer_not_available")
    assert status_of(session, eid) == "offered"


def test_nobody_else_can_confirm_the_offer(client, session, settings, student_headers, offered):
    _, p = offered
    eid = p["second"][1]
    problem(confirm(client, eid, student_headers()), 404, "not_found")
    problem(confirm(client, eid, p["third"][0]), 404, "not_found")
    instructor = auth(make_account(session, Role.instructor), settings)
    problem(confirm(client, eid, instructor), 403, "forbidden")
    assert status_of(session, eid) == "offered"


def test_confirm_needs_a_token_and_a_key(client, offered):
    _, p = offered
    eid = p["second"][1]
    assert client.post(f"/enrolments/{eid}/confirmation").status_code in (401, 422)
    no_key = {k: v for k, v in p["second"][0].items() if k != "Idempotency-Key"}
    assert client.post(f"/enrolments/{eid}/confirmation", headers=no_key).status_code == 422


def test_cancelling_a_workshop_voids_an_open_offer(client, offered, instructor_headers):
    wid, p = offered
    client.delete(f"/workshops/{wid}", headers=instructor_headers)
    problem(confirm(client, p["second"][1], p["second"][0]), 409, "offer_not_available")
