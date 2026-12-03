from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator

from app.domain.enums import EnrolmentStatus, Role, WorkshopStatus

# Id formats: prefix + lowercase hex. Examples in the docs use short ids.
WORKSHOP_ID_PATTERN = r"^wsp_[0-9a-f]{4,32}$"
ENROLMENT_ID_PATTERN = r"^enr_[0-9a-f]{4,32}$"
USER_ID_PATTERN = r"^usr_[0-9a-f]{4,32}$"


class Schema(BaseModel):
    # Unknown request fields are rejected, so a client typo is a 422, not silently ignored.
    model_config = ConfigDict(extra="forbid")


# ---- auth ----


class SignupRequest(Schema):
    email: EmailStr
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=128)


class UserOut(Schema):
    id: str = Field(pattern=USER_ID_PATTERN, examples=["usr_91ac"])
    email: EmailStr
    name: str
    role: Role


class TokenRequest(Schema):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(Schema):
    access_token: str
    token_type: str = Field(default="bearer", examples=["bearer"])
    expires_in: int = Field(description="Seconds until the token expires.", examples=[900])


# ---- workshops ----


class WorkshopCreate(Schema):
    title: str = Field(min_length=1, max_length=120)
    starts_at: datetime = Field(description="Must be in the future (UTC).")
    seats_total: int = Field(ge=1, le=500)
    waitlist_capacity: int = Field(
        default=10, ge=0, le=20, description="0 disables the waitlist. Range 0 to 20."
    )


class WorkshopUpdate(Schema):
    """Partial update. Lowering waitlist_capacity below the current count never evicts anyone."""

    title: str | None = Field(default=None, min_length=1, max_length=120)
    waitlist_capacity: int | None = Field(default=None, ge=0, le=20)

    @model_validator(mode="after")
    def _at_least_one_real_value(self) -> "WorkshopUpdate":
        if not self.model_fields_set:
            raise ValueError("Send at least one of: title, waitlist_capacity.")
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Fields may be omitted but not null.")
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
        default=False, description="If the workshop is full, join the waitlist instead of failing."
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
