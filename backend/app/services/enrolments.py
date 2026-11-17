import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.data.models import Enrolment, Outbox
from app.data.repositories import (
    EnrolmentRepository,
    OutboxRepository,
    UserRepository,
    WorkshopRepository,
)
from app.domain import authz, ids, rules
from app.domain.actor import Actor
from app.domain.enums import EnrolmentStatus, Role, WorkshopStatus
from app.domain.errors import AlreadyEnrolled, NotFound
from app.services.identity import load_current_user

UNSAFE_RACE_WINDOW = 0.05  # seconds, only used when the lock is disabled


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class EnrolmentView:
    enrolment: Enrolment
    waitlist_position: int | None
    seats_remaining: int
    waitlist_remaining: int


class EnrolmentService:
    def __init__(
        self,
        session: Session,
        clock: Callable[[], datetime] = utcnow,
        lock_workshop: bool = True,
    ) -> None:
        self.session = session
        self.clock = clock
        # False only for the concurrency demo (settings refuse it in production).
        self.lock_workshop = lock_workshop
        self.users = UserRepository(session)
        self.workshops = WorkshopRepository(session)
        self.enrolments = EnrolmentRepository(session)
        self.outbox = OutboxRepository(session)

    def enrol(
        self,
        actor: Actor,
        workshop_id: str,
        accept_waitlist: bool,
        request_id: str | None = None,
    ) -> EnrolmentView:
        authz.require_role(actor, Role.student)
        user = load_current_user(self.users, actor)

        # The workshop row lock is the per-workshop mutex. Everything below, up to the single
        # commit, runs while it is held, so the count check and the insert cannot interleave.
        if self.lock_workshop:
            workshop = self.workshops.get_for_update(workshop_id)
        else:
            workshop = self.workshops.get(workshop_id)  # unprotected, demo only
        if workshop is None:
            raise NotFound("Workshop not found.")
        rules.ensure_open(WorkshopStatus(workshop.status), workshop.starts_at, self.clock())

        if self.enrolments.active_for_student(workshop.id, actor.id) is not None:
            raise AlreadyEnrolled("You are already enrolled or waitlisted for this workshop.")

        counts = self.enrolments.counts(workshop.id)
        seats_left = rules.seats_remaining(workshop.seats_total, counts.confirmed, counts.offered)
        waitlist_left = rules.waitlist_remaining(workshop.waitlist_capacity, counts.waitlisted)
        decision = rules.decide_enrolment(seats_left, waitlist_left, accept_waitlist)
        if not self.lock_workshop:
            time.sleep(UNSAFE_RACE_WINDOW)  # widens the check-then-insert gap so the race shows

        if decision == rules.EnrolDecision.confirm:
            enrolment = Enrolment(
                id=ids.new_id(ids.ENROLMENT),
                workshop_id=workshop.id,
                student_id=actor.id,
                status=EnrolmentStatus.confirmed.value,
            )
            seats_left -= 1
            kind = "enrolment_confirmation"
        else:
            enrolment = Enrolment(
                id=ids.new_id(ids.ENROLMENT),
                workshop_id=workshop.id,
                student_id=actor.id,
                status=EnrolmentStatus.waitlisted.value,
                waitlist_seq=self.workshops.allocate_waitlist_seq(workshop),
            )
            waitlist_left -= 1
            kind = "waitlist_joined"
        self.enrolments.add(enrolment)

        position = None
        if enrolment.waitlist_seq is not None:
            position = self.enrolments.waitlist_position(workshop.id, enrolment.waitlist_seq)

        # Same transaction as the enrolment: the email is queued if and only if it is saved.
        self.outbox.add(
            Outbox(
                id=ids.new_id(ids.OUTBOX),
                kind=kind,
                recipient=user.email,
                payload={"workshop_id": workshop.id, "workshop_title": workshop.title},
                enrolment_id=enrolment.id,
                request_id=request_id,
            )
        )
        # Load server-set columns (created_at) before commit. A refresh after commit would open
        # a new transaction and hold a pooled connection until the request ends.
        self.session.refresh(enrolment)
        self.session.commit()  # releases the lock and the connection
        return EnrolmentView(enrolment, position, seats_left, waitlist_left)
