import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.security import verify_password
from app.data.models import Workshop
from app.data.repositories import (
    EnrolmentRepository,
    IdempotencyRepository,
    UserRepository,
    WorkshopRepository,
)
from app.data.seed import SEED_USERS, seed_users
from app.domain.enums import Role
from tests.helpers import NOW, make_enrolment, make_user, make_workshop


@pytest.fixture
def world(migrated_url, session):
    instructor = make_user(session, Role.instructor)
    workshop = make_workshop(session, instructor, seats=2, waitlist=3)
    students = [make_user(session) for _ in range(4)]
    session.commit()
    return instructor, workshop, students


def test_counts_and_waitlist_order(session, world):
    _, workshop, (a, b, c, d) = world
    enrolments = EnrolmentRepository(session)
    make_enrolment(session, workshop, a, "confirmed")
    make_enrolment(session, workshop, b, "offered")
    third = make_enrolment(session, workshop, c, "waitlisted", seq=5)
    fourth = make_enrolment(session, workshop, d, "waitlisted", seq=9)
    session.commit()

    counts = enrolments.counts(workshop.id)
    assert (counts.confirmed, counts.offered, counts.waitlisted) == (1, 1, 2)
    assert enrolments.waitlist_head(workshop.id).id == third.id
    assert enrolments.waitlist_position(workshop.id, 5) == 1
    assert enrolments.waitlist_position(workshop.id, 9) == 2

    # Position is derived: when the head leaves, the next student moves up with no renumbering.
    third.status = "cancelled"
    session.commit()
    assert enrolments.waitlist_position(workshop.id, 9) == 1
    assert enrolments.waitlist_head(workshop.id).id == fourth.id


def test_active_for_student_ignores_cancelled(session, world):
    _, workshop, (a, *_) = world
    enrolments = EnrolmentRepository(session)
    e = make_enrolment(session, workshop, a, "confirmed")
    session.commit()
    assert enrolments.active_for_student(workshop.id, a.id).id == e.id
    e.status = "cancelled"
    session.commit()
    assert enrolments.active_for_student(workshop.id, a.id) is None


def test_allocate_waitlist_seq_is_gapless(session, world):
    _, workshop, _ = world
    workshops = WorkshopRepository(session)
    locked = workshops.get_for_update(workshop.id)
    assert [workshops.allocate_waitlist_seq(locked) for _ in range(3)] == [1, 2, 3]
    session.commit()
    assert workshops.get(workshop.id).waitlist_seq_counter == 3


def test_expired_offers_found_by_deadline(session, world):
    _, workshop, (a, b, *_) = world
    enrolments = EnrolmentRepository(session)
    late = make_enrolment(session, workshop, a, "offered")
    late.promotion_deadline = NOW - timedelta(minutes=1)
    make_enrolment(session, workshop, b, "offered")  # deadline in the future
    session.commit()
    assert enrolments.expired_offer_ids(NOW) == [(workshop.id, late.id)]


def test_list_published_hides_cancelled_and_paginates(session, world):
    instructor, workshop, _ = world
    workshops = WorkshopRepository(session)
    extra = make_workshop(session, instructor)
    extra.status = "cancelled"
    session.commit()
    rows, total = workshops.list_published(limit=10, offset=0)
    assert [w.id for w in rows] == [workshop.id] and total == 1
    assert workshops.list_published(limit=1, offset=1)[0] == []


def test_idempotency_keys_are_scoped_per_user(session, world):
    _, _, (a, b, *_) = world
    keys = IdempotencyRepository(session)
    keys.add(a.id, "k1", "fp-a", 201, {"id": "enr_a"})
    keys.add(b.id, "k1", "fp-b", 201, {"id": "enr_b"})  # same key string, different user
    session.commit()
    assert keys.get(a.id, "k1").response_body == {"id": "enr_a"}
    assert keys.get(b.id, "k1").response_body == {"id": "enr_b"}
    assert keys.get(a.id, "missing") is None


def test_idempotency_purge_removes_only_old_keys(session, world):
    _, _, (a, *_) = world
    keys = IdempotencyRepository(session)
    now = datetime.now(timezone.utc)  # created_at defaults to the database's real clock
    row = keys.add(a.id, "old", "fp", 201, {})
    keys.add(a.id, "new", "fp", 201, {})
    session.commit()
    row.created_at = now - timedelta(days=3)
    session.commit()
    assert keys.purge_older_than(now - timedelta(days=1)) == 1
    session.commit()
    assert keys.get(a.id, "old") is None and keys.get(a.id, "new") is not None


def test_workshop_row_lock_blocks_a_second_transaction(engine, session, world):
    """FOR UPDATE is a real per-workshop mutex: another transaction cannot lock the same row."""
    _, workshop, _ = world
    holder = WorkshopRepository(session)
    holder.get_for_update(workshop.id)  # lock held until this session ends

    result: dict[str, object] = {}

    def contender() -> None:
        with Session(engine) as other:
            try:
                other.execute(
                    select(Workshop).where(Workshop.id == workshop.id).with_for_update(nowait=True)
                )
                result["locked"] = True
            except DBAPIError:
                result["locked"] = False

    t = threading.Thread(target=contender)
    t.start()
    t.join(timeout=10)
    assert result == {"locked": False}
    session.rollback()


def test_seed_is_idempotent_and_hashes_passwords(session):
    created = seed_users(session, "dev-password-1")
    session.commit()
    assert sorted(created) == sorted(email for email, _, _ in SEED_USERS)
    assert seed_users(session, "dev-password-1") == []

    users = UserRepository(session)
    roles = {email: users.get_by_email(email).role for email, _, _ in SEED_USERS}
    assert roles["admin@gathr.example.com"] == "admin"
    assert roles["instructor@gathr.example.com"] == "instructor"
    stored = users.get_by_email("student1@gathr.example.com").password_hash
    assert stored != "dev-password-1" and verify_password("dev-password-1", stored)
    assert not verify_password("wrong", stored)
