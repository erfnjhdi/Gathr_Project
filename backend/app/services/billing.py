"""Instructor subscriptions. Billing is only recorded here: an admin sets the end date.

Nothing in this service moves money. A payment provider would call set_active_until after a
successful charge, in place of the admin.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.data.repositories import UserRepository
from app.domain import authz, rules
from app.domain.actor import Actor
from app.domain.enums import Role
from app.domain.errors import NotFound
from app.services.identity import load_current_user


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class SubscriptionView:
    instructor_id: str
    active_until: datetime | None
    active: bool


class BillingService:
    def __init__(self, session: Session, clock: Callable[[], datetime] = utcnow) -> None:
        self.session = session
        self.clock = clock
        self.users = UserRepository(session)

    def status(self, actor: Actor) -> SubscriptionView:
        """The calling instructor's own subscription."""
        authz.require_role(actor, Role.instructor)
        user = load_current_user(self.users, actor)
        view = SubscriptionView(
            user.id,
            user.subscription_active_until,
            rules.subscription_is_active(user.subscription_active_until, self.clock()),
        )
        self.session.rollback()  # read only: release the connection
        return view

    def set_active_until(
        self, actor: Actor, instructor_id: str, active_until: datetime
    ) -> SubscriptionView:
        """Admin only. Sets the end date (repeating the same call changes nothing)."""
        authz.require_role(actor, Role.admin)
        load_current_user(self.users, actor)
        now = self.clock()
        active_until = rules.clamp_subscription_end(active_until)
        instructor = self.users.get(instructor_id)
        if instructor is None or instructor.role != Role.instructor.value:
            raise NotFound("Instructor not found.")
        instructor.subscription_active_until = active_until
        self.session.flush()
        view = SubscriptionView(
            instructor.id, active_until, rules.subscription_is_active(active_until, now)
        )
        self.session.commit()
        return view
