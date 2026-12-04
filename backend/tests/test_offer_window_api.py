"""Per-workshop offer window: chosen at creation, bounded, then fixed."""

from datetime import datetime, timedelta, timezone

import pytest

from app.domain.enums import Role
from app.domain.errors import ValidationFailed
from app.services.workshops import WorkshopService
from tests.api_helpers import enrol, problem
from tests.helpers import NOW, make_user


def future(days: int = 7) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def create(client, headers, **extra):
    body = {"title": "Pottery", "starts_at": future(), "seats_total": 1, "waitlist_capacity": 2}
    return client.post("/workshops", json=body | extra, headers=headers)


# ---- choosing it at creation ----


def test_the_default_is_twelve_hours(client, instructor_headers):
    r = create(client, instructor_headers)
    assert r.status_code == 201
    assert r.json()["offer_window_hours"] == 12
    assert client.get(f"/workshops/{r.json()['id']}").json()["offer_window_hours"] == 12


def test_the_instructor_can_choose_a_window(client, instructor_headers):
    r = create(client, instructor_headers, offer_window_hours=6)
    assert r.status_code == 201
    assert r.json()["offer_window_hours"] == 6
    listed = client.get("/workshops").json()["items"]
    assert [w["offer_window_hours"] for w in listed] == [6]


@pytest.mark.parametrize("hours", [1, 24, 6.0])
def test_the_bounds_are_accepted(client, instructor_headers, hours):
    assert create(client, instructor_headers, offer_window_hours=hours).status_code == 201


@pytest.mark.parametrize("bad", [0, -1, 25, 6.5, "6", True, None, [6]])
def test_anything_else_is_a_422(client, instructor_headers, bad):
    problem(create(client, instructor_headers, offer_window_hours=bad), 422, "validation_error")


def test_the_service_refuses_an_out_of_range_window_too(session):
    instructor = make_user(session, Role.instructor)
    service = WorkshopService(session, clock=lambda: NOW)
    for hours in (0, 25):
        with pytest.raises(ValidationFailed):
            service.create(
                _actor(instructor), "T", NOW + timedelta(days=3), 5, 5, offer_window_hours=hours
            )


def _actor(user):
    from app.domain.actor import Actor

    return Actor(user.id, Role(user.role))


def test_changing_the_service_default_never_changes_existing_workshops(
    client, instructor_headers, settings
):
    first = create(client, instructor_headers).json()
    settings.offer_window_hours = 3  # an operator changes the default
    second = create(client, instructor_headers).json()
    assert (first["offer_window_hours"], second["offer_window_hours"]) == (12, 3)
    assert client.get(f"/workshops/{first['id']}").json()["offer_window_hours"] == 12


# ---- fixed afterwards ----


def test_the_window_cannot_be_edited(client, instructor_headers):
    wid = create(client, instructor_headers, offer_window_hours=6).json()["id"]
    r = client.patch(
        f"/workshops/{wid}", json={"offer_window_hours": 24}, headers=instructor_headers
    )
    problem(r, 422, "validation_error")
    assert "offer_window_hours" in r.json()["detail"]
    r = client.patch(
        f"/workshops/{wid}",
        json={"title": "Renamed", "offer_window_hours": 24},
        headers=instructor_headers,
    )
    problem(r, 422, "validation_error")
    after = client.get(f"/workshops/{wid}").json()
    assert (after["offer_window_hours"], after["title"]) == (6, "Pottery")


def test_other_edits_leave_the_window_alone(client, instructor_headers):
    wid = create(client, instructor_headers, offer_window_hours=6).json()["id"]
    r = client.patch(f"/workshops/{wid}", json={"title": "Renamed"}, headers=instructor_headers)
    assert (r.status_code, r.json()["offer_window_hours"]) == (200, 6)


# ---- it drives the promotion deadline ----


@pytest.mark.parametrize("hours", [1, 24])
def test_a_promoted_student_gets_exactly_the_workshops_window(
    client, instructor_headers, student_headers, hours
):
    wid = create(client, instructor_headers, offer_window_hours=hours).json()["id"]
    holder, waiting = student_headers(), student_headers()
    held = enrol(client, wid, holder).json()
    queued = enrol(client, wid, waiting, accept_waitlist=True).json()
    assert queued["status"] == "waitlisted"

    cancelled = client.delete(f"/enrolments/{held['id']}", headers=holder)
    assert cancelled.status_code == 200
    offer = client.get(f"/enrolments/{queued['id']}", headers=waiting).json()
    assert offer["status"] == "offered"
    deadline = datetime.fromisoformat(offer["promotion_deadline"].replace("Z", "+00:00"))
    left = deadline - datetime.now(timezone.utc)
    assert timedelta(hours=hours) - timedelta(minutes=2) < left <= timedelta(hours=hours)
