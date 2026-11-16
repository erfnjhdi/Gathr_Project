import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.data.models import Outbox, User, Workshop
from app.domain import ids
from app.domain.enums import Role
from tests.helpers import NOW, make_enrolment, make_user, make_workshop


@pytest.fixture
def world(migrated_url, session):
    instructor = make_user(session, Role.instructor)
    student = make_user(session)
    workshop = make_workshop(session, instructor, seats=2)
    session.commit()
    return instructor, student, workshop


def rejects(session, fn):
    with pytest.raises(IntegrityError):
        fn()
        session.flush()
    session.rollback()


def test_waitlist_capacity_defaults_to_ten(session, world):
    _, _, workshop = world
    assert workshop.waitlist_capacity == 10


@pytest.mark.parametrize("bad", [-1, 21])
def test_waitlist_capacity_range_enforced(session, world, bad):
    instructor, _, _ = world
    rejects(session, lambda: make_workshop(session, instructor, waitlist=bad))


def test_waitlist_capacity_zero_allowed(session, world):
    instructor, _, _ = world
    assert make_workshop(session, instructor, waitlist=0).waitlist_capacity == 0


def test_seats_must_be_positive(session, world):
    instructor, _, _ = world
    rejects(session, lambda: make_workshop(session, instructor, seats=0))


def test_email_unique_and_lowercase(session, world):
    rejects(session, lambda: make_user(session, email="Upper@Example.test"))
    make_user(session, email="a@example.test")
    session.commit()
    rejects(session, lambda: make_user(session, email="a@example.test"))


def test_duplicate_active_enrolment_blocked_but_cancelled_allows_reenrol(session, world):
    _, student, workshop = world
    first = make_enrolment(session, workshop, student, "confirmed")
    session.commit()
    rejects(session, lambda: make_enrolment(session, workshop, student, "confirmed"))

    first.status = "cancelled"
    session.commit()
    make_enrolment(session, workshop, student, "confirmed")
    session.commit()


def test_waitlisted_requires_seq_and_offered_requires_deadline(session, world):
    _, student, workshop = world
    rejects(session, lambda: make_enrolment(session, workshop, student, "waitlisted", seq=None))
    other = make_user(session)
    e = make_enrolment(session, workshop, other, "offered")
    e.promotion_deadline = None
    rejects(session, session.flush)


def test_waitlist_seq_unique_per_workshop(session, world):
    instructor, student, workshop = world
    other = make_user(session)
    make_enrolment(session, workshop, student, "waitlisted", seq=1)
    session.commit()
    rejects(session, lambda: make_enrolment(session, workshop, other, "waitlisted", seq=1))
    # Same number in a different workshop is fine.
    elsewhere = make_workshop(session, instructor)
    make_enrolment(session, elsewhere, other, "waitlisted", seq=1)
    session.commit()


def test_outbox_dead_state_exists_and_unknown_rejected(session, world):
    def row(status: str) -> Outbox:
        return Outbox(
            id=ids.new_id(ids.OUTBOX),
            kind="promotion_offer",
            recipient="a@example.test",
            payload={},
            status=status,
        )

    session.add(row("dead"))
    session.commit()
    rejects(session, lambda: session.add(row("bogus")))


def test_role_and_workshop_status_checks(session, world):
    instructor, _, _ = world
    rejects(
        session,
        lambda: session.add(
            User(
                id=ids.new_id("usr"),
                email="r@example.test",
                name="x",
                password_hash="x",
                role="root",
            )
        ),
    )
    rejects(
        session,
        lambda: session.add(
            Workshop(
                id=ids.new_id("wsp"),
                instructor_id=instructor.id,
                title="x",
                starts_at=NOW,
                seats_total=1,
                status="draft",
            )
        ),
    )


def test_schema_has_expected_tables(session):
    names = set(
        session.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).all()
    )
    assert {"users", "workshops", "enrolments", "outbox", "idempotency_keys"} <= names
    assert session.scalar(select(text("1"))) == 1
