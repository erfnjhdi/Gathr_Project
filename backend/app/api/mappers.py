"""Service results to API schemas. Pure field copying, no rules."""

from app.api.schemas import (
    DeadOutboxItem,
    DeadOutboxList,
    EnrolmentOut,
    Roster,
    RosterEntry,
    SubscriptionOut,
    WorkshopOut,
)
from app.data.models import Outbox
from app.services.billing import SubscriptionView
from app.services.enrolments import EnrolmentView
from app.services.workshops import RosterView, WorkshopView


def to_dead_outbox(rows: list[Outbox]) -> DeadOutboxList:
    return DeadOutboxList(
        items=[
            DeadOutboxItem(
                id=r.id,
                kind=r.kind,
                recipient=r.recipient,
                attempts=r.attempts,
                last_error=r.last_error,
                created_at=r.created_at,
            )
            for r in rows
        ]
    )


def to_roster(view: RosterView) -> Roster:
    return Roster(
        workshop_id=view.workshop_id,
        items=[
            RosterEntry(
                enrolment_id=r.enrolment_id,
                student_id=r.student_id,
                student_name=r.student_name,
                status=r.status,
                waitlist_position=r.waitlist_position,
                created_at=r.created_at,
            )
            for r in view.rows
        ],
    )


def to_workshop_out(view: WorkshopView) -> WorkshopOut:
    w = view.workshop
    return WorkshopOut(
        id=w.id,
        instructor_id=w.instructor_id,
        title=w.title,
        starts_at=w.starts_at,
        status=w.status,
        seats_total=w.seats_total,
        seats_remaining=view.seats_remaining,
        waitlist_capacity=w.waitlist_capacity,
        waitlist_remaining=view.waitlist_remaining,
        offer_window_hours=w.offer_window_hours,
        created_at=w.created_at,
    )


def to_subscription_out(view: SubscriptionView) -> SubscriptionOut:
    return SubscriptionOut(
        instructor_id=view.instructor_id, active_until=view.active_until, active=view.active
    )


def to_enrolment_out(view: EnrolmentView) -> EnrolmentOut:
    e = view.enrolment
    return EnrolmentOut(
        id=e.id,
        workshop_id=e.workshop_id,
        status=e.status,
        waitlist_position=view.waitlist_position,
        waitlist_remaining=view.waitlist_remaining,
        seats_remaining=view.seats_remaining,
        promotion_deadline=view.offer_deadline,
        created_at=e.created_at,
    )
