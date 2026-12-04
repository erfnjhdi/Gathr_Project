"""A10: the deadline sweep and the single expire-and-promote path (service level, fake clock)."""

import threading
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.data.models import Enrolment, IdempotencyKey, Outbox
from app.data.repositories import EnrolmentRepository
from app.domain.enums import Role
from app.services.promotion import OfferPolicy, PromotionService
from tests.helpers import NOW, make_enrolment, make_user, make_workshop


def clock_at(moment):
    return lambda: moment


def statuses(session, *enrolments) -> list[str]:
    session.expire_all()
    return [session.get(Enrolment, e.id).status for e in enrolments]


def kinds(session) -> list[str]:
    session.expire_all()
    return sorted(session.scalars(select(Outbox.kind)).all())


def overdue_world(session, seats=1):
    """`late` holds an offer that expired an hour ago; two students wait behind it."""
    instructor = make_user(session, Role.instructor)
    workshop = make_workshop(session, instructor, seats=seats, waitlist=5)
    late = make_enrolment(session, workshop, make_user(session), "offered")
    late.promotion_deadline = NOW - timedelta(hours=1)
    w1 = make_enrolment(session, workshop, make_user(session), "waitlisted", seq=1)
    w2 = make_enrolment(session, workshop, make_user(session), "waitlisted", seq=2)
    session.commit()
    return workshop, late, w1, w2


def test_an_expired_offer_goes_to_the_next_waiting_student(session):
    workshop, late, w1, w2 = overdue_world(session)
    result = PromotionService(session, clock=clock_at(NOW)).sweep_expired_offers()
    assert result.expired == 1
    assert statuses(session, late, w1, w2) == ["expired", "offered", "waitlisted"]

    session.expire_all()
    offer = session.get(Enrolment, w1.id)
    assert offer.promoted_at == NOW
    assert offer.promotion_deadline == NOW + timedelta(hours=12)  # the workshop default
    assert kinds(session) == ["offer_expired", "promotion_offer"]


def test_offers_that_are_not_overdue_are_left_alone(session):
    workshop, late, w1, w2 = overdue_world(session)
    early = NOW - timedelta(hours=2)  # before the deadline
    result = PromotionService(session, clock=clock_at(early)).sweep_expired_offers()
    assert result.expired == 0
    assert statuses(session, late, w1, w2) == ["offered", "waitlisted", "waitlisted"]


def test_sweeping_twice_promotes_only_once(session):
    workshop, late, w1, w2 = overdue_world(session)
    service = PromotionService(session, clock=clock_at(NOW))
    assert service.sweep_expired_offers().expired == 1
    assert service.sweep_expired_offers().expired == 0
    assert statuses(session, late, w1, w2) == ["expired", "offered", "waitlisted"]
    assert kinds(session).count("promotion_offer") == 1


def test_an_expired_seat_with_an_empty_waitlist_returns_to_the_pool(session):
    instructor = make_user(session, Role.instructor)
    workshop = make_workshop(session, instructor, seats=1)
    late = make_enrolment(session, workshop, make_user(session), "offered")
    late.promotion_deadline = NOW - timedelta(minutes=5)
    session.commit()
    PromotionService(session, clock=clock_at(NOW)).sweep_expired_offers()
    assert statuses(session, late) == ["expired"]
    counts = EnrolmentRepository(session).counts(workshop.id)
    assert (counts.confirmed, counts.offered, counts.waitlisted) == (0, 0, 0)


def test_the_expired_student_may_enrol_again(session):
    workshop, late, *_ = overdue_world(session)
    PromotionService(session, clock=clock_at(NOW)).sweep_expired_offers()
    repo = EnrolmentRepository(session)
    assert repo.active_for_student(workshop.id, late.student_id) is None


def test_only_the_freed_seats_are_offered(session):
    """Two seats, one overdue offer: exactly one student is promoted, not two."""
    workshop, late, w1, w2 = overdue_world(session, seats=2)
    other = make_enrolment(session, workshop, make_user(session), "confirmed")
    session.commit()
    PromotionService(session, clock=clock_at(NOW)).sweep_expired_offers()
    assert statuses(session, late, other, w1, w2) == [
        "expired",
        "confirmed",
        "offered",
        "waitlisted",
    ]


def test_too_close_to_the_start_the_seat_stays_free_and_the_instructor_is_told(session):
    workshop, late, w1, w2 = overdue_world(session)
    workshop.starts_at = NOW + timedelta(hours=1)  # under the 2 hour floor
    session.commit()
    PromotionService(session, clock=clock_at(NOW)).sweep_expired_offers()
    assert statuses(session, late, w1, w2) == ["expired", "waitlisted", "waitlisted"]
    assert kinds(session) == ["offer_expired", "seat_unfilled"]


def test_the_offer_window_is_the_workshops_own(session):
    workshop, late, w1, w2 = overdue_world(session)
    workshop.offer_window_hours = 6  # chosen when the workshop was created
    session.commit()
    policy = OfferPolicy(floor=timedelta(minutes=30))
    PromotionService(session, policy=policy, clock=clock_at(NOW)).sweep_expired_offers()
    session.expire_all()
    assert session.get(Enrolment, w1.id).promotion_deadline == NOW + timedelta(hours=6)


# ---- the single path, used by the sweep and by dead-email compensation ----


def test_compensation_can_expire_an_offer_before_its_deadline(session):
    workshop, late, w1, w2 = overdue_world(session)
    late.promotion_deadline = NOW + timedelta(hours=10)  # still valid
    session.commit()
    service = PromotionService(session, clock=clock_at(NOW))
    assert service.expire_offer_and_promote(workshop.id, late.id) is False  # sweep rules: no
    assert service.expire_offer_and_promote(workshop.id, late.id, require_expired=False) is True
    assert statuses(session, late, w1) == ["expired", "offered"]


def test_a_confirmed_enrolment_is_never_expired(session):
    workshop, late, w1, w2 = overdue_world(session)
    late.status = "confirmed"  # the student confirmed just before the sweep looked
    session.commit()
    service = PromotionService(session, clock=clock_at(NOW))
    assert service.expire_offer_and_promote(workshop.id, late.id) is False
    assert statuses(session, late, w1) == ["confirmed", "waitlisted"]


def test_an_enrolment_of_another_workshop_is_ignored(session):
    workshop, late, *_ = overdue_world(session)
    other = make_workshop(session, make_user(session, Role.instructor))
    session.commit()
    service = PromotionService(session, clock=clock_at(NOW))
    assert service.expire_offer_and_promote(other.id, late.id) is False
    assert statuses(session, late) == ["offered"]


# ---- overlapping ticks ----


def test_two_overlapping_sweeps_promote_exactly_one_student(engine, session):
    workshop, late, w1, w2 = overdue_world(session)
    barrier = threading.Barrier(2)
    results: list[int] = []

    def tick():
        with Session(engine) as s:
            barrier.wait()
            results.append(PromotionService(s, clock=clock_at(NOW)).sweep_expired_offers().expired)

    threads = [threading.Thread(target=tick) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(results) == [0, 1]  # one tick did the work, the other found nothing left
    assert statuses(session, late, w1, w2) == ["expired", "offered", "waitlisted"]
    assert kinds(session).count("promotion_offer") == 1
    assert kinds(session).count("offer_expired") == 1


# ---- housekeeping ----


def test_the_sweep_purges_old_idempotency_keys(session):
    user = make_user(session)
    session.add_all(
        [
            IdempotencyKey(
                user_id=user.id,
                key="old",
                fingerprint="f",
                response_status=201,
                response_body={},
                created_at=NOW - timedelta(days=3),
            ),
            IdempotencyKey(
                user_id=user.id,
                key="fresh",
                fingerprint="f",
                response_status=201,
                response_body={},
                created_at=NOW - timedelta(hours=1),
            ),
        ]
    )
    session.commit()
    result = PromotionService(session, clock=clock_at(NOW)).sweep_expired_offers()
    assert result.purged_keys == 1
    session.expire_all()
    assert session.scalars(select(IdempotencyKey.key)).all() == ["fresh"]


def test_one_failing_offer_does_not_stop_the_others(session, monkeypatch):
    first = overdue_world(session)
    second = overdue_world(session)
    service = PromotionService(session, clock=clock_at(NOW))
    real = service.expire_offer_and_promote
    calls = []

    def flaky(workshop_id, enrolment_id, **kw):
        calls.append(enrolment_id)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return real(workshop_id, enrolment_id, **kw)

    monkeypatch.setattr(service, "expire_offer_and_promote", flaky)
    result = service.sweep_expired_offers()
    assert result.expired == 1 and len(calls) == 2
    # one workshop was processed, the failed one is retried by the next tick
    done = [statuses(session, world[1])[0] for world in (first, second)]
    assert sorted(done) == ["expired", "offered"]
    assert service.sweep_expired_offers().expired == 1
