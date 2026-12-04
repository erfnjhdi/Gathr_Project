from datetime import datetime
from typing import Annotated

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    model_validator,
)

from app.domain.enums import EnrolmentStatus, Role, WorkshopStatus
from app.domain.rules import MAX_OFFER_WINDOW_HOURS, MIN_OFFER_WINDOW_HOURS

# Id formats: prefix + lowercase hex. Examples in the docs use short ids.
WORKSHOP_ID_PATTERN = r"^wsp_[0-9a-f]{4,32}$"
ENROLMENT_ID_PATTERN = r"^enr_[0-9a-f]{4,32}$"
USER_ID_PATTERN = r"^usr_[0-9a-f]{4,32}$"


def _json_integer(value: object) -> object:
    """A JSON integer: 3 or 3.0, but not "3", true, or 3.5."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("Input should be an integer.")
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError("Input should be an integer.")
        return int(value)
    return value


JsonInt = Annotated[int, BeforeValidator(_json_integer)]

# Patterns rather than validators, so the published contract states the rule too.
# Display text: trimmed, not blank, no control characters (NUL crashes PostgreSQL text).
TEXT_PATTERN = r"^(?!\s*$)[^\x00-\x1f\x7f-\x9f]+$"
Title = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=120, pattern=TEXT_PATTERN)
]
PersonName = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=100, pattern=TEXT_PATTERN)
]
# Passwords are kept exactly as typed (spaces count), only NUL is refused.
NewPassword = Annotated[str, Field(min_length=8, max_length=128, pattern=r"^[^\x00]+$")]
LoginPassword = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00]+$")]
# Login takes any plausible string: a malformed address is just a failed login, not a 422.
LoginEmail = Annotated[str, Field(min_length=1, max_length=254, pattern=r"^[^\x00-\x1f\x7f]+$")]


class Schema(BaseModel):
    # Unknown request fields are rejected, so a client typo is a 422, not silently ignored.
    model_config = ConfigDict(extra="forbid", regex_engine="python-re")


# ---- auth ----


class SignupRequest(Schema):
    email: EmailStr = Field(
        description="A deliverable-looking address. Reserved domains such as .test, .local "
        "and .invalid are refused."
    )
    name: PersonName
    password: NewPassword


class UserOut(Schema):
    id: str = Field(pattern=USER_ID_PATTERN, examples=["usr_91ac"])
    email: EmailStr
    name: str
    role: Role


class TokenRequest(Schema):
    email: LoginEmail
    password: LoginPassword


class TokenResponse(Schema):
    access_token: str
    token_type: str = Field(default="bearer", examples=["bearer"])
    expires_in: int = Field(description="Seconds until the token expires.", examples=[900])


# ---- workshops ----


class WorkshopCreate(Schema):
    title: Title
    starts_at: datetime = Field(description="Must be in the future (UTC), within 3 years.")
    seats_total: JsonInt = Field(ge=1, le=500)
    waitlist_capacity: JsonInt = Field(
        default=10, ge=0, le=20, description="0 disables the waitlist. Range 0 to 20."
    )
    # Omit to use the service default. Not nullable: null is a 422.
    offer_window_hours: JsonInt = Field(  # type: ignore[assignment]
        default=None,
        ge=MIN_OFFER_WINDOW_HOURS,
        le=MAX_OFFER_WINDOW_HOURS,
        description="Added in v1.2. Hours a promoted student has to confirm a seat offer. "
        "Chosen here and fixed afterwards (it cannot be edited). Omit it for the service "
        "default. Range 1 to 24.",
    )


class WorkshopUpdate(Schema):
    """Partial update. Lowering waitlist_capacity below the current count never evicts anyone.

    offer_window_hours is deliberately absent: it is fixed when the workshop is created.
    """

    model_config = ConfigDict(json_schema_extra={"minProperties": 1})

    # Omit a field to leave it alone. Not nullable: the contract says so, and null is a 422.
    title: Title = None  # type: ignore[assignment]
    waitlist_capacity: JsonInt = Field(default=None, ge=0, le=20)  # type: ignore[assignment]

    @model_validator(mode="after")
    def _at_least_one_field(self) -> "WorkshopUpdate":
        if not self.model_fields_set:
            raise ValueError("Send at least one of: title, waitlist_capacity.")
        return self


class WorkshopOut(Schema):
    id: str = Field(pattern=WORKSHOP_ID_PATTERN, examples=["wsp_7f3a"])
    instructor_id: str = Field(pattern=USER_ID_PATTERN, examples=["usr_91ac"])
    title: str
    starts_at: datetime
    status: WorkshopStatus
    seats_total: int
    seats_remaining: int = Field(description="seats_total minus confirmed minus offered.")
    waitlist_capacity: int
    waitlist_remaining: int = Field(description="waitlist_capacity minus current waitlisted.")
    offer_window_hours: int = Field(
        description="Added in v1.2. Hours a promoted student has to confirm a seat offer. "
        "Fixed when the workshop is created.",
        examples=[12],
    )
    created_at: datetime


class WorkshopList(Schema):
    items: list[WorkshopOut]
    total: int
    limit: int
    offset: int


# ---- enrolments ----


class EnrolmentCreate(Schema):
    """Only consent travels in the body. The student identity always comes from the token."""

    accept_waitlist: bool = Field(
        default=False,
        strict=True,
        description="If the workshop is full, join the waitlist instead of failing.",
    )


class EnrolmentOut(Schema):
    id: str = Field(pattern=ENROLMENT_ID_PATTERN, examples=["enr_4b91"])
    workshop_id: str = Field(pattern=WORKSHOP_ID_PATTERN, examples=["wsp_7f3a"])
    status: EnrolmentStatus
    waitlist_position: int | None = Field(
        default=None, description="1-based. Present only while status is waitlisted."
    )
    waitlist_remaining: int
    seats_remaining: int
    promotion_deadline: datetime | None = Field(
        default=None,
        description="Added in v1.1. Only while status is offered: confirm before this time.",
    )
    created_at: datetime


class EnrolmentList(Schema):
    items: list[EnrolmentOut]


class RosterEntry(Schema):
    enrolment_id: str = Field(pattern=ENROLMENT_ID_PATTERN)
    student_id: str = Field(pattern=USER_ID_PATTERN)
    student_name: str
    status: EnrolmentStatus
    waitlist_position: int | None = None
    created_at: datetime


class Roster(Schema):
    workshop_id: str = Field(pattern=WORKSHOP_ID_PATTERN)
    items: list[RosterEntry]


# ---- billing ----


class SubscriptionUpdate(Schema):
    active_until: datetime = Field(
        description="The instructor may create and edit workshops until this time. Needs a "
        "timezone. A time in the past ends the subscription. Stored in UTC and limited to the "
        "years 2000 to 2100: an earlier or later value is stored as the nearest limit."
    )


class SubscriptionOut(Schema):
    instructor_id: str = Field(pattern=USER_ID_PATTERN, examples=["usr_91ac"])
    active_until: datetime | None = Field(
        default=None, description="Null when no subscription was ever recorded."
    )
    active: bool = Field(description="True while active_until is in the future.")


# ---- admin ----


class DeadOutboxItem(Schema):
    id: str
    kind: str = Field(examples=["promotion_offer"])
    recipient: EmailStr
    attempts: int
    last_error: str | None = None
    created_at: datetime


class DeadOutboxList(Schema):
    items: list[DeadOutboxItem]
