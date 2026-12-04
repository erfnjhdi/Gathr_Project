"""Waitlist promotion. One code path turns a free seat into an offer, whoever freed it.

Freed by: a cancelled enrolment (EnrolmentService), or an offer that expired (the sweep,
and later the dead-email compensation). Every function here assumes the caller holds the
workshop row lock.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.data.models import Enrolment, Outbox, Workshop
from app.data.repositories import (
    EnrolmentRepository,
    IdempotencyRepository,
    OutboxRepository,
    UserRepository,
    WorkshopRepository,
)
from app.domain import ids, rules
from app.domain.enums import EnrolmentStatus, WorkshopStatus

log = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class OfferPolicy:
    """The shortest useful offer. The confirmation window itself is per workshop."""

    floor: timedelta = timedelta(minutes=120)


class Promoter:
    def __init__(self, session: Session, policy: OfferPolicy) -> None:
        self.session = session
        self.policy = policy
        self.users = UserRepository(session)
        self.enrolments = EnrolmentRepository(session)
        self.outbox = OutboxRepository(session)

    def fill_free_seats(
        self, workshop: Workshop, now: datetime, request_id: str | None = None
    ) -> list[Enrolment]:
        """Offer each free seat to the longest-waiting student. Caller holds the lock.

        The change that freed the seat must already be flushed. Empty waitlist: the seat
        returns to the pool. Too close to the start: no offer, the instructor is told.
        """
        offered: list[Enrolment] = []
        if workshop.status != WorkshopStatus.published.value:
            return offered
        counts = self.enrolments.counts(workshop.id)
        seats_left = rules.seats_remaining(workshop.seats_total, counts.confirmed, counts.offered)
        while seats_left > 0:
            head = self.enrolments.waitlist_head(workshop.id)
            if head is None:
                break
            deadline = rules.offer_deadline(
                now,
                workshop.starts_at,
                timedelta(hours=workshop.offer_window_hours),  # chosen at creation
                self.policy.floor,
            )
            if deadline is None:
                self._tell_instructor(workshop, request_id)
                break
            student = self.users.get(head.student_id)
            assert student is not None  # foreign key guarantees it
            head.status = EnrolmentStatus.offered.value
            head.promoted_at = now
            head.promotion_deadline = deadline
            self.session.flush()
            self.outbox.add(
                Outbox(
                    id=ids.new_id(ids.OUTBOX),
                    kind="promotion_offer",
                    recipient=student.email,
                    payload={
                        "workshop_id": workshop.id,
                        "workshop_title": workshop.title,
                        "deadline": deadline.isoformat(),
                    },
                    enrolment_id=head.id,
                    request_id=request_id,
                )
            )
            offered.append(head)
            seats_left -= 1
        return offered

    def _tell_instructor(self, workshop: Workshop, request_id: str | None) -> None:
        instructor = self.users.get(workshop.instructor_id)
        if instructor is None:
            return
        self.outbox.add(
            Outbox(
                id=ids.new_id(ids.OUTBOX),
                kind="seat_unfilled",
                recipient=instructor.email,
                payload={
                    "workshop_id": workshop.id,
                    "workshop_title": workshop.title,
                    "reason": "too close to the start to offer the seat to the waitlist",
                },
                request_id=request_id,
            )
        )


@dataclass(frozen=True)
class SweepResult:
    expired: int
    purged_keys: int


class PromotionService:
    """The deadline sweep and the single expire-and-promote path."""

    def __init__(
        self,
        session: Session,
        policy: OfferPolicy | None = None,
        clock: Callable[[], datetime] = utcnow,
        idempotency_ttl: timedelta = timedelta(hours=24),
    ) -> None:
        self.session = session
        self.clock = clock
        self.idempotency_ttl = idempotency_ttl
        self.users = UserRepository(session)
        self.workshops = WorkshopRepository(session)
        self.enrolments = EnrolmentRepository(session)
        self.outbox = OutboxRepository(session)
        self.keys = IdempotencyRepository(session)
        self.promoter = Promoter(session, policy or OfferPolicy())

    def expire_offer_and_promote(
        self,
        workshop_id: str,
        enrolment_id: str,
        *,
        require_expired: bool = True,
        notify_student: bool = True,
        request_id: str | None = None,
    ) -> bool:
        """Expire one offer and offer the seat to the next waiting student.

        Used by the sweep (require_expired=True) and by the dead-email compensation
        (require_expired=False, notify_student=False: the student never saw the offer). The
        state is re-checked under the workshop lock, so two overlapping callers can never
        promote twice. Returns True if it changed anything.
        """
        workshop = self.workshops.get_for_update(workshop_id)
        enrolment = self.enrolments.get(enrolment_id)
        if workshop is None or enrolment is None or enrolment.workshop_id != workshop_id:
            self.session.rollback()
            return False
        self.session.refresh(enrolment)  # re-read under the lock
        now = self.clock()
        still_offered = enrolment.status == EnrolmentStatus.offered.value
        past_deadline = (
            enrolment.promotion_deadline is not None and enrolment.promotion_deadline <= now
        )
        if not still_offered or (require_expired and not past_deadline):
            self.session.rollback()
            return False

        enrolment.status = EnrolmentStatus.expired.value
        self.session.flush()
        if notify_student:
            student = self.users.get(enrolment.student_id)
            assert student is not None  # foreign key guarantees it
            self.outbox.add(
                Outbox(
                    id=ids.new_id(ids.OUTBOX),
                    kind="offer_expired",
                    recipient=student.email,
                    payload={"workshop_id": workshop.id, "workshop_title": workshop.title},
                    enrolment_id=enrolment.id,
                    request_id=request_id,
                )
            )
        self.promoter.fill_free_seats(workshop, now, request_id)
        self.session.commit()
        return True

    def sweep_expired_offers(self) -> SweepResult:
        """One tick: expire every overdue offer (each in its own transaction), purge old keys."""
        now = self.clock()
        pairs = self.enrolments.expired_offer_ids(now)
        self.session.rollback()  # end the read transaction before taking locks
        expired = 0
        for workshop_id, enrolment_id in pairs:
            try:
                if self.expire_offer_and_promote(workshop_id, enrolment_id):
                    expired += 1
            except Exception:
                self.session.rollback()
                log.exception("sweep failed for enrolment %s", enrolment_id)
        purged = self.keys.purge_older_than(now - self.idempotency_ttl)
        self.session.commit()
        return SweepResult(expired=expired, purged_keys=purged)
