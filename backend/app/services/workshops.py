from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.data.models import Workshop
from app.data.repositories import (
    EnrolmentRepository,
    SeatCounts,
    UserRepository,
    WorkshopRepository,
)
from app.domain import authz, ids, rules
from app.domain.actor import Actor
from app.domain.enums import Role, WorkshopSort
from app.domain.errors import NotFound, ValidationFailed
from app.services.identity import load_current_user


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class WorkshopView:
    """A workshop plus the derived counts. Only counts leave the service, never student ids."""

    workshop: Workshop
    seats_remaining: int
    waitlist_remaining: int


def make_view(workshop: Workshop, counts: SeatCounts) -> WorkshopView:
    return WorkshopView(
        workshop=workshop,
        seats_remaining=rules.seats_remaining(
            workshop.seats_total, counts.confirmed, counts.offered
        ),
        waitlist_remaining=rules.waitlist_remaining(workshop.waitlist_capacity, counts.waitlisted),
    )


class WorkshopService:
    def __init__(self, session: Session, clock: Callable[[], datetime] = utcnow) -> None:
        self.session = session
        self.clock = clock
        self.users = UserRepository(session)
        self.workshops = WorkshopRepository(session)
        self.enrolments = EnrolmentRepository(session)

    def create(
        self,
        actor: Actor,
        title: str,
        starts_at: datetime,
        seats_total: int,
        waitlist_capacity: int,
    ) -> WorkshopView:
        authz.require_role(actor, Role.instructor)
        load_current_user(self.users, actor)  # role and account must still be valid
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
            )
        )
        self.session.refresh(workshop)  # before commit: no connection held after the commit
        self.session.commit()
        return make_view(workshop, SeatCounts())

    def get(self, workshop_id: str) -> WorkshopView:
        workshop = self.workshops.get(workshop_id)
        if workshop is None:
            raise NotFound("Workshop not found.")
        return make_view(workshop, self.enrolments.counts(workshop_id))

    def list_published(
        self, limit: int, offset: int, sort: WorkshopSort = WorkshopSort.starts_at
    ) -> tuple[list[WorkshopView], int]:
        rows, total = self.workshops.list_published(limit, offset, sort)
        counts = self.enrolments.counts_many([w.id for w in rows])
        return [make_view(w, counts[w.id]) for w in rows], total
