"""promotion columns, waitlist columns, outbox dead state

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-16
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Workshop waitlist settings. The server default backfills existing rows.
    op.add_column(
        "workshops",
        sa.Column("waitlist_capacity", sa.Integer(), server_default="10", nullable=False),
    )
    op.add_column(
        "workshops",
        sa.Column("waitlist_seq_counter", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_check_constraint(
        "ck_workshops_waitlist_capacity_range",
        "workshops",
        "waitlist_capacity BETWEEN 0 AND 20",
    )

    # Enrolment waitlist and promotion columns.
    op.add_column("enrolments", sa.Column("waitlist_seq", sa.Integer(), nullable=True))
    op.add_column(
        "enrolments", sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "enrolments", sa.Column("promotion_deadline", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        "ck_enrolments_waitlisted_has_seq",
        "enrolments",
        "status <> 'waitlisted' OR waitlist_seq IS NOT NULL",
    )
    op.create_check_constraint(
        "ck_enrolments_offered_has_deadline",
        "enrolments",
        "status <> 'offered' OR promotion_deadline IS NOT NULL",
    )
    # Backstop: a waitlist number is never handed out twice in one workshop.
    op.create_index(
        "uq_enrolments_workshop_seq",
        "enrolments",
        ["workshop_id", "waitlist_seq"],
        unique=True,
        postgresql_where=sa.text("waitlist_seq IS NOT NULL"),
    )
    # The deadline sweep scans only open offers.
    op.create_index(
        "ix_enrolments_offer_deadline",
        "enrolments",
        ["promotion_deadline"],
        postgresql_where=sa.text("status = 'offered'"),
    )

    # Outbox dead-letter state.
    op.drop_constraint("ck_outbox_status", "outbox", type_="check")
    op.create_check_constraint(
        "ck_outbox_status", "outbox", "status IN ('pending', 'in_flight', 'sent', 'dead')"
    )


def downgrade() -> None:
    # Dead rows cannot exist under the old constraint; park them as pending.
    op.execute("UPDATE outbox SET status = 'pending' WHERE status = 'dead'")
    op.drop_constraint("ck_outbox_status", "outbox", type_="check")
    op.create_check_constraint(
        "ck_outbox_status", "outbox", "status IN ('pending', 'in_flight', 'sent')"
    )

    op.drop_index("ix_enrolments_offer_deadline", table_name="enrolments")
    op.drop_index("uq_enrolments_workshop_seq", table_name="enrolments")
    op.drop_constraint("ck_enrolments_offered_has_deadline", "enrolments", type_="check")
    op.drop_constraint("ck_enrolments_waitlisted_has_seq", "enrolments", type_="check")
    op.drop_column("enrolments", "promotion_deadline")
    op.drop_column("enrolments", "promoted_at")
    op.drop_column("enrolments", "waitlist_seq")

    op.drop_constraint("ck_workshops_waitlist_capacity_range", "workshops", type_="check")
    op.drop_column("workshops", "waitlist_seq_counter")
    op.drop_column("workshops", "waitlist_capacity")
