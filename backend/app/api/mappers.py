"""Service results to API schemas. Pure field copying, no rules."""

from app.api.schemas import EnrolmentOut, WorkshopOut
from app.services.enrolments import EnrolmentView
from app.services.workshops import WorkshopView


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
        created_at=w.created_at,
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
        created_at=e.created_at,
    )
