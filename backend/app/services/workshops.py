from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.data.models import Outbox, Workshop
from app.data.repositories import (
    EnrolmentRepository,
    OutboxRepository,
    SeatCounts,
    UserRepository,
    WorkshopRepository,
)
from app.domain import authz, ids, rules
from app.domain.actor import Actor
from app.domain.enums import EnrolmentStatus, Role, WorkshopSort, WorkshopStatus
from app.domain.errors import NotFound, ValidationFailed, WorkshopClosed
from app.services.identity import load_current_user


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class WorkshopView:
    """A workshop plus the derived counts. Only counts leave the service, never student ids."""

    workshop: Workshop
    seats_remaining: int
    waitlist_remaining: int


@dataclass(frozen=True)
class RosterRow:
    """Plain values, so nothing touches the session after the transaction ends."""

    enrolment_id: str
    student_id: str
    student_name: str
    status: str
    waitlist_position: int | None
    created_at: datetime


@dataclass(frozen=True)
class RosterView:
    workshop_id: str
    rows: list[RosterRow]


def make_view(workshop: Workshop, counts: SeatCounts) -> WorkshopView:
    return WorkshopView(
        workshop=workshop,
        seats_remaining=rules.seats_remaining(
            workshop.seats_total, counts.confirmed, counts.offered
        ),
        waitlist_remaining=rules.waitlist_remaining(workshop.waitlist_capacity, counts.waitlisted),
    )


class WorkshopService:
    def __init__(
        self,
        session: Session,
        clock: Callable[[], datetime] = utcnow,
        default_offer_window_hours: int = 12,
    ) -> None:
        self.session = session
        self.clock = clock
        self.default_offer_window_hours = default_offer_window_hours
        self.users = UserRepository(session)
        self.workshops = WorkshopRepository(session)
        self.enrolments = EnrolmentRepository(session)
        self.outbox = OutboxRepository(session)

    def create(
        self,
        actor: Actor,
        title: str,
        starts_at: datetime,
        seats_total: int,
        waitlist_capacity: int,
        offer_window_hours: int | None = None,
    ) -> WorkshopView:
        """Needs an active subscription. The offer window is chosen here and never changes."""
        authz.require_role(actor, Role.instructor)
        user = load_current_user(self.users, actor)  # role and account must still be valid
        rules.ensure_subscription_active(user.subscription_active_until, self.clock())
        if offer_window_hours is None:
            offer_window_hours = self.default_offer_window_hours
        rules.ensure_offer_window(offer_window_hours)
        rules.ensure_future_start(starts_at, self.clock())
        title = title.strip()
        if not title:
            raise ValidationFailed("title must not be blank.")

        workshop = self.workshops.add(
            Workshop(
                id=ids.new_id(ids.WORKSHOP),
                instructor_id=actor.id,  # always the caller, never taken from the request body
                title=title,
                starts_at=starts_at,
                seats_total=seats_total,
                waitlist_capacity=waitlist_capacity,
                offer_window_hours=offer_window_hours,
            )
        )
        self.session.refresh(workshop)  # before commit: no connection held after the commit
        self.session.commit()
        return make_view(workshop, SeatCounts())

    def update(
        self,
        actor: Actor,
        workshop_id: str,
        title: str | None,
        waitlist_capacity: int | None,
    ) -> WorkshopView:
        """Owning instructor with an active subscription. Lowering the waitlist capacity never
        evicts anyone. The offer window cannot be edited."""
        workshop = self._lock_owned(actor, workshop_id, require_subscription=True)
        if workshop.status != WorkshopStatus.published.value:
            raise WorkshopClosed("A cancelled workshop cannot be edited.")
        if title is not None:
            title = title.strip()
            if not title:
                raise ValidationFailed("title must not be blank.")
            workshop.title = title
        if waitlist_capacity is not None:
            workshop.waitlist_capacity = waitlist_capacity
        self.session.flush()
        view = make_view(workshop, self.enrolments.counts(workshop.id))
        self.session.commit()
        return view

    def cancel(self, actor: Actor, workshop_id: str, request_id: str | None = None) -> WorkshopView:
        """Cancel the workshop and every active enrolment, queueing one email per student.

        Repeating the call on a cancelled workshop changes nothing.
        """
        workshop = self._lock_owned(actor, workshop_id)
        if workshop.status != WorkshopStatus.cancelled.value:
            workshop.status = WorkshopStatus.cancelled.value
            for enrolment, student in self.enrolments.active_with_students(workshop.id):
                enrolment.status = EnrolmentStatus.cancelled.value
                enrolment.promotion_deadline = None
                self.outbox.add(
                    Outbox(
                        id=ids.new_id(ids.OUTBOX),
                        kind="workshop_cancelled",
                        recipient=student.email,
                        payload={"workshop_id": workshop.id, "workshop_title": workshop.title},
                        enrolment_id=enrolment.id,
                        request_id=request_id,
                    )
                )
            self.session.flush()
        view = make_view(workshop, self.enrolments.counts(workshop.id))
        self.session.commit()
        return view

    def roster(self, actor: Actor, workshop_id: str) -> RosterView:
        """Owning instructor only: confirmed and offered students, then the waitlist in order."""
        authz.require_role(actor, Role.instructor)
        load_current_user(self.users, actor)
        workshop = self.workshops.get(workshop_id)
        if workshop is None:
            raise NotFound("Workshop not found.")
        authz.assert_can_manage_workshop(actor, workshop.instructor_id)
        rows = self.enrolments.active_with_students(workshop.id)
        waiting = EnrolmentStatus.waitlisted.value
        holders = [(None, r) for r in rows if r[0].status != waiting]
        queue = sorted((r for r in rows if r[0].status == waiting), key=lambda r: r[0].waitlist_seq)
        ordered = holders + list(enumerate(queue, start=1))
        entries = [
            RosterRow(
                enrolment_id=e.id,
                student_id=u.id,
                student_name=u.name,
                status=e.status,
                waitlist_position=position,
                created_at=e.created_at,
            )
            for position, (e, u) in ordered
        ]
        workshop_id = workshop.id
        self.session.rollback()  # read only: release the connection
        return RosterView(workshop_id, entries)

    def _lock_owned(
        self, actor: Actor, workshop_id: str, *, require_subscription: bool = False
    ) -> Workshop:
        """Role check, identity re-check, then the workshop row lock and the ownership check.

        Cancelling stays possible without a subscription, so a lapse never strands students.
        """
        authz.require_role(actor, Role.instructor)
        user = load_current_user(self.users, actor)
        workshop = self.workshops.get_for_update(workshop_id)
        if workshop is None:
            raise NotFound("Workshop not found.")
        authz.assert_can_manage_workshop(actor, workshop.instructor_id)  # foreign id: 404
        if require_subscription:
            rules.ensure_subscription_active(user.subscription_active_until, self.clock())
        return workshop

    def get(self, workshop_id: str) -> WorkshopView:
        workshop = self.workshops.get(workshop_id)
        if workshop is None:
            raise NotFound("Workshop not found.")
        return make_view(workshop, self.enrolments.counts(workshop_id))

    def list_published(
        self,
        limit: int,
        offset: int,
        sort: WorkshopSort = WorkshopSort.starts_at,
        instructor_id: str | None = None,
    ) -> tuple[list[WorkshopView], int]:
        rows, total = self.workshops.list_published(limit, offset, sort, instructor_id)
        counts = self.enrolments.counts_many([w.id for w in rows])
        return [make_view(w, counts[w.id]) for w in rows], total
