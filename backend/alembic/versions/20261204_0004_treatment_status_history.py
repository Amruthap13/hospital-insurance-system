"""Add the previous treatment status to the append-only status history."""

from alembic import op
import sqlalchemy as sa

revision = "20261204_0004"
down_revision = "20261203_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("treatment_status_history", sa.Column("previous_status", sa.String(length=30), nullable=True))


def downgrade() -> None:
    op.drop_column("treatment_status_history", "previous_status")
