import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.data.models import Enrolment, Outbox, Workshop
from app.data.repositories import (
    EnrolmentRepository,
    OutboxRepository,
    UserRepository,
    WorkshopRepository,
)
from app.domain import authz, ids, rules
from app.domain.actor import Actor
from app.domain.enums import EnrolmentStatus, Role, WorkshopStatus
from app.domain.errors import AlreadyEnrolled, NotFound, OfferNotAvailable, WorkshopClosed
from app.services.idempotency import IdempotencyGuard, Replay, fingerprint
from app.services.identity import load_current_user
from app.services.promotion import OfferPolicy, Promoter

UNSAFE_RACE_WINDOW = 0.05  # seconds, only used when the lock is disabled


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class EnrolmentView:
    enrolment: Enrolment
    waitlist_position: int | None
    seats_remaining: int
    waitlist_remaining: int

    @property
    def offer_deadline(self) -> datetime | None:
        """Shown only while the enrolment is offered, never a leftover value."""
        e = self.enrolment
        return e.promotion_deadline if e.status == EnrolmentStatus.offered.value else None

    def to_record(self) -> dict[str, Any]:
        """The JSON body stored for idempotent replay (same fields as the API response)."""
        e = self.enrolment
        deadline = self.offer_deadline
        return {
            "id": e.id,
            "workshop_id": e.workshop_id,
            "status": e.status,
            "waitlist_position": self.waitlist_position,
            "waitlist_remaining": self.waitlist_remaining,
            "seats_remaining": self.seats_remaining,
            "promotion_deadline": deadline.isoformat() if deadline else None,
            "created_at": e.created_at.isoformat(),
        }


class EnrolmentService:
    def __init__(
        self,
        session: Session,
        clock: Callable[[], datetime] = utcnow,
        lock_workshop: bool = True,
        policy: OfferPolicy | None = None,
    ) -> None:
        self.session = session
        self.clock = clock
        # False only for the concurrency demo (settings refuse it in production).
        self.lock_workshop = lock_workshop
        self.users = UserRepository(session)
        self.workshops = WorkshopRepository(session)
        self.enrolments = EnrolmentRepository(session)
        self.outbox = OutboxRepository(session)
        self.idempotency = IdempotencyGuard(session)
        self.promoter = Promoter(session, policy or OfferPolicy())

    # ---- enrol ----

    def enrol(
        self,
        actor: Actor,
        workshop_id: str,
        accept_waitlist: bool,
        request_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> EnrolmentView | Replay:
        authz.require_role(actor, Role.student)
        user = load_current_user(self.users, actor)
        fp = fingerprint(op="enrol", workshop_id=workshop_id, accept_waitlist=accept_waitlist)

        # The workshop row lock is the per-workshop mutex. Everything below, up to the single
        # commit, runs while it is held, so the count check and the insert cannot interleave.
        if self.lock_workshop:
            workshop = self.workshops.get_for_update(workshop_id)
        else:
            workshop = self.workshops.get(workshop_id)  # unprotected, demo only

        # Checked under the lock: an identical retry that queued behind the first request
        # finds its stored result here and replays it instead of failing as a duplicate.
        if idempotency_key:
            replay = self.idempotency.find(actor.id, idempotency_key, fp)
            if replay is not None:
                self.session.rollback()  # releases the lock and the connection
                return replay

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
        self._queue(kind, user.email, workshop, enrolment, request_id)
        # Load server-set columns (created_at) before commit. A refresh after commit would open
        # a new transaction and hold a pooled connection until the request ends.
        self.session.refresh(enrolment)
        view = EnrolmentView(enrolment, position, seats_left, waitlist_left)
        if idempotency_key:
            lost_race = self.idempotency.save(actor.id, idempotency_key, fp, 201, view.to_record())
            if lost_race is not None:
                return lost_race
        self.session.commit()  # releases the lock and the connection
        return view

    # ---- cancel ----

    def cancel(
        self, actor: Actor, enrolment_id: str, request_id: str | None = None
    ) -> EnrolmentView:
        """Cancel an enrolment (its student, or the instructor who owns the workshop).

        A freed confirmed or offered seat goes to the head of the waitlist in the same
        transaction. Cancelling twice is harmless: the second call changes nothing.
        """
        authz.require_role(actor, Role.student, Role.instructor)
        load_current_user(self.users, actor)
        workshop, enrolment = self._lock_enrolment(enrolment_id)
        authz.assert_can_access_enrolment(
            actor, enrolment.student_id, workshop.instructor_id, allow_instructor=True
        )
        now = self.clock()

        terminal = (EnrolmentStatus.cancelled.value, EnrolmentStatus.expired.value)
        if enrolment.status not in terminal:
            if workshop.starts_at <= now:
                raise WorkshopClosed("The workshop has already started.")
            frees_seat = enrolment.status in (
                EnrolmentStatus.confirmed.value,
                EnrolmentStatus.offered.value,
            )
            enrolment.status = EnrolmentStatus.cancelled.value
            enrolment.promotion_deadline = None
            self.session.flush()
            student = self.users.get(enrolment.student_id)
            assert student is not None  # foreign key guarantees it
            self._queue("cancellation_receipt", student.email, workshop, enrolment, request_id)
            if frees_seat:
                self.promoter.fill_free_seats(workshop, now, request_id)

        view = self._view(workshop, enrolment)
        self.session.refresh(enrolment)
        self.session.commit()
        return view

    # ---- confirm an offer ----

    def confirm(
        self,
        actor: Actor,
        enrolment_id: str,
        request_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> EnrolmentView | Replay:
        authz.require_role(actor, Role.student)
        user = load_current_user(self.users, actor)
        workshop, enrolment = self._lock_enrolment(enrolment_id)
        authz.assert_can_access_enrolment(
            actor, enrolment.student_id, workshop.instructor_id, allow_instructor=False
        )
        fp = fingerprint(op="confirm", enrolment_id=enrolment_id)
        if idempotency_key:
            replay = self.idempotency.find(actor.id, idempotency_key, fp)
            if replay is not None:
                self.session.rollback()
                return replay

        now = self.clock()
        if enrolment.status != EnrolmentStatus.offered.value:
            raise OfferNotAvailable("This enrolment has no seat offer to confirm.")
        if enrolment.promotion_deadline is None or enrolment.promotion_deadline <= now:
            raise OfferNotAvailable("The offer has expired.")

        enrolment.status = EnrolmentStatus.confirmed.value
        enrolment.promotion_deadline = None
        self.session.flush()
        self._queue("enrolment_confirmation", user.email, workshop, enrolment, request_id)
        self.session.refresh(enrolment)
        view = self._view(workshop, enrolment)
        if idempotency_key:
            lost_race = self.idempotency.save(actor.id, idempotency_key, fp, 201, view.to_record())
            if lost_race is not None:
                return lost_race
        self.session.commit()
        return view

    # ---- read ----

    def get(self, actor: Actor, enrolment_id: str) -> EnrolmentView:
        """One of the caller's own enrolments. Someone else's id is 404, same as an unknown id."""
        authz.require_role(actor, Role.student)
        load_current_user(self.users, actor)
        enrolment = self.enrolments.get(enrolment_id)
        workshop = self.workshops.get(enrolment.workshop_id) if enrolment else None
        if enrolment is None or workshop is None:
            raise NotFound("Enrolment not found.")
        authz.assert_can_access_enrolment(
            actor, enrolment.student_id, workshop.instructor_id, allow_instructor=False
        )
        return self._view(workshop, enrolment)

    def list_mine(self, actor: Actor, workshop_id: str | None = None) -> list[EnrolmentView]:
        """The caller's own enrolments, oldest first. The query itself is scoped to the caller."""
        authz.require_role(actor, Role.student)
        load_current_user(self.users, actor)
        views = []
        for enrolment in self.enrolments.list_for_student(actor.id, workshop_id):
            workshop = self.workshops.get(enrolment.workshop_id)
            assert workshop is not None  # foreign key guarantees it
            views.append(self._view(workshop, enrolment))
        return views

    # ---- helpers ----

    def _lock_enrolment(self, enrolment_id: str) -> tuple[Workshop, Enrolment]:
        """Lock the enrolment's workshop, then re-read the enrolment under that lock.

        Unknown id: 404. The caller checks ownership next and a foreign id is also 404.
        """
        enrolment = self.enrolments.get(enrolment_id)
        if enrolment is None:
            raise NotFound("Enrolment not found.")
        workshop = self.workshops.get_for_update(enrolment.workshop_id)
        if workshop is None:
            raise NotFound("Enrolment not found.")
        self.session.refresh(enrolment)
        return workshop, enrolment

    def _view(self, workshop: Workshop, enrolment: Enrolment) -> EnrolmentView:
        counts = self.enrolments.counts(workshop.id)
        position = None
        if enrolment.status == EnrolmentStatus.waitlisted.value and enrolment.waitlist_seq:
            position = self.enrolments.waitlist_position(workshop.id, enrolment.waitlist_seq)
        return EnrolmentView(
            enrolment,
            position,
            rules.seats_remaining(workshop.seats_total, counts.confirmed, counts.offered),
            rules.waitlist_remaining(workshop.waitlist_capacity, counts.waitlisted),
        )

    def _queue(
        self,
        kind: str,
        recipient: str,
        workshop: Workshop,
        enrolment: Enrolment,
        request_id: str | None,
    ) -> None:
        self.outbox.add(
            Outbox(
                id=ids.new_id(ids.OUTBOX),
                kind=kind,
                recipient=recipient,
                payload={"workshop_id": workshop.id, "workshop_title": workshop.title},
                enrolment_id=enrolment.id,
                request_id=request_id,
            )
        )
