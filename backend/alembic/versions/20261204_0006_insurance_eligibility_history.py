"""Add deterministic eligibility inputs, simulated fixture marker, and application history."""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20261204_0006"
down_revision: str | None = "20261204_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("insurance_packages", sa.Column("waiting_period_days", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("insurance_packages", sa.Column("is_simulated", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.alter_column("insurance_packages", "waiting_period_days", server_default=None)
    op.alter_column("insurance_packages", "is_simulated", server_default=None)
    op.add_column("insurance_applications", sa.Column("requested_amount", sa.Integer(), nullable=True))
    op.create_table(
        "insurance_application_history",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("application_id", sa.Uuid(), nullable=False),
        sa.Column("previous_status", sa.String(length=20), nullable=True),
        sa.Column("new_status", sa.String(length=20), nullable=False),
        sa.Column("changed_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["application_id"], ["insurance_applications.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["changed_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_insurance_application_history_application_id", "insurance_application_history", ["application_id"])


def downgrade() -> None:
    op.drop_index("ix_insurance_application_history_application_id", table_name="insurance_application_history")
    op.drop_table("insurance_application_history")
    op.drop_column("insurance_applications", "requested_amount")
    op.drop_column("insurance_packages", "is_simulated")
    op.drop_column("insurance_packages", "waiting_period_days")
