"""Pure business rules. No I/O, no framework imports. Callers hold the workshop lock."""

from datetime import datetime, timedelta, timezone
from enum import Enum

from app.domain.enums import WorkshopStatus
from app.domain.errors import (
    Forbidden,
    ValidationFailed,
    WaitlistFull,
    WorkshopClosed,
    WorkshopFull,
)


class EnrolDecision(str, Enum):
    confirm = "confirm"
    waitlist = "waitlist"


def seats_remaining(seats_total: int, confirmed: int, offered: int) -> int:
    """An offered enrolment holds its seat, so it counts against capacity."""
    return seats_total - confirmed - offered


def waitlist_remaining(waitlist_capacity: int, waitlisted: int) -> int:
    """Clamped at 0: capacity can be lowered below the current count without evicting anyone."""
    return max(0, waitlist_capacity - waitlisted)


MAX_START_HORIZON = timedelta(days=366 * 3)


def ensure_future_start(starts_at: datetime, now: datetime) -> None:
    """A new workshop starts in the future (within 3 years) and its time carries a timezone."""
    if starts_at.tzinfo is None or starts_at.utcoffset() is None:
        raise ValidationFailed(
            "starts_at must include a timezone, for example 2026-12-01T18:00:00Z."
        )
    if starts_at <= now:
        raise ValidationFailed("starts_at must be in the future.")
    if starts_at - now > MAX_START_HORIZON:
        raise ValidationFailed("starts_at is more than 3 years away.")


MIN_OFFER_WINDOW_HOURS = 1
MAX_OFFER_WINDOW_HOURS = 24


def ensure_offer_window(hours: int) -> None:
    if not MIN_OFFER_WINDOW_HOURS <= hours <= MAX_OFFER_WINDOW_HOURS:
        raise ValidationFailed(
            f"offer_window_hours must be between {MIN_OFFER_WINDOW_HOURS} and "
            f"{MAX_OFFER_WINDOW_HOURS}."
        )


def subscription_is_active(active_until: datetime | None, now: datetime) -> bool:
    return active_until is not None and active_until > now


def ensure_subscription_active(active_until: datetime | None, now: datetime) -> None:
    """Creating and editing workshops needs a current subscription."""
    if not subscription_is_active(active_until, now):
        raise Forbidden("Your subscription is not active. Ask an admin to renew it.")


SUBSCRIPTION_EARLIEST = datetime(2000, 1, 1, tzinfo=timezone.utc)
SUBSCRIPTION_LATEST = datetime(2100, 1, 1, tzinfo=timezone.utc)


def clamp_subscription_end(active_until: datetime) -> datetime:
    """The end date an admin sets, as UTC. A timezone is required.

    Capped to the years 2000 to 2100, so an extreme value is stored as the nearest limit
    instead of overflowing. A past time is fine: it ends the subscription.
    """
    if active_until.tzinfo is None or active_until.utcoffset() is None:
        raise ValidationFailed(
            "active_until must include a timezone, for example 2027-01-01T00:00:00Z."
        )
    if active_until < SUBSCRIPTION_EARLIEST:  # compared without converting, so no overflow
        return SUBSCRIPTION_EARLIEST
    if active_until > SUBSCRIPTION_LATEST:
        return SUBSCRIPTION_LATEST
    return active_until.astimezone(timezone.utc)


def ensure_open(status: WorkshopStatus, starts_at: datetime, now: datetime) -> None:
    if status != WorkshopStatus.published or starts_at <= now:
        raise WorkshopClosed("Workshop is cancelled or has already started.")


def decide_enrolment(seats_left: int, waitlist_left: int, accept_waitlist: bool) -> EnrolDecision:
    if seats_left > 0:
        return EnrolDecision.confirm
    if not accept_waitlist:
        raise WorkshopFull("All seats are taken and the caller did not accept the waitlist.")
    if waitlist_left <= 0:
        raise WaitlistFull("All seats are taken and the waitlist is full.")
    return EnrolDecision.waitlist


def offer_deadline(
    now: datetime, starts_at: datetime, window: timedelta, floor: timedelta
) -> datetime | None:
    """Deadline for a promoted seat: min(window, time until start).

    Returns None when less than `floor` remains before the workshop: no offer is made,
    the seat stays free and the instructor is told.
    """
    until_start = starts_at - now
    if until_start < floor:
        return None
    return now + min(window, until_start)
