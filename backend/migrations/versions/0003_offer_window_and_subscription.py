"""per-workshop offer window, instructor subscription

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Instructors that already exist keep working: a 30 day subscription from the upgrade.
    op.add_column(
        "users", sa.Column("subscription_active_until", sa.DateTime(timezone=True), nullable=True)
    )
    op.execute(
        "UPDATE users SET subscription_active_until = now() + interval '30 days' "
        "WHERE role = 'instructor'"
    )

    # Existing workshops keep the 24 hours they were running with. New rows default to 12.
    op.add_column(
        "workshops",
        sa.Column("offer_window_hours", sa.Integer(), server_default="24", nullable=False),
    )
    op.alter_column("workshops", "offer_window_hours", server_default="12")
    op.create_check_constraint(
        "ck_workshops_offer_window_range", "workshops", "offer_window_hours BETWEEN 1 AND 24"
    )


def downgrade() -> None:
    op.drop_constraint("ck_workshops_offer_window_range", "workshops", type_="check")
    op.drop_column("workshops", "offer_window_hours")
    op.drop_column("users", "subscription_active_until")
