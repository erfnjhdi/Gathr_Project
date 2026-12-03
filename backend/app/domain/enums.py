from enum import Enum


class Role(str, Enum):
    student = "student"
    instructor = "instructor"
    admin = "admin"


class WorkshopStatus(str, Enum):
    published = "published"
    cancelled = "cancelled"


class WorkshopSort(str, Enum):
    starts_at = "starts_at"  # soonest first (default)
    newest = "newest"  # most recently created first


class EnrolmentStatus(str, Enum):
    confirmed = "confirmed"
    waitlisted = "waitlisted"
    offered = "offered"  # promoted from the waitlist, holds a seat, awaiting confirmation
    cancelled = "cancelled"
    expired = "expired"


# Statuses that occupy something (a seat, an offer, or a waitlist slot).
ACTIVE_STATUSES = (
    EnrolmentStatus.confirmed,
    EnrolmentStatus.waitlisted,
    EnrolmentStatus.offered,
)
# Statuses that hold a seat.
SEAT_HOLDING_STATUSES = (EnrolmentStatus.confirmed, EnrolmentStatus.offered)
