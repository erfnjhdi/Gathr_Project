"""Instructor subscriptions: gating workshop creation and editing, recorded by an admin."""

from datetime import datetime, timedelta, timezone

import pytest

from app.api.schemas import SubscriptionOut
from app.domain.enums import Role
from tests.api_helpers import auth, enrol, make_account, problem


def when(days: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def body(**extra) -> dict:
    return {
        "title": "Pottery",
        "starts_at": when(7),
        "seats_total": 1,
        "waitlist_capacity": 2,
    } | extra


def set_subscription(client, admin_headers, instructor_id, active_until):
    return client.put(
        f"/admin/instructors/{instructor_id}/subscription",
        json={"active_until": active_until},
        headers=admin_headers,
    )


@pytest.fixture
def admin_headers(session, settings) -> dict:
    return auth(make_account(session, Role.admin), settings)


@pytest.fixture
def lapsed(session, settings):
    """An instructor whose subscription ended yesterday."""
    user = make_account(session, Role.instructor)
    user.subscription_active_until = datetime.now(timezone.utc) - timedelta(days=1)
    session.commit()
    return user, auth(user, settings)


# ---- what a lapsed subscription blocks ----


def test_creating_a_workshop_needs_a_subscription(client, lapsed):
    _, headers = lapsed
    r = client.post("/workshops", json=body(), headers=headers)
    problem(r, 403, "forbidden")
    assert "subscription" in r.json()["detail"]


def test_an_instructor_who_never_paid_is_blocked_too(client, session, settings):
    user = make_account(session, Role.instructor)
    user.subscription_active_until = None
    session.commit()
    problem(client.post("/workshops", json=body(), headers=auth(user, settings)), 403, "forbidden")


def test_editing_needs_a_subscription_but_cancelling_and_the_roster_do_not(
    client, session, instructor_user, instructor_headers
):
    wid = client.post("/workshops", json=body(), headers=instructor_headers).json()["id"]
    instructor_user.subscription_active_until = datetime.now(timezone.utc) - timedelta(minutes=1)
    session.commit()

    r = client.patch(f"/workshops/{wid}", json={"title": "New"}, headers=instructor_headers)
    problem(r, 403, "forbidden")
    assert client.get(f"/workshops/{wid}/enrolments", headers=instructor_headers).status_code == 200
    assert client.delete(f"/workshops/{wid}", headers=instructor_headers).status_code == 200


def test_a_foreign_workshop_is_still_a_404_for_a_lapsed_instructor(
    client, instructor_headers, lapsed
):
    wid = client.post("/workshops", json=body(), headers=instructor_headers).json()["id"]
    _, headers = lapsed
    problem(
        client.patch(f"/workshops/{wid}", json={"title": "x"}, headers=headers), 404, "not_found"
    )


def test_students_are_not_affected_when_the_subscription_lapses(
    client, session, instructor_user, instructor_headers, student_headers
):
    wid = client.post("/workshops", json=body(), headers=instructor_headers).json()["id"]
    holder, waiting = student_headers(), student_headers()
    held = enrol(client, wid, holder).json()
    instructor_user.subscription_active_until = datetime.now(timezone.utc) - timedelta(days=1)
    session.commit()

    queued = enrol(client, wid, waiting, accept_waitlist=True)
    assert (queued.status_code, queued.json()["status"]) == (201, "waitlisted")
    client.delete(f"/enrolments/{held['id']}", headers=holder)  # frees the seat
    assert (
        client.get(f"/enrolments/{queued.json()['id']}", headers=waiting).json()["status"]
        == "offered"
    )
    assert client.get("/workshops").status_code == 200


# ---- reading it ----


def test_an_instructor_reads_their_own_subscription(client, instructor_user, instructor_headers):
    r = client.get("/subscription", headers=instructor_headers)
    assert r.status_code == 200
    out = SubscriptionOut.model_validate(r.json())
    assert (out.instructor_id, out.active) == (instructor_user.id, True)


def test_a_lapsed_subscription_reads_as_inactive(client, lapsed):
    user, headers = lapsed
    out = client.get("/subscription", headers=headers).json()
    assert (out["instructor_id"], out["active"]) == (user.id, False)
    assert out["active_until"] is not None


def test_only_instructors_read_a_subscription(client, admin_headers, student_headers):
    problem(client.get("/subscription", headers=admin_headers), 403, "forbidden")
    problem(client.get("/subscription", headers=student_headers()), 403, "forbidden")
    problem(client.get("/subscription"), 401, "unauthorized")


# ---- the admin records it ----


def test_the_admin_renews_a_lapsed_instructor(client, admin_headers, lapsed):
    user, headers = lapsed
    problem(client.post("/workshops", json=body(), headers=headers), 403, "forbidden")

    r = set_subscription(client, admin_headers, user.id, when(30))
    assert r.status_code == 200
    out = SubscriptionOut.model_validate(r.json())
    assert (out.instructor_id, out.active) == (user.id, True)
    assert client.post("/workshops", json=body(), headers=headers).status_code == 201
    assert client.get("/subscription", headers=headers).json()["active"] is True


def test_the_admin_can_end_a_subscription_and_repeating_a_call_changes_nothing(
    client, admin_headers, instructor_user, instructor_headers
):
    when_past = when(-1)
    first = set_subscription(client, admin_headers, instructor_user.id, when_past)
    again = set_subscription(client, admin_headers, instructor_user.id, when_past)
    assert first.status_code == again.status_code == 200
    assert first.json() == again.json()
    assert first.json()["active"] is False
    problem(client.post("/workshops", json=body(), headers=instructor_headers), 403, "forbidden")


def test_only_an_admin_may_record_a_subscription(
    client, instructor_user, instructor_headers, student_headers
):
    path = f"/admin/instructors/{instructor_user.id}/subscription"
    payload = {"active_until": when(30)}
    problem(
        client.put(path, json=payload, headers=instructor_headers), 403, "forbidden"
    )  # no self-renewal
    problem(client.put(path, json=payload, headers=student_headers()), 403, "forbidden")
    problem(client.put(path, json=payload), 401, "unauthorized")


def test_the_target_must_be_an_existing_instructor(client, session, admin_headers):
    student = make_account(session, Role.student)
    admin = make_account(session, Role.admin)
    for target in (student.id, admin.id, "usr_dead"):
        problem(set_subscription(client, admin_headers, target, when(30)), 404, "not_found")


@pytest.mark.parametrize(
    "payload",
    [
        {"active_until": "2030-01-01T00:00:00"},  # no timezone
        {"active_until": "tomorrow"},
        {"active_until": None},
        {},
        {"active_until": "2030-01-01T00:00:00Z", "role": "admin"},
    ],
)
def test_bad_dates_are_a_422(client, admin_headers, instructor_user, payload):
    r = client.put(
        f"/admin/instructors/{instructor_user.id}/subscription",
        json=payload,
        headers=admin_headers,
    )
    problem(r, 422, "validation_error")


def test_extreme_dates_are_stored_as_the_nearest_limit(client, admin_headers, instructor_user):
    def put(value):
        return set_subscription(client, admin_headers, instructor_user.id, value)

    far = put("9999-12-31T23:59:59-12:00")
    assert far.status_code == 200
    assert far.json()["active_until"].startswith("2100-01-01T00:00:00") and far.json()["active"]
    early = put("0001-01-01T00:00:00+01:00")
    assert early.status_code == 200
    assert early.json()["active_until"].startswith("2000-01-01T00:00:00")
    assert early.json()["active"] is False


def test_the_end_date_is_stored_in_utc(client, admin_headers, instructor_user):
    r = set_subscription(client, admin_headers, instructor_user.id, "2030-06-01T12:00:00+02:00")
    assert r.json()["active_until"].startswith("2030-06-01T10:00:00")
