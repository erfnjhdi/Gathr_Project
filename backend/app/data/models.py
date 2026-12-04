"""SQLAlchemy models. Final schema after all migrations (see migrations/versions)."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Status values used in the partial indexes below (kept in sync with domain.enums).
ACTIVE_SQL = "status IN ('confirmed', 'waitlisted', 'offered')"


class Base(DeclarativeBase):
    pass


def _now() -> Any:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    email: Mapped[str] = mapped_column(String(254), nullable=False)  # stored lowercase
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    # Added in migration 0003. Instructors only: they may create and edit workshops until then.
    subscription_active_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = _now()

    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        CheckConstraint("email = lower(email)", name="ck_users_email_lowercase"),
        CheckConstraint("role IN ('student', 'instructor', 'admin')", name="ck_users_role"),
    )


class Workshop(Base):
    __tablename__ = "workshops"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    instructor_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="published")
    seats_total: Mapped[int] = mapped_column(Integer, nullable=False)
    # Added in migration 0002.
    waitlist_capacity: Mapped[int] = mapped_column(Integer, nullable=False, server_default="10")
    # Counter handed out under the workshop row lock; position is derived from it.
    waitlist_seq_counter: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Added in migration 0003. Hours a promoted student has to confirm. Set at creation, then fixed.
    offer_window_hours: Mapped[int] = mapped_column(Integer, nullable=False, server_default="12")
    created_at: Mapped[datetime] = _now()

    __table_args__ = (
        CheckConstraint("seats_total > 0", name="ck_workshops_seats_positive"),
        CheckConstraint(
            "offer_window_hours BETWEEN 1 AND 24", name="ck_workshops_offer_window_range"
        ),
        CheckConstraint(
            "waitlist_capacity BETWEEN 0 AND 20", name="ck_workshops_waitlist_capacity_range"
        ),
        CheckConstraint("status IN ('published', 'cancelled')", name="ck_workshops_status"),
        Index("ix_workshops_status_starts_at", "status", "starts_at"),
        Index("ix_workshops_instructor_id", "instructor_id"),
    )


class Enrolment(Base):
    __tablename__ = "enrolments"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    workshop_id: Mapped[str] = mapped_column(ForeignKey("workshops.id"), nullable=False)
    student_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    # Added in migration 0002.
    waitlist_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    promotion_deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('confirmed', 'waitlisted', 'offered', 'cancelled', 'expired')",
            name="ck_enrolments_status",
        ),
        CheckConstraint(
            "status <> 'waitlisted' OR waitlist_seq IS NOT NULL",
            name="ck_enrolments_waitlisted_has_seq",
        ),
        CheckConstraint(
            "status <> 'offered' OR promotion_deadline IS NOT NULL",
            name="ck_enrolments_offered_has_deadline",
        ),
        # Backstop for duplicates. The workshop row lock is the primary mechanism.
        Index(
            "uq_enrolments_active_student",
            "workshop_id",
            "student_id",
            unique=True,
            postgresql_where=text(ACTIVE_SQL),
        ),
        # Backstop for double allocation of a waitlist number.
        Index(
            "uq_enrolments_workshop_seq",
            "workshop_id",
            "waitlist_seq",
            unique=True,
            postgresql_where=text("waitlist_seq IS NOT NULL"),
        ),
        Index("ix_enrolments_workshop_status", "workshop_id", "status"),
        Index("ix_enrolments_student_id", "student_id"),
        Index(
            "ix_enrolments_offer_deadline",
            "promotion_deadline",
            postgresql_where=text("status = 'offered'"),
        ),
    )


class Outbox(Base):
    __tablename__ = "outbox"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    recipient: Mapped[str] = mapped_column(String(254), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    enrolment_id: Mapped[str | None] = mapped_column(
        ForeignKey("enrolments.id", ondelete="SET NULL"), nullable=True
    )
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # pending -> in_flight -> sent. 'dead' is added in migration 0002.
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = _now()

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'in_flight', 'sent', 'dead')", name="ck_outbox_status"
        ),
        CheckConstraint("attempts >= 0", name="ck_outbox_attempts_nonneg"),
        Index("ix_outbox_status_next_attempt", "status", "next_attempt_at"),
        Index("ix_outbox_enrolment_id", "enrolment_id"),
    )


class IdempotencyKey(Base):
    """Keys are scoped to the calling user, so one caller can never replay another's result."""

    __tablename__ = "idempotency_keys"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)  # sha256 hex
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _now()

    __table_args__ = (Index("ix_idempotency_keys_created_at", "created_at"),)
