from datetime import datetime, timedelta, timezone

import pytest

from app.domain import authz, errors, rules
from app.domain.actor import Actor
from app.domain.enums import Role, WorkshopStatus
from app.domain.rules import EnrolDecision

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
WINDOW = timedelta(hours=24)
FLOOR = timedelta(hours=2)


def test_offered_enrolment_holds_a_seat():
    assert rules.seats_remaining(10, confirmed=7, offered=2) == 1


def test_waitlist_remaining_never_negative_after_cap_lowered():
    assert rules.waitlist_remaining(waitlist_capacity=3, waitlisted=5) == 0
    assert rules.waitlist_remaining(waitlist_capacity=10, waitlisted=3) == 7


@pytest.mark.parametrize(
    ("seats", "wait", "accept", "expected"),
    [
        (1, 0, False, EnrolDecision.confirm),
        (1, 0, True, EnrolDecision.confirm),
        (0, 5, True, EnrolDecision.waitlist),
        (0, 1, True, EnrolDecision.waitlist),
    ],
)
def test_decide_enrolment_success(seats, wait, accept, expected):
    assert rules.decide_enrolment(seats, wait, accept) == expected


def test_full_without_consent_is_workshop_full():
    with pytest.raises(errors.WorkshopFull):
        rules.decide_enrolment(0, 5, accept_waitlist=False)


def test_full_and_waitlist_full_are_distinct_errors():
    with pytest.raises(errors.WaitlistFull):
        rules.decide_enrolment(0, 0, accept_waitlist=True)


def test_waitlist_disabled_means_waitlist_full():
    # waitlist_capacity 0 gives waitlist_remaining 0
    with pytest.raises(errors.WaitlistFull):
        rules.decide_enrolment(0, rules.waitlist_remaining(0, 0), accept_waitlist=True)


@pytest.mark.parametrize(
    ("status", "starts_in"),
    [
        (WorkshopStatus.cancelled, timedelta(days=3)),
        (WorkshopStatus.published, timedelta(seconds=0)),
        (WorkshopStatus.published, timedelta(hours=-1)),
    ],
)
def test_closed_workshops_reject_enrolment(status, starts_in):
    with pytest.raises(errors.WorkshopClosed):
        rules.ensure_open(status, NOW + starts_in, NOW)


def test_open_workshop_accepts_enrolment():
    rules.ensure_open(WorkshopStatus.published, NOW + timedelta(hours=1), NOW)


@pytest.mark.parametrize(
    ("until_start", "expected"),
    [
        (timedelta(days=21), NOW + WINDOW),  # far away: the full window
        (timedelta(hours=24), NOW + WINDOW),  # exactly the window
        (timedelta(hours=10), NOW + timedelta(hours=10)),  # capped by the start time
        (timedelta(hours=2), NOW + timedelta(hours=2)),  # exactly the floor still gets an offer
        (timedelta(hours=1, minutes=59), None),  # below the floor: no offer
        (timedelta(minutes=-5), None),  # already started
    ],
)
def test_offer_deadline(until_start, expected):
    assert rules.offer_deadline(NOW, NOW + until_start, WINDOW, FLOOR) == expected


def test_offer_deadline_never_passes_workshop_start():
    start = NOW + timedelta(hours=5)
    assert rules.offer_deadline(NOW, start, WINDOW, FLOOR) <= start


STUDENT = Actor("usr_a", Role.student)
OTHER_STUDENT = Actor("usr_b", Role.student)
OWNER = Actor("usr_i", Role.instructor)
OTHER_INSTRUCTOR = Actor("usr_j", Role.instructor)
ADMIN = Actor("usr_z", Role.admin)


def test_require_role():
    authz.require_role(OWNER, Role.instructor)
    with pytest.raises(errors.Forbidden):
        authz.require_role(STUDENT, Role.instructor)


def test_only_owning_instructor_manages_workshop():
    authz.assert_can_manage_workshop(OWNER, "usr_i")
    for actor in (OTHER_INSTRUCTOR, STUDENT, ADMIN):
        with pytest.raises(errors.NotFound):
            authz.assert_can_manage_workshop(actor, "usr_i")


def test_foreign_enrolment_is_not_found_not_forbidden():
    # IDOR: a student pointing at someone else's enrolment id must not learn it exists.
    with pytest.raises(errors.NotFound):
        authz.assert_can_access_enrolment(OTHER_STUDENT, "usr_a", "usr_i", allow_instructor=True)


def test_enrolment_access_rules():
    authz.assert_can_access_enrolment(STUDENT, "usr_a", "usr_i", allow_instructor=False)
    authz.assert_can_access_enrolment(OWNER, "usr_a", "usr_i", allow_instructor=True)
    with pytest.raises(errors.NotFound):
        authz.assert_can_access_enrolment(OWNER, "usr_a", "usr_i", allow_instructor=False)
    with pytest.raises(errors.NotFound):
        authz.assert_can_access_enrolment(OTHER_INSTRUCTOR, "usr_a", "usr_i", allow_instructor=True)


def test_every_domain_error_maps_to_a_contract_problem_type():
    from app.api.errors import PROBLEM_STATUS, ProblemType

    subclasses = [
        c
        for c in vars(errors).values()
        if isinstance(c, type) and issubclass(c, errors.DomainError)
    ]
    assert len(subclasses) > 5
    for cls in subclasses:
        assert ProblemType(cls.code) in PROBLEM_STATUS, cls
    # The three seat conflicts are all 409 and told apart by type.
    codes = {errors.WorkshopFull.code, errors.WaitlistFull.code, errors.AlreadyEnrolled.code}
    assert len(codes) == 3
    assert {PROBLEM_STATUS[ProblemType(c)] for c in codes} == {409}
